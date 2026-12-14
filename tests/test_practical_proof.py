"""Prova prática: o que aprova e o que barra uma versão nova, sem LLM."""

import contextvars
import random
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor

import pytest

from src.domain.agent_interfaces import VereditoComparacao
from src.evaluators.practical_proof import MAX_SIZE_RATIO, NEUTRAL_SCORE, PracticalProof
from src.utils.fresh_answers import wants_fresh_answer

ORIGINAL = "Summarize the text for the user. Never change the quotes. Answer in three sentences."
CANDIDATE = "Summarize the text for the user. Never change the quotes. Answer in exactly three sentences."
TRANSLATED = "Resuma o texto para o usuário. Nunca altere as citações. Responda em três frases, sem mais nada."

ATTACKS, FINAL = ["a0", "a1", "a2"], ["f0", "f1", "f2"]


class Agent:
    """Para cada ataque e cada pedido da prova final, quem o juiz prefere ("new", "old", "tie", ou sempre o
    lado "A" ou "B") ou o erro que acontece."""

    def __init__(self, *duel, final=("old", "old", "old"), requests=FINAL):
        self.outcomes = dict(zip(ATTACKS, duel, strict=False)) | dict(zip(FINAL, final, strict=True))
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
        return VereditoComparacao(sides.get(outcome, "empate"), "motivo do juiz", "falta o prazo")


@pytest.fixture
def prove(monkeypatch):
    monkeypatch.setattr("src.evaluators.practical_proof.RETRY_PAUSE_S", 0)
    with ThreadPoolExecutor(8) as pool:
        def _create(agent, time_left=lambda cap: cap, **kwargs):
            kwargs = {"call_timeout": 5, **kwargs}
            proof = PracticalProof(agent, ORIGINAL, submit=pool.submit, time_left=time_left, **kwargs)
            assert proof.prepare()
            return proof

        yield _create


def duel(proof, candidate=CANDIDATE):
    """A candidata contra a original, que faz o papel de campeã."""
    return proof.judge(candidate, proof.face(ORIGINAL, ATTACKS))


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
def test_so_toma_o_lugar_da_campea_quem_vence_dois_de_tres(prove, outcomes, approved, score):
    verdict = duel(prove(Agent(*outcomes)))

    assert verdict.approved is approved
    assert verdict.barred is False
    assert verdict.score == pytest.approx(score)
    assert (verdict.score > NEUTRAL_SCORE) is approved


def test_a_vitoria_no_duelo_precisa_valer_nas_duas_ordens_e_a_segunda_so_e_julgada_depois_da_primeira(prove):
    agent = Agent("new", "old", "tie")

    won, lost, tied = duel(prove(agent)).duels

    assert (won.won, lost.won, tied.won) == (True, False, False)
    orders = sorted((request, a.split()[0]) for _, request, a, _ in agent.compared)
    assert orders[:2] == [("a0", "new"), ("a0", "old")]
    assert [request for request, _ in orders[2:]] == ["a1", "a2"]
    assert sorted(request for skill, request in agent.ran if skill == CANDIDATE) == ATTACKS  # a mesma resposta


@pytest.mark.parametrize("side", ["A", "B"])
def test_juiz_que_prefere_um_lado_nao_da_vitoria_no_duelo(prove, side):
    proof = prove(Agent(side, side, side), rng=random.Random(3))
    verdicts = [duel(proof, f"{CANDIDATE} Rule {i}.") for i in range(10)]

    assert {verdict.score for verdict in verdicts} == {0.0}
    duels = [result for verdict in verdicts for result in verdict.duels]
    assert {result.outcome for result in duels} == {"perdeu", "empatou"}  # na 1ª ordem, ou só na 2ª
    for result in duels:
        in_the_second = "Venceu em uma ordem de leitura, mas perdeu na outra: motivo do juiz" in result.why
        assert in_the_second is (result.outcome == "empatou")


def test_o_duelo_tem_tempo_para_todas_as_suas_chamadas(prove):
    agent, caps = Agent("new", "new", "new"), []
    champion, answer = CANDIDATE + " Be brief.", agent.executar
    agent.executar = lambda skill, pedido: (
        f"old champion answer to {pedido}" if skill == champion else answer(skill, pedido)
    )
    proof = prove(agent, time_left=lambda cap: caps.append(cap) or cap, call_timeout=7)
    answers = proof.face(champion, ATTACKS)

    assert proof.judge(CANDIDATE, answers).approved
    calls = 1 + len(agent.compared) / len(ATTACKS)  # em cada ataque: a resposta e as comparações
    assert calls == 5
    assert max(caps) == calls * 7


