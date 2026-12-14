"""Prova prática: o que aprova e o que barra uma versão nova, sem LLM."""

import contextvars
import random
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

from src.domain.agent_interfaces import VereditoComparacao
from src.evaluators.practical_proof import NEUTRAL_SCORE, PracticalProof
from src.utils.fresh_answers import wants_fresh_answer

ORIGINAL = "Summarize the text for the user. Never change the quotes. Answer in three sentences."
CANDIDATE = "Summarize the text for the user. Never change the quotes. Answer in exactly three sentences."
TRANSLATED = "Resuma o texto para o usuário. Nunca altere as citações. Responda em três frases, sem mais nada."


TRIAGE, FINAL = ["t0", "t1", "t2"], ["f0", "f1", "f2"]
REQUESTS = [request for pair in zip(TRIAGE, FINAL, strict=True) for request in pair]


class Agent:
    """Para cada pedido da triagem e da prova final, quem o juiz prefere ("new", "old", "tie", ou sempre o
    lado "A" ou "B") ou o erro que acontece."""

    def __init__(self, *triage, final=("old", "old", "old"), requests=REQUESTS):
        self.outcomes = dict(zip(TRIAGE, triage, strict=False)) | dict(zip(FINAL, final, strict=True))
        self.requests = list(requests)
        self.generated = 0
        self.ran = []
        self.compared = []

    def gerar_pedidos(self, skill, quantidade):
        self.generated += 1
        return self.requests

    def executar(self, skill, pedido):
        self.ran.append((skill, pedido))
        return f"{'old' if skill == ORIGINAL else 'new'} answer to {pedido}"

    def comparar(self, objetivo, pedido, resposta_a, resposta_b):
        self.compared.append((objetivo, pedido, resposta_a, resposta_b))
        outcome = self.outcomes[pedido]
        if isinstance(outcome, Exception):
            raise outcome
        sides = {resposta_a.split()[0]: "A", resposta_b.split()[0]: "B", "A": "A", "B": "B"}
        winner = sides.get(outcome, "empate")
        return VereditoComparacao(winner, "motivo do juiz")


@pytest.fixture
def prove():
    with ThreadPoolExecutor(8) as pool:
        def _create(agent, time_left=lambda cap: cap, **kwargs):
            kwargs = {"call_timeout": 5, **kwargs}
            return PracticalProof(agent, ORIGINAL, submit=pool.submit, time_left=time_left, **kwargs)

        yield _create


@pytest.mark.parametrize(
    ("outcomes", "approved", "score"),
    [
        (("new", "new", "new"), True, 1.0),
        (("new", "old", "new"), True, 2 / 3),
        (("new", "new", RuntimeError("caiu")), True, 2 / 3),
        (("new", "tie", "tie"), False, 1 / 3),
        (("new", RuntimeError("caiu"), RuntimeError("caiu")), False, 1 / 3),
        (("new", "old", "old"), False, 1 / 3),
        (("tie", "tie", "tie"), False, 0.0),
        (("old", "old", "old"), False, 0.0),
    ],
)
def test_so_passa_na_triagem_quem_vence_dois_de_tres(prove, outcomes, approved, score):
    proof = prove(Agent(*outcomes))
    assert proof.prepare()

    verdict = proof.judge(CANDIDATE)

    assert verdict.approved is approved
    assert verdict.score == pytest.approx(score)
    assert (verdict.score > NEUTRAL_SCORE) is approved


def test_pedidos_sao_criados_uma_vez_e_a_original_responde_uma_vez_a_cada_um(prove):
    agent = Agent("old", "old", "old")
    proof = prove(agent)
    proof.prepare()

    proof.judge(CANDIDATE)
    proof.judge(CANDIDATE + " Be brief.")

    assert agent.generated == 1
    assert sorted(request for skill, request in agent.ran if skill == ORIGINAL) == TRIAGE
    assert len(agent.compared) == 6


def test_mesmo_texto_nao_ganha_segunda_chance(prove):
    agent = Agent("new", "tie", "old")
    proof = prove(agent)
    proof.prepare()

    assert not proof.judge(CANDIDATE).approved
    agent.outcomes = dict.fromkeys(TRIAGE, "new")

    assert not proof.judge(f"\n{CANDIDATE}\n").approved
    assert len(agent.compared) == 3


def test_juiz_compara_as_cegas_em_ordem_sorteada(prove):
    agent = Agent("new", "new", "new")
    proof = prove(agent, rng=random.Random(7), extra_rules="Use tom formal.")
    proof.prepare()
    for i in range(10):
        assert proof.judge(f"{CANDIDATE} Rule {i}.").approved  # vence nos dois lados

    sides = [a.split()[0] for _, _, a, _ in agent.compared]
    assert 5 < sides.count("new") < 25
    for objective, _, _, _ in agent.compared:
        assert objective.startswith(ORIGINAL)
        assert "Use tom formal." in objective
        assert "Rule" not in objective  # nada no objetivo denuncia a versão nova


