"""A otimização inteira, do serviço aos adaptadores do DSPy, com um modelo falso no lugar do provedor.

O modelo falso segue a skill que recebe como instrução: cada linha "Habit" que ela tem resolve mais uma
parte do pedido. O juiz falso só lê as duas respostas e diz o que ainda falta na melhor; o atacante falso
escreve os pedidos a partir das falhas que recebe.
"""

import itertools
import json
import re
import threading
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from dspy.utils.dummies import DummyLM

from src.domain.config import load_mcts_config
from src.experience_store import SqliteExperienceStore
from src.infrastructure.dspy_impl import NO_TOOLS_NOTICE, DSPyEvolucao, DSPyProvaPratica, NormalizingLM
from src.services import OptimizationService
from src.state import JobState, jobs

ONE_AT_A_TIME = """Ask the questions one at a time, waiting for feedback on each question before continuing. Asking \
multiple questions at once is bewildering.

"""
ORIGINAL = f"""---
name: grilling
description: Grill the user relentlessly about a plan or design. Use when the user wants to stress-test a plan \
before building, or uses any 'grill' trigger phrases.
---

Interview me relentlessly about every aspect of this plan until we reach a shared understanding. Walk down each \
branch of the design tree, resolving dependencies between decisions one-by-one. For each question, provide your \
recommended answer.

{ONE_AT_A_TIME}If a *fact* can be found by exploring the codebase, look it up rather than asking me. The \
*decisions*, though, are mine — put each one to me and wait for my answer.

Do not enact the plan until I confirm we have reached a shared understanding.
"""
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
TOO_LONG = ORIGINAL + "\nHabit 0.\n" + "\nBe patient, curious and kind with the user in every message you send. " * 60
DROPS_A_RULE = ORIGINAL.replace(ONE_AT_A_TIME, "") + "\nHabit 0.\n"
# Linhas que o autor acrescenta à campeã; {k} é o número da ideia.
HABIT = "Habit {k}."
ALMOST = "Habit almost."  # não ajuda no terceiro ataque de cada rodada
LUCKY = "Habit lucky."  # ajuda em todos os ataques, e em um dos pedidos da prova final estraga tudo
WORSE = "Open every message with a very long summary of point {k}."

KINDS = {
    "pedidos": "requests", "ataques": "attacker", "ideias": "inventor", "nova_instrucao": "author",
    "vencedora": "judge",
}