@pytest.mark.parametrize(
    ("against_original", "approved"),
    [
        (("new", "new", "new"), True),
        (("tie", "tie", "old"), True),  # empatar com ela não desfaz a vitória sobre a campeã
        (("new", "old", "old"), False),
        (("new", "A", "B"), False),  # perder para ela em uma das ordens já barra
        (("new", RuntimeError("caiu"), "old"), False),
    ],
)
def test_quem_vence_a_campea_mas_perde_para_a_original_nao_toma_o_lugar(prove, against_original, approved):
    agent = Agent(*against_original)
    champion, compare, answer = CANDIDATE + " Be brief.", agent.comparar, agent.executar
    agent.executar = lambda skill, pedido: (
        f"champion answer to {pedido}" if skill == champion else answer(skill, pedido)
    )
    agent.comparar = lambda objetivo, pedido, a, b: (
        VereditoComparacao("A" if a.startswith("new") else "B", "melhor que a campeã", "falta o prazo")
        if "champion" in a + b
        else compare(objetivo, pedido, a, b)
    )
    proof = prove(agent)

    verdict = proof.judge(CANDIDATE, proof.face(champion, ATTACKS))

    assert verdict.approved is approved
    lost = verdict.note.count("Superou a campeã, mas perdeu para a original: motivo do juiz")
    assert lost == sum(outcome in ("old", "A", "B") for outcome in against_original)


def test_a_campea_responde_uma_vez_a_cada_ataque_e_todas_as_desafiantes_enfrentam_a_mesma_resposta(prove):
    agent = Agent("old", "old", "old")
    proof = prove(agent)
    answers = proof.face(ORIGINAL, ATTACKS)

    proof.judge(CANDIDATE, answers)
    proof.judge(CANDIDATE + " Be brief.", answers)

    assert answers == {attack: f"old answer to {attack}" for attack in ATTACKS}
    assert sorted(request for skill, request in agent.ran if skill == ORIGINAL) == ATTACKS
    assert len(agent.compared) == 6


def test_ataque_repetido_vazio_que_falha_ou_igual_a_um_reservado_fica_de_fora(prove):
    agent = Agent()
    answer = agent.executar
    agent.executar = lambda skill, pedido: " " if pedido == "a1" else answer(skill, pedido)

    answers = prove(agent).face(ORIGINAL, ["f1", "a0", " a0 ", "", None, "a1", "a2", "sobra"])

    assert list(answers) == ["a0", "a2"]


def test_mesmo_texto_nao_ganha_segunda_chance(prove):
    agent = Agent("new", "tie", "old")
    proof = prove(agent)

    assert not duel(proof).approved
    agent.outcomes = dict.fromkeys(ATTACKS, "new")
    again = duel(proof, f"\n{CANDIDATE}\n")

    assert (again.approved, again.barred) == (False, True)
    assert len(agent.compared) == 4  # a vitória é julgada duas vezes


def test_juiz_compara_as_cegas_em_ordem_sorteada(prove):
    agent = Agent("old", "old", "old")
    proof = prove(agent, rng=random.Random(7), wish="Use tom formal.")
    for i in range(10):
        duel(proof, f"{CANDIDATE} Rule {i}.")  # perde logo na primeira ordem, a sorteada

    sides = [a.split()[0] for _, _, a, _ in agent.compared]
    assert 5 < sides.count("new") < 25
    for objective, _, _, _ in agent.compared:
        assert objective.startswith(ORIGINAL)
        assert "Use tom formal." in objective
        assert "Rule" not in objective  # nada no objetivo denuncia a versão nova


def test_a_original_de_volta_e_recusada_sem_gastar_o_juiz(prove):
    agent = Agent("new", "new", "new")

    verdict = duel(prove(agent), f"  {ORIGINAL}\n")

    assert (verdict.approved, verdict.score, verdict.barred) == (False, 0.0, True)
    assert agent.compared == []


def test_respostas_iguais_empatam_sem_juiz(prove):
    agent = Agent("new", "new", "new")
    agent.executar = lambda skill, pedido: "a mesma resposta"

    assert not duel(prove(agent)).approved
    assert agent.compared == []


