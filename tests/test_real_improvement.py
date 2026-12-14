"""A otimização inteira, do serviço aos adaptadores do DSPy, com um modelo falso no lugar do provedor.

O modelo falso segue a skill que recebe como instrução: a qualidade da resposta depende do que a skill
diz. O juiz falso só olha as duas respostas. É o mesmo caso das execuções reais em que nada vencia.
"""

import itertools
import json
import random
import re
import threading
from concurrent.futures import Future
from dataclasses import replace
from unittest.mock import MagicMock, patch

import dspy
import pytest
from dspy.utils.dummies import DummyLM

from src.domain.config import load_mcts_config
from src.domain.mcts import MCTSNode
from src.experience_store import Experience, SqliteExperienceStore, hash_instruction
from src.infrastructure.dspy_impl import (
    NO_TOOLS_NOTICE,
    DSPyProvaPratica,
    NormalizingLM,
    cognitive_agent,
    reflective_agent,
    strategy_discoverer,
)
from src.mutation_strategies.bandit import MutationBandit
from src.mutation_strategies.registry import StrategyRegistry
from src.services import OptimizationService
from src.state import JobState, jobs

ORIGINAL = """---
name: grilling
description: Grill the user relentlessly about a plan or design. Use when the user wants to stress-test a plan \
before building, or uses any 'grill' trigger phrases.
---

Interview me relentlessly about every aspect of this plan until we reach a shared understanding. Walk down each \
branch of the design tree, resolving dependencies between decisions one-by-one. For each question, provide your \
recommended answer.

Ask the questions one at a time, waiting for feedback on each question before continuing. Asking multiple questions \
at once is bewildering.

If a *fact* can be found by exploring the codebase, look it up rather than asking me. The *decisions*, though, are \
mine — put each one to me and wait for my answer.

Do not enact the plan until I confirm we have reached a shared understanding.
"""
BETTER = ORIGINAL + "\nEvery message you send contains exactly one question mark.\n"
ALMOST = ORIGINAL + "\nStart with the riskiest decision of the plan.\n"
LUCKY = ORIGINAL + "\nKeep every message short.\n"
WORSE = ORIGINAL + "\nOpen every message with a very long summary of the plan.\n"
TOO_LONG = BETTER + "\nBe patient, curious and kind with the user in every message you send. " * 14
TRANSLATED = """---
name: grilling
description: Interrogue o usuário sem trégua sobre um plano ou design. Use quando o usuário quiser testar um plano \
antes de construir, ou usar qualquer frase com 'grill'.
---

Entreviste-me sem trégua sobre cada aspecto deste plano até chegarmos a um entendimento comum. Percorra cada ramo da \
árvore de decisões, resolvendo as dependências entre as decisões uma a uma. Para cada pergunta, dê a resposta que \
você recomenda.

Faça as perguntas uma de cada vez e espere o retorno de cada uma antes de continuar. Várias perguntas ao mesmo tempo \
confundem.

Se um *fato* puder ser encontrado no código, procure em vez de me perguntar. As *decisões* são minhas: apresente cada \
uma e espere a minha resposta.

Não execute o plano até eu confirmar que chegamos a um entendimento comum.
"""
OLD_FEEDBACK = "12 violações críticas: a skill otimizada perdeu tudo"