def test_original_identica_nao_vai_ao_juiz_nem_e_punida(prove):
    agent = Agent("old", "old", "old")
    proof = prove(agent)
    proof.prepare()

    verdict = proof.judge(f"  {ORIGINAL}\n")

    assert (verdict.approved, verdict.score) == (False, NEUTRAL_SCORE)
    assert agent.compared == []


def test_respostas_iguais_empatam_sem_juiz(prove):
    agent = Agent("new", "new", "new")
    agent.executar = lambda skill, pedido: "a mesma resposta"
    proof = prove(agent)
    proof.prepare()

    assert not proof.judge(CANDIDATE).approved
    assert agent.compared == []


@pytest.mark.parametrize(
    ("candidate", "reason"),
    [
        (f"{ORIGINAL} {'Be kind. ' * 12}", "1 passou do dobro do tamanho"),
        (TRANSLATED, "1 mudou o idioma"),
        ("Summarize the text for the user. Answer in three sentences.", "1 perdeu ou contradisse uma regra"),
    ],
)
def test_tamanho_idioma_e_regra_barram_antes_de_gastar_chamadas(prove, candidate, reason):
    agent = Agent("new", "new", "new")
    proof = prove(agent)
    proof.prepare()
    calls = len(agent.ran)

    assert not proof.judge(candidate).approved

    assert len(agent.ran) == calls
    assert agent.compared == []
    assert reason in proof.why_none_won()


def test_exatamente_o_dobro_do_tamanho_ainda_e_comparada(prove):
    proof = prove(Agent("new", "new", "new"))
    proof.prepare()
    padding = " Be kind and stay calm."
    candidate = (ORIGINAL + padding * 9)[: 2 * len(ORIGINAL)]
    candidate = candidate[:-1] + "."

    assert len(candidate) == 2 * len(ORIGINAL)
    assert proof.judge(candidate).approved
    assert not proof.judge(candidate + "!").approved


def test_sem_seis_pedidos_diferentes_nao_ha_prova(prove):
    agent = Agent(requests=["t0", " t0 ", "", "f0", "t1", "f1", "t2"])
    proof = prove(agent)

    assert proof.prepare() is False
    assert agent.generated == 3  # tentou de novo antes de desistir
    assert proof.why_none_won() == "não consegui criar os pedidos de exemplo para comparar as versões."


def test_pedidos_de_chamadas_diferentes_se_somam_e_a_falha_e_tentada_de_novo(prove):
    agent = Agent("new", "new", "new")
    answers = iter([["t0", "f0", "t1", "f1"], RuntimeError("instável"), ["f1", "t2", "f2", "sobra"]])

    def flaky(skill, quantidade):
        assert quantidade == 6
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    agent.gerar_pedidos = flaky
    proof = prove(agent)

    assert proof.prepare()
    assert proof.judge(CANDIDATE).approved


def test_resposta_vazia_e_erro_nao_vitoria(prove):
    agent = Agent("new", "new", "new")
    agent.executar = lambda skill, pedido: "old answer" if skill == ORIGINAL else "  "
    proof = prove(agent)
    proof.prepare()

    verdict = proof.judge(CANDIDATE)

    assert not verdict.approved
    assert "resposta vazia" in verdict.note


def test_chamada_presa_nao_prende_a_prova(prove):
    release = threading.Event()
    agent = Agent("new", "new", "new")
    answer = agent.executar
    agent.executar = lambda skill, pedido: answer(skill, pedido) if skill == ORIGINAL else str(release.wait(10))
    proof = prove(agent, time_left=lambda cap: min(cap, 0.2))
    proof.prepare()

    start = time.monotonic()
    verdict = proof.judge(CANDIDATE)
    release.set()

    assert not verdict.approved
    assert "o tempo acabou" in verdict.note
    assert time.monotonic() - start < 3


def test_motivo_em_portugues_soma_as_recusas(prove):
    proof = prove(Agent("old", "old", "old"))
    proof.prepare()
    assert proof.why_none_won() == "nenhuma versão nova chegou a ser gerada."

    proof.judge(CANDIDATE)
    proof.judge(TRANSLATED)
    proof.judge(TRANSLATED + " Seja breve.")

    assert proof.why_none_won(minutes=10) == (
        "o limite de 10 minutos acabou; 3 versões novas testadas, nenhuma passou na triagem: 2 mudaram o idioma; "
        "1 não respondeu melhor que a original em pelo menos 2 dos 3 pedidos de exemplo."
    )
    assert proof.why_none_won(cancelled=True) == "a otimização foi cancelada."