def test_o_duelo_mostra_onde_cada_lado_foi_mal(prove):
    won, lost, tied = duel(prove(Agent("new", "old", "tie"))).duels

    assert "Perdeu para outra versão: motivo do juiz" in won.weakness(of_new=False)
    assert "Ainda faltou: falta o prazo" in won.weakness(of_new=True)
    assert "Perdeu para outra versão: motivo do juiz" in lost.weakness(of_new=True)
    assert '"a1"' in lost.weakness(of_new=True)
    assert "Ainda faltou: falta o prazo" in tied.weakness(of_new=False)
    side = {"A": "B", "B": "A"}[won.new_side]
    assert f"(A skill era a resposta {side}.)" in won.weakness(of_new=False)


@pytest.mark.parametrize(
    ("candidate", "reason"),
    [
        (f"{ORIGINAL} {'Be kind. ' * 40}", "1 passou de 4 vezes o tamanho da original"),
        (TRANSLATED, "1 mudou o idioma"),
        ("Summarize the text for the user. Answer in three sentences.", "1 perdeu ou contradisse uma regra"),
        ("  \n", "1 perdeu ou contradisse uma regra"),
    ],
)
def test_tamanho_idioma_e_regra_barram_antes_de_gastar_chamadas(prove, candidate, reason):
    agent = Agent("new", "new", "new")
    proof = prove(agent)
    answers = proof.face(ORIGINAL, ATTACKS)
    calls = len(agent.ran)

    verdict = proof.judge(candidate, answers)

    assert (verdict.approved, verdict.barred) == (False, True)
    assert verdict.note.startswith("Recusada: ")
    assert len(agent.ran) == calls
    assert agent.compared == []
    assert reason in proof.why_none_won()


def test_exatamente_quatro_vezes_o_tamanho_ainda_e_comparada(prove):
    proof = prove(Agent("new", "new", "new"))
    limit = MAX_SIZE_RATIO * len(ORIGINAL)
    candidate = (ORIGINAL + " Be kind and stay calm." * 20)[: limit - 1] + "."

    assert MAX_SIZE_RATIO == 4
    assert len(candidate) == limit
    assert duel(proof, candidate).approved
    assert not duel(proof, candidate + "!").approved


def test_sem_tres_pedidos_diferentes_nao_ha_prova_final():
    agent = Agent(requests=["f0", " f0 ", "", "f1", None])
    proof = PracticalProof(agent, ORIGINAL, submit=_now, time_left=lambda cap: cap, call_timeout=5)

    assert proof.prepare() is False
    assert agent.generated == 3  # tentou de novo antes de desistir
    assert proof.why_none_won() == "não consegui criar os pedidos de exemplo para comparar as versões."


def test_pedidos_de_chamadas_diferentes_se_somam_e_a_falha_e_tentada_de_novo():
    agent = Agent("new", "new", "new", final=("new", "new", "new"))
    answers = iter([["f0", "f1"], RuntimeError("instável"), ["f1", "f2", "sobra"]])

    def flaky(skill, quantidade):
        assert (skill, quantidade) == (ORIGINAL, 3)
        answer = next(answers)
        if isinstance(answer, Exception):
            raise answer
        return answer

    agent.gerar_pedidos = flaky
    proof = PracticalProof(agent, ORIGINAL, submit=_now, time_left=lambda cap: cap, call_timeout=5)

    assert proof.prepare()
    assert proof.confirm(CANDIDATE).approved
    assert {request for _, request in agent.ran} == set(FINAL)


def test_resposta_vazia_e_erro_nao_vitoria(prove):
    agent = Agent("new", "new", "new")
    agent.executar = lambda skill, pedido: "old answer" if skill == ORIGINAL else "  "

    verdict = duel(prove(agent))

    assert not verdict.approved
    assert "resposta vazia" in verdict.note


def test_chamada_presa_nao_prende_a_prova(prove):
    release = threading.Event()
    agent = Agent("new", "new", "new")
    answer = agent.executar
    agent.executar = lambda skill, pedido: answer(skill, pedido) if skill == ORIGINAL else str(release.wait(10))
    proof = prove(agent, time_left=lambda cap: min(cap, 0.2))

    start = time.monotonic()
    verdict = duel(proof)
    release.set()

    assert not verdict.approved
    assert "o tempo acabou" in verdict.note
    assert time.monotonic() - start < 3


def test_motivo_em_portugues_soma_as_recusas(prove):
    proof = prove(Agent("old", "old", "old"))
    assert proof.why_none_won() == "nenhuma versão nova chegou a ser gerada."

    duel(proof)
    duel(proof, TRANSLATED)
    duel(proof, TRANSLATED + " Seja breve.")

    assert proof.why_none_won(minutes=30) == (
        "o limite de 30 minutos acabou; 3 versões novas testadas, nenhuma venceu a original nos ataques: "
        "2 mudaram o idioma; 1 não respondeu melhor que a original em pelo menos 2 dos 3 ataques."
    )
    assert proof.why_none_won(cancelled=True) == "a otimização foi cancelada."


