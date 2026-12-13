"""Prova prática: o que aprova e o que barra uma versão nova, sem LLM."""

import random
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from src.domain.agent_interfaces import VereditoComparacao
from src.evaluators.practical_proof import NEUTRAL_SCORE, PracticalProof

ORIGINAL = "Summarize the text for the user. Never change the quotes. Answer in three sentences."
CANDIDATE = "Summarize the text for the user. Never change the quotes. Answer in exactly three sentences."
TRANSLATED = "Resuma o texto para o usuário. Nunca altere as citações. Responda em três frases, sem mais nada."


class Agent:
    """``outcomes``: para cada pedido, quem o juiz prefere ("new", "old", "tie") ou o erro que acontece."""

    def __init__(self, *outcomes, requests=("r0", "r1", "r2")):
        self.outcomes = outcomes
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
        outcome = self.outcomes[self.requests.index(pedido)]
        if isinstance(outcome, Exception):
            raise outcome
        winner = {resposta_a.split()[0]: "A", resposta_b.split()[0]: "B"}.get(outcome, "empate")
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
def test_so_passa_quem_vence_dois_de_tres(prove, outcomes, approved, score):
    proof = prove(Agent(*outcomes))
    assert proof.prepare()

    verdict = proof.judge(CANDIDATE)

    assert verdict.approved is approved
    assert verdict.score == pytest.approx(score)
    assert (verdict.score > NEUTRAL_SCORE) is approved  # na tela, a aprovada fica sempre acima da original


def test_pedidos_sao_criados_uma_vez_e_a_original_responde_uma_vez_a_cada_um(prove):
    agent = Agent("old", "old", "old")
    proof = prove(agent)
    proof.prepare()

    proof.judge(CANDIDATE)
    proof.judge(CANDIDATE + " Be brief.")

    assert agent.generated == 1
    assert sorted(request for skill, request in agent.ran if skill == ORIGINAL) == ["r0", "r1", "r2"]
    assert len(agent.compared) == 6


def test_mesmo_texto_nao_ganha_segunda_chance(prove):
    agent = Agent("new", "tie", "old")
    proof = prove(agent)
    proof.prepare()

    assert not proof.judge(CANDIDATE).approved
    agent.outcomes = ("new", "new", "new")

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


def test_sem_tres_pedidos_diferentes_nao_ha_prova(prove):
    agent = Agent(requests=["r0", " r0 ", "", "r1"])
    proof = prove(agent)

    assert proof.prepare() is False
    assert agent.generated == 3  # tentou de novo antes de desistir
    assert proof.why_none_won() == "não consegui criar os pedidos de exemplo para comparar as versões."


def test_pedido_que_falha_na_primeira_vez_e_tentado_de_novo(prove):
    agent = Agent("new", "new", "new")
    answers = iter([RuntimeError("instável"), ["r0", "r1", "r2", "r3"]])

    def flaky(skill, quantidade):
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
        "o limite de 10 minutos acabou; 3 versões novas testadas, nenhuma aprovada: 2 mudaram o idioma; "
        "1 não respondeu melhor que a original em pelo menos 2 dos 3 pedidos de exemplo."
    )
    assert proof.why_none_won(cancelled=True) == "a otimização foi cancelada."