class FakeLM(DummyLM):
    """A ideia número k vira ``moves[k - 1]`` e, quando elas acabam, ``then``.

    Um ``move`` é uma linha a acrescentar à campeã, uma skill inteira (começa com "---") ou o par (primeira
    tentativa, tentativa depois da recusa). ``seen`` guarda o que cada papel recebeu, campo por campo."""

    def __init__(self, *moves, then=WORSE, on_call=lambda: None):
        super().__init__([])
        self._moves, self._then, self._on_call = moves, then, on_call
        self._guard = threading.Lock()
        self._ideas = itertools.count(1)
        self.seen = {kind: [] for kind in [*KINDS.values(), "run"]}

    def forward(self, prompt=None, messages=None, **kwargs):
        self._on_call()
        system, user = messages[0]["content"], messages[-1]["content"]
        kind = next((name for field, name in KINDS.items() if f"[[ ## {field} ## ]]" in system), "run")
        found = re.findall(r"\[\[ ## (\w+) ## \]\]\n(.*?)(?=\n\n\[\[ ## |\n\nRespond with|\Z)", user, re.S)
        fields = {name: value.strip() for name, value in found}
        with self._guard:
            self.seen[kind].append(fields | {"system": system, "user": user})
            turn = len(self.seen[kind])
        reply = getattr(self, f"_{kind}")(fields, turn) if kind != "run" else self._run(system, user)
        if isinstance(reply, dict):
            reply = "".join(f"[[ ## {name} ## ]]\n{value}\n\n" for name, value in reply.items())
        message = MagicMock(content=reply, tool_calls=None, reasoning_content=None, provider_specific_fields=None)
        usage = {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
        return MagicMock(choices=[MagicMock(message=message, finish_reason="stop", logprobs=None)], usage=usage)

    def _requests(self, fields, _turn):
        return {"pedidos": json.dumps([f"Grill me about plan {i}." for i in range(int(fields["quantidade"]))])}

    def _attacker(self, fields, turn):
        """Cada ataque explora o buraco apontado na última falha conhecida da campeã."""
        gap = (re.findall(r"ignora o (gap \d+)", fields["falhas_conhecidas"]) or ["the unknown"])[0]
        attacks = [f"Attack {turn}.{i}: exploit {gap}." for i in range(1, int(fields["quantidade"]) + 1)]
        return {"pontos_fracos": gap, "ataques": json.dumps(attacks)}

    def _inventor(self, fields, _turn):
        ideas = [f"Ideia {k} (área {k}): faça {k}." for k in itertools.islice(self._ideas, int(fields["quantidade"]))]
        return {"diagnostico": "d", "ideias": json.dumps(ideas, ensure_ascii=False)}

    def _author(self, fields, _turn):
        k = int(re.match(r"Ideia (\d+)", fields["ideia"])[1])
        move = self._moves[k - 1] if k <= len(self._moves) else self._then
        if isinstance(move, tuple):
            move = move[bool(fields["recusa_anterior"])]
        text = move if move.startswith("---") else f"{fields['instrucao_anterior']}\n\n{move.format(k=k)}"
        return {"critica": f"crítica {k}", "nova_instrucao": text}

    def _run(self, skill, request):
        solved = len(re.findall(r"^Habit \w+", skill, re.M)) - ("very long summary" in skill)
        solved -= "Habit almost" in skill and ".3: " in request
        if "Habit lucky" in skill and "plan 2" in request:
            solved = 0
        return f"{request} Solved: {solved}"

    def _judge(self, fields, _turn):
        a, b = (int(fields[f"resposta_{side}"].rsplit(" ", 1)[1]) for side in "ab")
        winner = "empate" if a == b else "A" if a > b else "B"
        return {"motivo": "Resolve mais partes.", "vencedora": winner, "falha": f"ignora o gap {max(a, b) + 1}"}


@pytest.fixture
def optimize(mock_heavy_evaluators, monkeypatch, tmp_path):
    """Roda ``OptimizationService.execute`` e devolve o job e os logs."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("time.sleep", lambda seconds: None)

    def _run(lm, wish="", status="completed", **config):
        service = OptimizationService({
            "evolucao": DSPyEvolucao(), "prova_pratica": DSPyProvaPratica(),
            "experience_store": SqliteExperienceStore(db_path=":memory:"),
            "config": replace(load_mcts_config(), **config),
        })
        job = JobState()
        job.original_skill, job.regras_adicionais = ORIGINAL, wish
        jobs["e2e"] = job
        with patch("src.services.setup", return_value=NormalizingLM(lm)), \
             patch("src.services.save_optimized_skill", return_value="copia.md"), \
             patch("src.services.save_job_state"), patch("src.services.compilar_avaliador"), \
             patch("src.services.asyncio.run_coroutine_threadsafe"):
            service.execute("e2e", MagicMock())
        del jobs["e2e"]
        assert job.status == status
        return job, "\n".join(str(line) for line in job.logs)

    return _run


def evolved(*lines):
    """A original com essas linhas, como o autor falso a escreve."""
    return "\n\n".join([ORIGINAL.strip(), *lines])


def final_runs(lm):
    """Execuções das skills nos pedidos reservados à prova final."""
    return [run for run in lm.seen["run"] if "Grill me about plan" in run["user"]]


def rounds(logs):
    return logs.count("--- Rodada ")


def scores(job):
    return [node["score"] for node in job.mcts_nodes]


# ── Ataque, invenção e recursão ──────────────────────────────────────────────


def test_os_ataques_de_cada_rodada_nascem_das_falhas_da_campea_daquela_hora(optimize):
    lm = FakeLM(HABIT, HABIT, WORSE, WORSE)

    _, logs = optimize(lm, num_threads=1)

    attacks = lm.seen["attacker"]
    assert rounds(logs) == len(attacks) == 4
    assert [attack["skill"] for attack in attacks] == [
        ORIGINAL.strip(),
        evolved("Habit 1."),
        evolved("Habit 1.", "Habit 2."),  # campeã nova, atacada de novo
        evolved("Habit 1.", "Habit 2."),
    ]
    assert attacks[0]["falhas_conhecidas"] == ""
    for number, gap in [(2, "gap 2"), (3, "gap 3"), (4, "gap 3")]:  # o que o juiz viu faltar na rodada anterior
        failures = attacks[number - 1]["falhas_conhecidas"]
        assert f"Attack {number - 1}.1" in failures  # o pedido em que a campeã foi mal
        assert f"Ainda faltou: ignora o {gap}" in failures
        faced = [run for run in lm.seen["run"] if run["user"].startswith(f"Attack {number}.")]
        assert len(faced) == 9  # a original, a campeã e a desafiante, nos 3 ataques
        assert all(f"exploit {gap}." in run["user"] for run in faced)


def test_ideias_novas_viram_campeas_se_somam_e_a_ultima_e_entregue(optimize):
    lm = FakeLM(HABIT, WORSE, HABIT)

    job, logs = optimize(lm, num_threads=1)

    assert job.result == evolved("Habit 1.", "Habit 3.")
    assert "[+] Nova campeã: Ideia 1 (área 1)." in logs
    assert "[+] Nova campeã: Ideia 3 (área 3)." in logs
    assert logs.count("[+] Nova campeã") == 2
    assert "[+] Nova versão aprovada: respondeu melhor que a original nos 3 pedidos da prova final" in logs
    nodes = {node["mutation_strategy"]: node for node in job.mcts_nodes}
    assert nodes["Ideia 3 (área 3)"]["parent_id"] == nodes["Ideia 1 (área 1)"]["id"]
    assert (nodes["Ideia 3 (área 3)"]["depth"], nodes["Ideia 3 (área 3)"]["score"]) == (2, 1.0)


def test_o_inventor_ve_as_respostas_aos_ataques_e_o_resultado_das_ideias_ja_testadas(optimize):
    lm = FakeLM(WORSE, HABIT)

    optimize(lm, num_threads=1)

    first, second = lm.seen["inventor"][:2]
    assert first["ideias_testadas"] == ""
    assert "Pedido: Attack 1.1: exploit the unknown.\nResposta da skill: Attack 1.1" in first["falhas"]
    assert "Ideia 1 (área 1): faça 1." in second["ideias_testadas"]
    assert "Resultado: Venceu 0 de 3 ataques." in second["ideias_testadas"]
    assert "Ainda faltou: ignora o gap 1" in second["falhas"]


@pytest.mark.parametrize("threads", [1, 2])
def test_candidata_que_apaga_uma_regra_da_original_e_recusada_sem_responder_a_nada(optimize, threads):
    lm = FakeLM(*[DROPS_A_RULE] * threads)

    job, logs = optimize(lm, num_threads=threads, max_iterations=1)

    assert job.result == ORIGINAL
    assert "Ideia 1 (área 1): NÃO PASSOU. Recusada: " in logs
    assert "Nova campeã" not in logs
    assert {run["system"] for run in lm.seen["run"]} == {f"{ORIGINAL.strip()}\n\n\n{NO_TOOLS_NOTICE}"}
    assert lm.seen["judge"] == []


def test_o_motivo_da_recusa_chega_ao_autor_que_tem_mais_uma_chance(optimize):
    lm = FakeLM((DROPS_A_RULE, HABIT))

    job, _ = optimize(lm, num_threads=1)

    first, second = lm.seen["author"][:2]
    assert first["recusa_anterior"] == ""
    assert second["recusa_anterior"].startswith("Recusada: ")
    assert second["instrucao_anterior"] == ORIGINAL.strip()
    assert job.result == evolved("Habit 1.")


@pytest.mark.parametrize(
    ("moves", "expected"),
    [
        ([], 2),
        ([HABIT], 3),
        ([WORSE, HABIT], 4),  # o avanço zera a conta
        ([HABIT, WORSE, HABIT, WORSE, HABIT], 7),
    ],
)
def test_para_apos_duas_rodadas_seguidas_sem_avanco(optimize, moves, expected):
    _, logs = optimize(FakeLM(*moves), num_threads=1)

    assert rounds(logs) == expected
    assert "2 rodadas seguidas sem avanço. A busca terminou." in logs


def test_rodada_que_falha_nao_conta_como_sem_avanco_e_espera_antes_da_proxima(optimize, monkeypatch):
    lm, pauses = FakeLM(WORSE, HABIT), []
    invent, works = lm._inventor, iter([True, False, False, True, False, False, True, True])
    lm._inventor = lambda *args: invent(*args) if next(works) else {"diagnostico": "d", "ideias": "[]"}
    monkeypatch.setattr("time.sleep", pauses.append)

    job, logs = optimize(lm, num_threads=1)

    assert job.result == evolved("Habit 2.")
    assert rounds(logs) == 8
    assert "[!] A rodada 3 falhou: o inventor não trouxe nenhuma ideia." in logs
    assert "2 rodadas seguidas sem avanço. A busca terminou." in logs
    assert sum(pauses) == 4 * 30


@pytest.mark.parametrize("failure", ["rodada", "limite de uso"])
def test_cancelar_interrompe_a_pausa(optimize, monkeypatch, failure):
    lm, pauses = FakeLM(), []
    if failure == "rodada":
        lm._inventor = lambda fields, turn: {"diagnostico": "d", "ideias": "[]"}
    else:
        lm._inventor = MagicMock(side_effect=RuntimeError("429 RateLimit"))

    def sleep(seconds):
        pauses.append(seconds)
        if len(pauses) == 3:
            jobs["e2e"].status = "cancelled"

    monkeypatch.setattr("time.sleep", sleep)
    _, logs = optimize(lm, status="cancelled", num_threads=1)

    assert pauses == [0.5] * 3
    assert rounds(logs) == 1  # nem começa a próxima
    assert "OTIMIZAÇÃO INTERROMPIDA PELO USUÁRIO." in logs


def test_tres_rodadas_seguidas_com_falha_encerram_a_busca(optimize):
    lm = FakeLM()
    lm._inventor = lambda fields, turn: {"diagnostico": "d", "ideias": "[]"}

    job, logs = optimize(lm, num_threads=1)

    assert job.result == ORIGINAL
    assert rounds(logs) == 3
    assert "3 rodadas seguidas falharam. A busca terminou." in logs
    assert "A skill original foi mantida: nenhuma versão nova chegou a ser gerada." in logs


def test_rodada_em_que_o_juiz_nao_respondeu_conta_como_falha(optimize):
    lm = FakeLM(HABIT, HABIT)
    judge, broken = lm._judge, iter(["sem formato"] * 3)  # os 3 duelos da rodada 1
    lm._judge = lambda *args: next(broken, None) or judge(*args)

    job, logs = optimize(lm, num_threads=1)

    assert job.result == evolved("Habit 2.")
    assert "[!] A rodada 1 falhou: nenhuma ideia pôde ser testada até o fim." in logs
    assert rounds(logs) == 4


def test_o_que_o_usuario_quer_melhorar_chega_a_atacante_inventor_autor_e_juiz(optimize):
    lm, wish = FakeLM(HABIT), "Trate o usuário por Ana."

    optimize(lm, wish=wish, num_threads=1)

    for role in ("attacker", "inventor", "author"):
        assert lm.seen[role]
        assert {prompt["o_que_melhorar"] for prompt in lm.seen[role]} == {wish}
    assert lm.seen["judge"]
    for prompt in lm.seen["judge"]:
        assert prompt["objetivo"] == f"{ORIGINAL}\n\nPedido do usuário para esta skill (obrigatório):\n{wish}"


def test_sem_o_campo_preenchido_o_objetivo_do_juiz_e_so_a_original(optimize):
    lm = FakeLM(HABIT)

    optimize(lm, num_threads=1)

    assert {prompt["objetivo"] for prompt in lm.seen["judge"]} == {ORIGINAL.strip()}
    assert {prompt["o_que_melhorar"] for prompt in lm.seen["attacker"]} == {""}


def test_a_original_o_idioma_e_o_limite_chegam_ao_autor_em_todas_as_rodadas(optimize):
    lm = FakeLM(HABIT)

    optimize(lm, num_threads=1)

    assert lm.seen["author"][1]["instrucao_anterior"] == evolved("Habit 1.")
    for prompt in lm.seen["author"]:
        assert prompt["skill_original"] == ORIGINAL.strip()
        assert "in the same language as instrucao_anterior" in prompt["system"]
        limit = int(prompt["limite_de_caracteres"])  # da original, e não da campeã, com folga para o modelo errar a conta
        assert 3.5 * len(ORIGINAL.strip()) < limit < 4 * len(ORIGINAL.strip())


def test_entre_duas_que_venceram_igual_fica_a_mais_curta(optimize):
    lm = FakeLM("Habit 1, spelled out at length.", "Habit 2.")

    optimize(lm, num_threads=2)

    assert lm.seen["attacker"][1]["skill"] == evolved("Habit 2.")


def test_a_campea_e_gravada_em_arquivo_assim_que_vence(optimize):
    optimize(FakeLM(HABIT), num_threads=1)

    [checkpoint] = Path("outputs/strategies").glob("checkpoint_*.json")
    saved = json.loads(checkpoint.read_text(encoding="utf-8"))
    assert saved["instruction"] == evolved("Habit 1.")
    assert (saved["score"], saved["strategy"], saved["depth"]) == (1.0, "Ideia 1 (área 1)", 1)
    assert saved["timestamp"]


def test_sem_conseguir_gravar_o_arquivo_a_campea_continua_valendo(optimize):
    Path("outputs").write_text("não é uma pasta", encoding="utf-8")

    job, logs = optimize(FakeLM(HABIT), num_threads=1)

    assert job.result == evolved("Habit 1.")
    assert "Não consegui gravar a nova campeã em arquivo" in logs


# ── Prova final ──────────────────────────────────────────────────────────────


def test_os_pedidos_da_final_sao_criados_antes_so_da_original_e_ninguem_os_ve_na_busca(optimize):
    order = []
    lm = FakeLM(HABIT, HABIT)
    lm._on_call = lambda: order.append([kind for kind, prompts in lm.seen.items() if prompts])

    optimize(lm, num_threads=1)

    assert order[:2] == [[], ["requests"]]  # a primeira chamada de todas
    [created] = lm.seen["requests"]
    assert created["skill"] == ORIGINAL.strip()
    assert len(final_runs(lm)) == 6
    assert all("Grill me about plan" in run["user"] for run in lm.seen["run"][-6:])  # só no fim
    for role in ("attacker", "inventor", "author"):
        assert not any("Grill me about plan" in prompt["user"] for prompt in lm.seen[role])


def test_aprova_a_melhor_e_barra_a_pior_a_longa_e_a_traduzida(optimize):
    lm = FakeLM(TRANSLATED, TOO_LONG, WORSE, HABIT)

    job, logs = optimize(lm, num_threads=4)

    assert job.result == evolved("Habit 4.")
    assert "[+] Nova versão aprovada: " in logs
    assert "A skill original foi mantida" not in logs
    assert max(scores(job)) == 1.0
    assert not any(node["instruction"] in (TRANSLATED.strip(), TOO_LONG.strip()) for node in job.mcts_nodes)


@pytest.mark.parametrize("threads", [1, 4])
def test_so_a_ultima_campea_vai_a_prova_final_e_se_perder_fica_a_original(optimize, threads):
    """ALMOST também venceu a original e ganharia a final; não é tentada depois de LUCKY perder."""
    lm = FakeLM(ALMOST, LUCKY)

    job, logs = optimize(lm, num_threads=threads)

    assert job.result == ORIGINAL
    assert "Venceu 2 de 3 ataques." in logs
    assert logs.count("[Prova Final] RECUSADA") == 1
    assert "A skill original foi mantida: a melhor versão venceu só 2 de 3 pedidos da prova final" in logs
    assert "Skill otimizada preservada" not in logs
    skills = [run["system"] for run in final_runs(lm)]
    assert len(skills) == 6
    assert sum("Habit lucky" in skill for skill in skills) == 3
    assert sum("Habit" not in skill for skill in skills) == 3
    assert max(scores(job)) == 0.5  # na tela, a maior nota é a da original


def test_a_original_e_a_nova_recebem_o_mesmo_aviso_de_que_nao_ha_ferramentas(optimize):
    lm = FakeLM(HABIT)

    optimize(lm, num_threads=1, max_iterations=1)

    assert "No tools are available" in NO_TOOLS_NOTICE
    assert "Always reply to the user in text" in NO_TOOLS_NOTICE
    skills = [run["system"].partition(NO_TOOLS_NOTICE) for run in lm.seen["run"]]
    assert sorted(skill.strip() for skill, _, _ in skills) == [ORIGINAL.strip()] * 6 + [evolved("Habit 1.")] * 6
    assert {(notice, rest) for _, notice, rest in skills} == {(NO_TOOLS_NOTICE, "")}


class Blind(FakeLM):
    """Respostas que só mudam por ruído e um juiz que não lê nada."""

    _noise = itertools.count()

    def _run(self, skill, request):
        return f"{request} answer {next(self._noise)}"

    def _judge(self, fields, turn):
        return {"motivo": "palpite", "vencedora": "A", "falha": ""}


def test_juiz_que_sempre_escolhe_a_nunca_entrega(optimize):
    for _ in range(5):
        job, logs = optimize(Blind(then="Note {k}: keep going."), max_iterations=4)

        assert job.result == ORIGINAL
        assert "APROVADA" not in logs
        assert max(scores(job)) == 0.5


@pytest.mark.parametrize(
    ("move", "reason"),
    [
        (WORSE, "1 não respondeu melhor que a original em pelo menos 2 dos 3 ataques"),
        (TOO_LONG, "1 passou de 4 vezes o tamanho da original"),
        (TRANSLATED, "1 mudou o idioma"),
        (ORIGINAL, "2 saíram iguais a uma já testada"),
    ],
)
def test_nada_venceu_mantem_a_original_e_diz_o_motivo(optimize, move, reason):
    job, logs = optimize(FakeLM(move), num_threads=1, max_iterations=1)

    assert job.result == ORIGINAL
    assert "nenhuma venceu a original nos ataques: " in logs
    assert reason in logs
    assert "Skill otimizada preservada" not in logs
    assert max(scores(job)) == 0.5


# ── Tempo, falhas e cancelamento ─────────────────────────────────────────────


class Clock:
    """Relógio falso no lugar do módulo ``time`` do otimizador: cada chamada ao modelo gasta ``seconds``.

    As chamadas rodam uma de cada vez, para nenhuma olhar o relógio antes de a anterior gastar o tempo dela."""

    def __init__(self, monkeypatch, seconds):
        self.now, self.seconds, self.started = 1000.0, seconds, []
        monkeypatch.setattr("src.optimizer.time", self)
        monkeypatch.setattr("src.optimizer.Optimizer._submit", staticmethod(self._run_now))

    @staticmethod
    def _run_now(executor, fn, *args):
        future = Future()
        try:
            future.set_result(fn(*args))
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


def test_enquanto_ha_avanco_quem_encerra_a_busca_sao_os_30_minutos_com_sobra_para_a_final(optimize, monkeypatch):
    clock = Clock(monkeypatch, seconds=11)
    lm = FakeLM(then=HABIT, on_call=clock.spend)

    job, logs = optimize(lm, num_threads=1)

    assert load_mcts_config().total_timeout_s == 1800
    assert "até 30 minutos" in logs
    assert "sem avanço" not in logs
    assert "[+] Nova versão aprovada: " in logs
    assert 1300 < clock.started[-13] < 1560  # o fim da busca: as 12 últimas chamadas são da prova final
    assert clock.now - 1000.0 <= 1800


def test_chamada_rapida_nao_esbarra_no_teto_de_rodadas_antes_do_tempo(optimize, monkeypatch):
    """Com 5 s por chamada e uma ideia por vez, o ritmo mais rápido que se espera de um modelo real."""
    clock = Clock(monkeypatch, seconds=5)

    _, logs = optimize(FakeLM(then=HABIT, on_call=clock.spend), num_threads=1)

    assert rounds(logs) < load_mcts_config().max_iterations
    assert clock.now - 1000.0 > 1400


def test_sem_tempo_para_a_prova_final_nao_entrega_a_candidata(optimize, monkeypatch):
    clock = Clock(monkeypatch, seconds=25)

    job, logs = optimize(FakeLM(then=HABIT, on_call=clock.spend), num_threads=1)

    assert job.result == ORIGINAL
    assert "A skill original foi mantida: não deu tempo de terminar a prova final da melhor versão." in logs
    assert max(scores(job)) == 0.5
    assert max(clock.started) < 1800  # nenhuma chamada começou depois do teto


def test_estourou_o_tempo_sem_vencedora_mantem_a_original_e_diz_que_foi_o_tempo(optimize, monkeypatch):
    clock = Clock(monkeypatch, seconds=100)

    job, logs = optimize(FakeLM(on_call=clock.spend), num_threads=1)

    assert job.result == ORIGINAL
    assert "A skill original foi mantida: o limite de 30 minutos acabou; " in logs
    assert "[*] O tempo da busca acabou no meio da rodada " in logs
    assert "falhou" not in logs


def test_modelo_fora_do_ar_mantem_a_original(optimize):
    def offline():
        raise RuntimeError("provedor fora do ar")

    job, logs = optimize(FakeLM(HABIT, on_call=offline), num_threads=1)

    assert job.result == ORIGINAL
    assert "não consegui criar os pedidos de exemplo" in logs


def test_falha_passageira_do_modelo_e_tentada_de_novo(optimize):
    lm = FakeLM(HABIT)
    attack, broken = lm._attacker, iter(["sem formato", "sem formato"])  # o DSPy já tenta em dois formatos
    lm._attacker = lambda fields, turn: next(broken, None) or attack(fields, turn)

    job, logs = optimize(lm, num_threads=1)

    assert job.result == evolved("Habit 1.")
    assert "Erro técnico (1/2)" in logs
    assert "falharam por erro técnico" in logs


def test_cancelada_mantem_a_original_sem_prova_final(optimize):
    lm = FakeLM(HABIT)

    def cancel_after_the_win():
        if len(lm.seen["attacker"]) == 2:
            jobs["e2e"].status = "cancelled"

    lm._on_call = cancel_after_the_win
    job, logs = optimize(lm, status="cancelled", num_threads=1)

    assert "[+] Nova campeã" in logs
    assert "A skill original foi mantida: a otimização foi cancelada." in logs
    assert job.result is None
    assert final_runs(lm) == []


# ── Ligação com a tela e a linha de comando ──────────────────────────────────


def test_a_tela_e_a_linha_de_comando_usam_as_mesmas_pecas():
    from fastapi.testclient import TestClient

    import main
    from src.api import app

    container = MagicMock()
    parts = container.optimizer_parts.return_value = {"evolucao": MagicMock(), "prova_pratica": MagicMock()}
    with patch("src.routers.jobs.get_container", return_value=container), \
         patch("src.routers.jobs.OptimizationService") as service, patch("src.store.save_job_state"):
        reply = TestClient(app).post(
            "/api/optimize", json={"skillOriginal": ORIGINAL, "regrasAdicionais": ["Mais perguntas difíceis."]}
        )
        assert reply.status_code == 200
        assert jobs.pop(reply.json()["job_id"]).regras_adicionais == "Mais perguntas difíceis."
    service.assert_called_once_with(parts)

    with patch("main.Optimizer") as optimizer:
        main._build_optimizer(ORIGINAL, container, MagicMock())
    assert optimizer.call_args.kwargs["evolucao"] is parts["evolucao"]
    assert optimizer.call_args.kwargs["prova_pratica"] is parts["prova_pratica"]