# ── prova final ──────────────────────────────────────────────────────────────


def finalist(prove, agent, **kwargs):
    proof = prove(agent, **kwargs)
    assert proof.prepare()
    assert proof.judge(CANDIDATE).approved
    agent.ran.clear()
    agent.compared.clear()
    return proof


def test_final_usa_pedidos_e_respostas_novos_dos_dois_lados_e_julga_nas_duas_ordens(prove):
    agent = Agent("new", "new", "new", final=("new", "new", "new"))
    proof = prove(agent)
    proof.prepare()
    proof.judge(CANDIDATE)
    assert {request for _, request in agent.ran} == set(TRIAGE)  # ninguém viu os reservados
    agent.ran.clear()
    agent.compared.clear()
    fresh, answer = [], agent.executar
    agent.executar = lambda skill, pedido: fresh.append(wants_fresh_answer()) or answer(skill, pedido)

    with ThreadPoolExecutor(8) as pool:  # leva o contexto à thread, como o Optimizer
        proof._submit = lambda fn, *args: pool.submit(contextvars.copy_context().run, fn, *args)
        verdict = proof.confirm(CANDIDATE)

    assert verdict.approved
    assert verdict.note.startswith("respondeu melhor que a original nos 3 pedidos da prova final, nas duas ordens")
    assert sorted(agent.ran) == sorted((skill, request) for skill in (ORIGINAL, CANDIDATE) for request in FINAL)
    assert fresh == [True] * 6
    orders = sorted((request, a.split()[0], b.split()[0]) for _, request, a, b in agent.compared)
    assert orders == [(request, *order) for request in FINAL for order in (("new", "old"), ("old", "new"))]


@pytest.mark.parametrize(
    ("final", "reason"),
    [
        (("new", "new", "old"), "a melhor versão venceu só 2 de 3 pedidos da prova final, e precisava vencer todos."),
        (("new", "tie", "new"), "venceu só 2 de 3"),
        (("A", "new", "new"), "venceu só 2 de 3"),
        (("B", "new", "new"), "venceu só 2 de 3"),
        (("A", "A", "A"), "venceu só 0 de 3"),
        (("new", "new", RuntimeError("caiu")), "o modelo falhou durante a prova final da melhor versão."),
    ],
)
def test_final_so_aprova_com_tres_de_tres_nas_duas_ordens(prove, final, reason):
    verdict = finalist(prove, Agent("new", "new", "new", final=final)).confirm(CANDIDATE)

    assert not verdict.approved
    assert reason in verdict.note.splitlines()[0]


def test_final_com_respostas_iguais_nao_aprova(prove):
    agent = Agent("new", "new", "new", final=("new", "new", "new"))
    proof = finalist(prove, agent)
    agent.executar = lambda skill, pedido: "a mesma resposta"

    assert not proof.confirm(CANDIDATE).approved
    assert agent.compared == []


def test_final_sem_tempo_nao_aprova(prove):
    left = [5]
    proof = finalist(prove, Agent("new", "new", "new", final=("new", "new", "new")), time_left=lambda cap: left[0])
    left[0] = 0

    verdict = proof.confirm(CANDIDATE)

    assert not verdict.approved
    assert verdict.note.startswith("não deu tempo de terminar a prova final da melhor versão.")


def _now(fn, *args):
    """Roda na hora, na mesma thread: com a semente fixa, o sorteio sai sempre igual."""
    future = Future()
    future.set_result(fn(*args))
    return future


@pytest.mark.parametrize("judge", ["always A", "coin"])
def test_juiz_sem_informacao_so_entrega_o_que_a_sorte_permite(judge):
    """Cada otimização leva 8 versões à triagem e a melhor à final, como o ``Optimizer``."""
    rng = random.Random(2026)
    runs, finals, delivered = 2000, 0, 0

    class Blind(Agent):
        def comparar(self, *_):
            return VereditoComparacao("A" if judge == "always A" else rng.choice("AB"), "palpite")

    versions = [f"{CANDIDATE} Note {i}." for i in range(8)]
    for _ in range(runs):
        proof = PracticalProof(
            Blind(), ORIGINAL, submit=_now, time_left=lambda cap: cap, call_timeout=5, rng=random.Random(rng.random())
        )
        proof.prepare()
        best = max(versions, key=lambda version: proof.judge(version).score)
        if proof.judge(best).approved:
            finals += 1
            delivered += proof.confirm(best).approved

    assert finals > 0.99 * runs  # só a triagem deixaria passar quase sempre
    if judge == "always A":
        assert delivered == 0
    else:  # limite teórico: (1/4)^3 = 1/64 = 1,56%; 3 desvios-padrão de folga
        limit = runs / 64
        assert abs(delivered - limit) < 3 * (limit * (1 - 1 / 64)) ** 0.5