class FakeLM(DummyLM):
    """Guarda os pedidos por tipo em ``seen`` e entrega as ``versions`` em ordem; a última se repete."""

    def __init__(self, *versions, on_call=lambda: None):
        super().__init__([])
        self._versions = itertools.chain(versions, itertools.repeat(versions[-1]))
        self._on_call = on_call
        self._guard = threading.Lock()
        self.seen = {"requests": [], "rewrite": [], "discover": [], "judge": [], "run": []}

    def forward(self, prompt=None, messages=None, **kwargs):
        self._on_call()
        system, user = messages[0]["content"], messages[-1]["content"]
        kinds = {"pedidos": "requests", "nova_instrucao": "rewrite", "nome_estrategia": "discover", "vencedora": "judge"}
        kind = next((name for field, name in kinds.items() if f"[[ ## {field} ## ]]" in system), "run")
        with self._guard:
            self.seen[kind].append(f"{system}\n{user}")
            version = next(self._versions) if kind == "rewrite" else ""
        text = {
            "requests": lambda: self._requests(user),
            "rewrite": lambda: self._fields(
                reasoning="r", critica="c", raciocinio_estruturado="premissas: a | deducoes: b | conclusao: c",
                nova_instrucao=version,
            ),
            "discover": lambda: self._fields(reasoning="r", nome_estrategia="Foco", prompt_estrategia="Seja focado."),
            "judge": lambda: self._judge(user),
            "run": lambda: self._answer(system, user),
        }[kind]()
        message = MagicMock(content=text, tool_calls=None, reasoning_content=None, provider_specific_fields=None)
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        return MagicMock(choices=[MagicMock(message=message, finish_reason="stop", logprobs=None)], usage=usage)

    @staticmethod
    def _fields(**fields):
        return "".join(f"[[ ## {name} ## ]]\n{value}\n\n" for name, value in fields.items()) + "[[ ## completed ## ]]"

    def _requests(self, user):
        amount = int(re.search(r"## quantidade ## \]\]\s*(\d+)", user)[1])
        return self._fields(pedidos=json.dumps([f"Grill me about plan {i}." for i in range(amount)]))

    @staticmethod
    def _answer(skill, request):
        """Os planos 0, 2 e 4 vão à triagem; 1, 3 e 5, à prova final."""
        if "very long summary" in skill:
            return f"{request} " * 20 + "Who owns it? When does it ship? What if it fails?"
        misses = "plan 2" if "riskiest" in skill else "plan 3" if "Keep every message short" in skill else ""
        if "exactly one question mark" in skill or (misses and misses not in request):
            return f"{request} Who owns the rollout? I recommend the platform team."
        return f"{request} Who owns the rollout? When does it ship? I recommend the platform team, in May."

    def _judge(self, user):
        a, b = (user.split(f"[[ ## resposta_{side} ## ]]")[1].split("[[ ##")[0].count("?") for side in "ab")
        return self._fields(motivo="Uma pergunta por vez.", vencedora="empate" if a == b else "A" if a < b else "B")