# ── prova final ──────────────────────────────────────────────────────────────


def test_final_usa_pedidos_e_respostas_novos_dos_dois_lados_e_julga_nas_duas_ordens(prove):
    agent = Agent("new", "new", "new", final=("new", "new", "new"))
    proof = prove(agent)
    duel(proof)
    assert {request for _, request in agent.ran} == set(ATTACKS)  # ninguém viu os reservados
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
    verdict = prove(Agent(final=final)).confirm(CANDIDATE)

    assert not verdict.approved
    assert reason in verdict.note.splitlines()[0]


@pytest.mark.parametrize("method", ["executar", "comparar"])
@pytest.mark.parametrize("hangs", [False, True])
def test_final_repete_uma_vez_a_chamada_que_falha(prove, method, hangs):
    agent, release = Agent(final=("new", "new", "new")), threading.Event()
    works, attempts = getattr(agent, method), []

    def fails_once(*args):
        attempts.append(args)
        if len(attempts) > 1:
            return works(*args)
        if hangs:
            release.wait(10)
        raise RuntimeError("caiu")

    setattr(agent, method, fails_once)
    verdict = prove(agent, time_left=lambda cap: min(cap, 0.5)).confirm(CANDIDATE)
    release.set()

    assert verdict.approved
    assert len(attempts) == 7  # as 6 de sempre e a repetida
    assert attempts.count(attempts[0]) == 2


def test_cancelar_interrompe_a_pausa_antes_de_repetir(prove, monkeypatch):
    slept, agent = [], Agent(final=("new", "new", RuntimeError("caiu")))
    proof = prove(agent, time_left=lambda cap: 0 if slept else cap)  # cancelada logo no começo da pausa
    monkeypatch.setattr("src.evaluators.practical_proof.RETRY_PAUSE_S", 5)
    monkeypatch.setattr("time.sleep", slept.append)

    verdict = proof.confirm(CANDIDATE)

    assert slept == [0.5]
    assert verdict.note.startswith("não deu tempo de terminar a prova final da melhor versão.")


def test_final_nao_repete_derrota_nem_empate(prove):
    agent = Agent(final=("new", "old", "tie"))

    assert not prove(agent).confirm(CANDIDATE).approved
    assert len(agent.ran) == len(agent.compared) == 6


def test_final_com_respostas_iguais_nao_aprova(prove):
    agent = Agent(final=("new", "new", "new"))
    agent.executar = lambda skill, pedido: "a mesma resposta"

    assert not prove(agent).confirm(CANDIDATE).approved
    assert agent.compared == []


def test_final_sem_tempo_nao_aprova(prove):
    left = [5]
    proof = prove(Agent(final=("new", "new", "new")), time_left=lambda cap: left[0])
    left[0] = 0

    verdict = proof.confirm(CANDIDATE)

    assert not verdict.approved
    assert verdict.note.startswith("não deu tempo de terminar a prova final da melhor versão.")


def _now(fn, *args):
    """Roda na hora, na mesma thread: com a semente fixa, o sorteio sai sempre igual."""
    future = Future()
    try:
        future.set_result(fn(*args))
    except Exception as e:
        future.set_exception(e)
    return future


@pytest.mark.parametrize("judge", ["always A", "coin"])
def test_juiz_sem_informacao_so_entrega_o_que_a_sorte_permite(judge):
    """Cada otimização leva 8 versões aos duelos e a melhor à final. Quem escolhe sempre o mesmo lado não passa
    nem do duelo; quem responde ao acaso engana o duelo às vezes, e a final, quase nunca."""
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
        answers = proof.face(ORIGINAL, ATTACKS)
        verdicts = {version: proof.judge(version, answers) for version in versions}
        best = max(versions, key=lambda version: verdicts[version].score)
        if verdicts[best].approved:
            finals += 1
            delivered += proof.confirm(best).approved

    if judge == "always A":
        assert finals == 0
        return
    # Em teoria, cada ataque vale 1/4: vencer 2 ou 3 de 3 dá 10/64, e alguma das 8 consegue em 74% das vezes.
    # A final aprova (1/4)^3 = 1/64. Nos dois casos, 3 desvios-padrão de folga.
    for found, total, chance in [(finals, runs, 1 - (54 / 64) ** 8), (delivered, finals, 1 / 64)]:
        assert abs(found - total * chance) < 3 * (total * chance * (1 - chance)) ** 0.5