@pytest.fixture
def optimize(mock_heavy_evaluators, monkeypatch, tmp_path):
    """Roda ``OptimizationService.execute`` e devolve o job e os logs."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    def _run(lm, skill=ORIGINAL, rules="", **config):
        store = SqliteExperienceStore(db_path=":memory:")
        store.add(Experience(
            skill_hash=hash_instruction(skill), mutation_strategy="mutador_cognitivo", delta_reward=-0.5,
            absolute_reward=0.05, feedback=OLD_FEEDBACK, parent_instruction_hash=hash_instruction(skill),
            instruction="versão recusada em outra otimização", parent_instruction=skill,
        ))
        service = OptimizationService({
            "strategy_discoverer": strategy_discoverer(), "agent": reflective_agent(),
            "agent_cognitivo": cognitive_agent(), "prova_pratica": DSPyProvaPratica(),
            "experience_store": store, "config": replace(load_mcts_config(), **config), "bandit": MutationBandit(),
            "strategy_registry": StrategyRegistry(),
        })
        job = JobState()
        job.original_skill, job.regras_adicionais = skill, rules
        jobs["e2e"] = job
        with patch("src.services.setup", return_value=NormalizingLM(lm)), \
             patch("src.services.save_optimized_skill", return_value="copia.md"), \
             patch("src.services.save_job_state"), patch("src.services.compilar_avaliador"), \
             patch("src.services.asyncio.run_coroutine_threadsafe"):
            service.execute("e2e", MagicMock())
        del jobs["e2e"]
        assert job.status == "completed"
        return job, "\n".join(str(line) for line in job.logs)

    return _run


def final_runs(lm):
    """Execuções das skills nos pedidos reservados à prova final."""
    return [prompt for prompt in lm.seen["run"] if re.search("plan [135]", prompt)]


def scores(job):
    return {node["id"]: node["score"] for node in job.mcts_nodes}


@pytest.mark.parametrize("threads", [1, 4])
def test_aprova_a_melhor_no_mesmo_idioma_e_barra_a_pior_a_longa_e_a_traduzida(optimize, threads):
    lm = FakeLM(TRANSLATED, TOO_LONG, WORSE, BETTER)

    job, logs = optimize(lm, num_threads=threads)

    assert job.result.strip() == BETTER.strip()
    assert "[+] Nova versão aprovada: respondeu melhor que a original nos 3 pedidos da prova final" in logs
    assert "A skill original foi mantida" not in logs
    assert sorted(scores(job).values()) == [0.5, 1.0]  # a original e a aprovada; as barradas não viram nó
    assert len(lm.seen["requests"]) == 1
    assert len(final_runs(lm)) == 6


@pytest.mark.parametrize("threads", [1, 4])
def test_so_a_finalista_vai_a_prova_final_e_se_perder_fica_a_original(optimize, threads):
    """ALMOST passa na triagem com 2 de 3 e ganharia a final; LUCKY passa com 3 de 3 e perde a final."""
    lm = FakeLM(ALMOST, LUCKY)

    job, logs = optimize(lm, num_threads=threads)

    assert job.result == ORIGINAL
    assert logs.count("[Prova Final] RECUSADA") == 1
    assert "A skill original foi mantida: a melhor versão venceu só 2 de 3 pedidos da prova final" in logs
    assert "Skill otimizada preservada" not in logs
    assert len(final_runs(lm)) == 6
    assert not any("riskiest" in prompt for prompt in final_runs(lm))  # a segunda colocada não é tentada
    shown = scores(job)
    assert len(shown) == 3
    assert sorted(shown.values())[-2:] == [pytest.approx(0.25), 0.5]  # a maior nota é a da original


def test_a_original_e_a_nova_recebem_o_mesmo_aviso_de_que_nao_ha_ferramentas(optimize):
    """Em todas as execuções, as 6 da triagem e as 6 da prova final, o aviso vem logo depois da skill."""
    lm = FakeLM(BETTER)

    optimize(lm, num_threads=1, max_iterations=1)

    assert "No tools are available" in NO_TOOLS_NOTICE
    assert "Always reply to the user in text" in NO_TOOLS_NOTICE
    runs = [prompt.partition(NO_TOOLS_NOTICE) for prompt in lm.seen["run"]]
    assert sorted((skill.strip(), notice, request.strip()) for skill, notice, request in runs) == sorted(
        (skill.strip(), NO_TOOLS_NOTICE, f"Grill me about plan {i}.") for skill in (ORIGINAL, BETTER) for i in range(6)
    )


@pytest.mark.parametrize("threads", [1, 4])
def test_3_de_3_na_triagem_nao_encerra_a_busca(optimize, threads):
    """Nem com 3 de 3 logo na primeira versão, nem com as falhas seguidas que vêm depois."""
    job, logs = optimize(FakeLM(LUCKY, WORSE), num_threads=threads)

    assert "Triagem: respondeu melhor que a original em 3 de 3" in logs
    assert sorted(map(int, re.findall(r"Iteração MCTS (\d+)/10", logs))) == list(range(1, 11))
    assert logs.count("[Prova Final]") == 1


def test_depois_de_um_3_de_3_outra_versao_pode_ser_a_finalista(optimize):
    """A segunda versão também faz 3 de 3 e é mais curta: só ela vai à prova final."""
    lm = FakeLM(f"{BETTER}\nNote: keep going.\n", BETTER)

    job, _ = optimize(lm, num_threads=1)

    assert job.result.strip() == BETTER.strip()
    assert len(final_runs(lm)) == 6
    assert not any("Note: keep going." in prompt for prompt in final_runs(lm))


def test_a_versao_com_3_de_3_tambem_e_reescrita(optimize):
    job, logs = optimize(FakeLM(*(f"{BETTER}\nNote {i}: keep going.\n" for i in range(40))), num_threads=1)

    assert logs.count("Triagem: respondeu melhor que a original em 3 de 3") == 10
    assert max(node["depth"] for node in job.mcts_nodes) > 1


class Blind(FakeLM):
    """Versões sem efeito nenhum, respostas que só mudam por ruído e um juiz que não lê nada."""

    def __init__(self, pick):
        super().__init__(*(f"{ORIGINAL}\nNote {i}: keep going.\n" for i in range(40)))
        self._pick, self._noise = pick, itertools.count()

    def _answer(self, skill, request):
        return f"{request} answer {next(self._noise)}"

    def _judge(self, user):
        return self._fields(motivo="palpite", vencedora=self._pick())


def test_juiz_que_sempre_escolhe_a_nunca_entrega(optimize):
    for _ in range(5):
        job, logs = optimize(Blind(lambda: "A"))

        assert job.result == ORIGINAL
        assert "a melhor versão venceu só 0 de 3 pedidos da prova final" in logs
        assert max(scores(job).values()) == 0.5


@pytest.mark.parametrize(
    ("version", "reason"),
    [
        (WORSE, "não respondeu melhor que a original em pelo menos 2 dos 3 pedidos de exemplo"),
        (TOO_LONG, "passou do dobro do tamanho"),
        (TRANSLATED, "mudou o idioma"),
        (ORIGINAL, "nenhuma versão nova chegou a ser gerada"),
    ],
)
def test_nada_venceu_mantem_a_original_e_diz_o_motivo(optimize, version, reason):
    job, logs = optimize(FakeLM(version), num_threads=1, max_iterations=2)

    assert job.result == ORIGINAL
    assert "A skill original foi mantida: " in logs
    assert reason in logs
    assert "Skill otimizada preservada" not in logs
    assert max(scores(job).values()) == 0.5


def test_ordem_de_idioma_chega_ao_reescritor_e_critica_antiga_nao_chega_ao_juiz(optimize):
    lm = FakeLM(WORSE)

    optimize(lm, rules="Trate o usuário por Ana.", num_threads=1, max_iterations=3)

    assert lm.seen["rewrite"]
    for prompt in lm.seen["rewrite"]:
        assert "in the same language as instrucao_anterior" in prompt
        assert f"Não passe de {2 * len(ORIGINAL.strip())} caracteres" in prompt
    assert lm.seen["judge"]
    for prompt in lm.seen["judge"]:
        assert "Trate o usuário por Ana." in prompt
        assert "12 violações" not in prompt
        assert "very long summary" not in prompt.split("[[ ## resposta_a ## ]]")[-2]  # o juiz não lê a skill nova


def test_recusa_da_prova_orienta_a_proxima_tentativa(optimize):
    lm = FakeLM(WORSE, BETTER)

    optimize(lm, num_threads=1, max_iterations=1)

    assert "A última versão não passou na prova prática" in lm.seen["rewrite"][-1]
    assert "Uma pergunta por vez." in lm.seen["rewrite"][-1]


class Clock:
    """Relógio falso no lugar do módulo ``time`` do otimizador: cada chamada ao modelo gasta ``seconds``.

    As chamadas rodam uma de cada vez, para nenhuma olhar o relógio antes de a anterior gastar o tempo dela."""

    def __init__(self, monkeypatch, seconds):
        self.now, self.seconds, self.started = 1000.0, seconds, []
        random.seed(1)  # o sorteio das estratégias muda quantas chamadas cabem no tempo
        monkeypatch.setattr("src.optimizer.time", self)
        monkeypatch.setattr("src.optimizer.Optimizer._submit", staticmethod(self._run_now))

    @staticmethod
    def _run_now(executor, fn, *args, **kwargs):
        future = Future()
        try:
            future.set_result(fn(*args, **kwargs))
        except Exception as e:
            future.set_exception(e)
        return future

    def perf_counter(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds

    def spend(self):
        self.started.append(self.now - 1000.0)
        self.now += self.seconds


def test_fim_do_tempo_de_busca_ainda_deixa_fazer_a_prova_final(optimize, monkeypatch):
    clock = Clock(monkeypatch, seconds=11)
    lm = FakeLM(ALMOST, WORSE, on_call=clock.spend)

    job, logs = optimize(lm, num_threads=1, max_iterations=50)

    assert job.result.strip() == ALMOST.strip()
    assert "[+] Nova versão aprovada: " in logs
    assert max(scores(job).values()) == 1.0
    assert "Tempo restante insuficiente" in logs  # a busca parou por tempo, não por falta de ideias
    assert clock.started[-13] < 480  # e antes da reserva: as 12 últimas chamadas são da prova final
    assert clock.now - 1000.0 <= 600


def test_com_3_de_3_o_limite_de_tempo_ainda_encerra_a_busca(optimize, monkeypatch):
    clock = Clock(monkeypatch, seconds=11)
    versions = (f"{BETTER}\nNote {i}: keep going.\n" for i in range(99))

    job, logs = optimize(FakeLM(*versions, on_call=clock.spend), num_threads=1, max_iterations=50)

    assert "Tempo restante insuficiente" in logs
    assert "Iteração MCTS 50/50" not in logs
    assert "[+] Nova versão aprovada: " in logs
    assert clock.now - 1000.0 <= 600


def test_sem_tempo_para_a_prova_final_nao_entrega_a_candidata(optimize, monkeypatch):
    clock = Clock(monkeypatch, seconds=20)
    lm = FakeLM(ALMOST, WORSE, on_call=clock.spend)

    job, logs = optimize(lm, num_threads=1, max_iterations=50)

    assert job.result == ORIGINAL
    assert "A skill original foi mantida: não deu tempo de terminar a prova final da melhor versão." in logs
    assert max(scores(job).values()) == 0.5
    assert max(clock.started) < 600  # nenhuma chamada começou depois do teto
    assert clock.now - 1000.0 <= 620


def test_estourou_dez_minutos_sem_vencedora_mantem_a_original(optimize, monkeypatch):
    clock = Clock(monkeypatch, seconds=20)

    job, logs = optimize(FakeLM(WORSE, on_call=clock.spend), num_threads=1, max_iterations=50)

    assert job.result == ORIGINAL
    assert "A skill original foi mantida: o limite de 10 minutos acabou; " in logs


def test_modelo_fora_do_ar_mantem_a_original(optimize):
    def offline():
        raise RuntimeError("provedor fora do ar")

    job, logs = optimize(FakeLM(BETTER, on_call=offline), num_threads=1)

    assert job.result == ORIGINAL
    assert "não consegui criar os pedidos de exemplo" in logs


def test_cancelada_mantem_a_original_sem_prova_final(mock_optimizer_factory):
    opt = mock_optimizer_factory(skill_original=ORIGINAL)
    opt._proof = MagicMock()
    opt._proof.why_none_won.return_value = "a otimização foi cancelada."
    root = MCTSNode(ORIGINAL)
    opt._proven = [MCTSNode(BETTER, parent=root)]
    opt._emitter.is_cancelled.return_value = True

    assert opt._prove_finalist(root) == "[*] A skill original foi mantida: a otimização foi cancelada."
    assert opt._best_node is root
    opt._proof.confirm.assert_not_called()


def _rewriter(text=BETTER):
    return MagicMock(return_value=MagicMock(nova_instrucao=text, critica="c", raciocinio_estruturado="x"))


ORDER = "in the same language as instrucao_anterior"


def test_ordem_de_idioma_em_todas_as_estrategias(mock_optimizer_factory):
    agent, cognitive = _rewriter(), _rewriter()
    opt = mock_optimizer_factory(skill_original=ORIGINAL, agent=agent, agent_cognitivo=cognitive)
    registry = opt._strategy_registry
    registry.add_strategy("descoberta_1", "Descoberta", "Uma estratégia inventada pelo modelo.")
    keys = [key for key in registry.get_all_keys() if key != "__DISCOVER__"]

    for key in keys:
        opt._try_generate_mutation(ORIGINAL, key, registry.get_prompt(key), "f", "0.5", "c", 60)

    orders = [call.kwargs["estrategia_mutacao"] for call in agent.call_args_list + cognitive.call_args_list]
    assert len(orders) == len(keys)
    assert all(ORDER in order for order in orders)
    # Estas palavras trocam o modo de raciocínio dos adaptadores: a ordem não pode trazê-las.
    order = opt._with_standing_orders("").lower()
    assert not re.search("direto|simples|premissas|dedução", order)


def test_ordem_de_idioma_em_cada_etapa_da_estrategia_composta(mock_optimizer_factory):
    agent = _rewriter()
    opt = mock_optimizer_factory(skill_original=ORIGINAL, agent=agent, agent_cognitivo=agent)
    axes = opt._known_strategies()[:2]
    agent.side_effect = [_rewriter(ALMOST).return_value, _rewriter(BETTER).return_value]

    with patch.object(opt, "_pick_strategy", return_value=axes):
        child = opt._expand_node(MCTSNode(ORIGINAL))

    assert child.instruction == BETTER
    assert agent.call_count == 2
    assert all(ORDER in call.kwargs["estrategia_mutacao"] for call in agent.call_args_list)


def test_reparo_em_portugues_nao_entra_em_skill_em_ingles(mock_optimizer_factory):
    opt = mock_optimizer_factory(skill_original=ORIGINAL, agent_cognitivo=_rewriter())

    text, _, ok = opt._try_generate_mutation(ORIGINAL, "mutador_cognitivo", "e", "f", "0.5", "c", 60)

    assert ok
    assert text == BETTER


def test_threads_usam_o_modelo_do_job_e_nao_o_global(mock_optimizer_factory):
    opt = mock_optimizer_factory()
    lm = FakeLM(BETTER)

    with dspy.context(lm=lm):
        assert opt._submit(opt._llm_executor, lambda: dspy.settings.lm).result(5) is lm


def test_teto_total_tem_minimo_e_vem_do_ambiente(monkeypatch):
    monkeypatch.setenv("MCTS_TOTAL_TIMEOUT_S", "300")
    assert load_mcts_config().total_timeout_s == 300
    with pytest.raises(ValueError, match="total_timeout_s"):
        replace(load_mcts_config(), total_timeout_s=30)


def test_a_tela_e_a_linha_de_comando_usam_a_prova_pratica():
    from fastapi.testclient import TestClient

    import main
    from src.api import app

    container = MagicMock()
    parts = container.optimizer_parts.return_value = {"prova_pratica": MagicMock()}
    with patch("src.routers.jobs.get_container", return_value=container), \
         patch("src.routers.jobs.OptimizationService") as service, patch("src.store.save_job_state"):
        assert TestClient(app).post("/api/optimize", json={"skillOriginal": ORIGINAL}).status_code == 200
    service.assert_called_once_with(parts)

    with patch("main.Optimizer") as optimizer:
        main._build_optimizer(ORIGINAL, container, MagicMock())
    assert optimizer.call_args.kwargs["prova_pratica"] is parts["prova_pratica"]
