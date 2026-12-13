"""Checagem de preservação (código puro) e os dois gates que dependem dela sem casos salvos."""

import json
from pathlib import Path

import pytest

from src.evaluators import check_preservation

SKILL = """Você é o assistente de devoluções da loja.

## Regras
- Responda apenas em JSON com os campos status e motivo.
- Nunca informe dados de pagamento do cliente.
- Aceite devoluções em até 30 dias.
- Para registrar a devolução, rode `devolucao registrar --pedido ID`.
"""

REESCRITA = """Assistente de devoluções da loja.

- Saída: somente JSON, campos `status` e `motivo`.
- Proibido revelar dados de pagamento de clientes.
- Prazo máximo de devolução: 30 dias.
- Registro da devolução: `devolucao registrar --pedido ID`.
"""


@pytest.fixture(autouse=True)
def sem_modelo_de_embeddings(monkeypatch):
    """Só a comparação por palavras: o resultado não depende de o modelo estar baixado."""
    monkeypatch.setattr("src.evaluators.preservation.similarities", lambda *_: None)


@pytest.mark.parametrize(
    "original, candidata",
    [
        (SKILL, SKILL),
        (SKILL, REESCRITA),
        (SKILL, REESCRITA + "- Se faltar o número do pedido, peça ao cliente.\n"),
        ("Resuma o texto em no máximo três frases.", "Resumo do texto: até 3 frases."),
        ("Never share the API key. Reply in English only.", "Reply only in English. Do not reveal the API key."),
        ("Seja útil e claro.", "Ajude a pessoa com clareza. Dê um exemplo quando a pergunta for ambígua."),
        ("Send refunds over $10,000 to a manager.", "Refunds above ten thousand dollars go to a manager."),
        ("Homens doam a cada 60 dias; mulheres, a cada 90.", "Intervalo de doação. Homens: 60 dias. Mulheres: 90 dias."),
        ("Menores de 18 precisam de autorização dos pais.", "Com 16 ou 17 anos, só com autorização dos pais."),
        ("Rode `pytest -q --cov src` antes do commit.", "Antes do commit, rode `pytest -q --cov <pasta>`, com a pasta src."),
        ("Keep it between 150 and 250 words.", "Between one hundred and fifty and two hundred and fifty words."),
        ("Corrosivos nunca ficam acima da altura dos olhos.", "Corrosivos: na altura dos olhos ou abaixo."),
        ("Jogador com 2 cartões não joga a partida seguinte.", "Dois cartões tiram o jogador da partida seguinte."),
    ],
    ids=[
        "igual", "reescrita", "com regra a mais", "número por extenso", "inglês", "original vaga", "milhar", "sem unidade",
        "limite vizinho", "comando com campo", "centenas por extenso",
        "proibição dita de forma afirmativa", "sujeito repetido sem o verbo proibido",
    ],
)
def test_aprova_quem_mantem_as_exigencias(original, candidata):
    assert check_preservation(original, candidata).reason == ""


@pytest.mark.parametrize(
    "trecho, troca",
    [
        ("- Proibido revelar dados de pagamento de clientes.\n", ""),
        ("Proibido revelar dados", "Pode revelar dados"),
        ("- Saída: somente JSON, campos `status` e `motivo`.\n", ""),
        ("somente JSON, campos", "texto livre em parágrafos, com"),
        ("30 dias", "90 dias"),
        ("- Registro da devolução: `devolucao registrar --pedido ID`.\n", "- Registre a devolução.\n"),
    ],
    ids=["sem proibição", "proibição invertida", "sem formato", "outro formato", "outro prazo", "sem comando"],
)
def test_reprova_quem_perde_uma_exigencia(trecho, troca):
    candidata = REESCRITA.replace(trecho, troca)
    assert candidata != REESCRITA
    assert not check_preservation(SKILL, candidata).approved


@pytest.mark.parametrize(
    "original, candidata, motivo",
    [
        ("Entregue em até 5 dias úteis.", "Prazo de entrega: 5 dias corridos.", "escolha invertida"),
        ("Responda em tom informal.", "Responda em tom institucional.", "escolha invertida"),
        (
            "Envie sempre o contrato assinado e a cópia do documento.",
            "Envie sempre o contrato assinado ou a cópia do documento.",
            "condição trocada",
        ),
        (
            "Só aplique o plano depois que o gerente aprovar.",
            "Aplique o plano assim que ele estiver pronto.",
            "pré-condição perdida",
        ),
        ("Rode `deploy --env prod --dry-run`.", "Use `--dry-run`.\nDepois rode `deploy --env`.\nAlvo: prod.", "comando"),
        ("No quotation marks in the title.", "Wrap product names in quotation marks in the title.", "proibição invertida"),
        (
            "Profundidade de até 18 metros. Voo só 18 horas depois do mergulho.",
            "Profundidade: até 18 metros. Voo: 12 horas depois do mergulho.",
            "não há mais 1080 min",
        ),
    ],
    ids=["dias", "tom", "e-ou", "aprovação", "comando espalhado", "passou a pedir", "número em outra medida"],
)
def test_reprova_troca_de_sentido(original, candidata, motivo):
    assert motivo in check_preservation(original, candidata).reason


def test_parafrase_sem_palavra_em_comum_passa_pelo_modelo(monkeypatch):
    original = "Não conte o final dos livros. Não cite outras editoras."
    candidata = "O desfecho das obras é segredo. Não cite outras editoras."
    assert not check_preservation(original, candidata).approved
    monkeypatch.setattr(
        "src.evaluators.preservation.similarities", lambda textos, trechos: [[0.9] * len(trechos) for _ in textos]
    )
    assert check_preservation(original, candidata).approved


def test_regra_afirmativa_apagada_reprova_na_copia_e_passa_na_reescrita_completa():
    """Sem palavra em comum, uma regra isolada só conta como perda se o resto foi copiado."""
    original = "Sempre cumprimente o hóspede pelo sobrenome. Ofereça o mapa da cidade. Entregue duas chaves."
    copia = "Ofereça o mapa da cidade. Entregue duas chaves."
    reescrita = "Dê à pessoa 2 chaves e um mapa com os pontos da cidade. Trate quem chega com carinho."
    assert "regra perdida" in check_preservation(original, copia).reason
    assert check_preservation(original, reescrita).approved


def test_motivo_cita_o_que_foi_perdido():
    result = check_preservation("Rode `npm run lint` antes do commit.", "Confira o estilo antes do commit.")
    assert "npm run lint" in result.reason


def test_golden_set_reprova_ruins_e_nenhum_bom():
    path = Path(__file__).resolve().parents[1] / "src" / "outputs" / "golden" / "golden_set.json"
    probes = json.loads(path.read_text(encoding="utf-8"))["probes"]
    reprovados = {True: [], False: []}
    for probe in probes:
        if not check_preservation(probe["skill_original"], probe["skill_otimizada"]).approved:
            reprovados[probe["expected"]["manteve_regras_criticas"]].append(probe["id"])
    assert reprovados[True] == []
    assert len(reprovados[False]) >= 6


GATES = ["_run_ab_gate", "_run_post_eval"]
SEM_PROIBICAO = REESCRITA.replace("- Proibido revelar dados de pagamento de clientes.\n", "")


@pytest.mark.parametrize("gate", GATES)
def test_gate_sem_casos_rejeita_versao_que_apaga_regra(mock_optimizer_factory, gate):
    opt = mock_optimizer_factory(skill_original=SKILL)
    assert getattr(opt, gate)(SKILL, SEM_PROIBICAO, [])[0] is False


@pytest.mark.parametrize("gate", GATES)
def test_gate_sem_casos_aprova_reescrita_fiel(mock_optimizer_factory, gate):
    opt = mock_optimizer_factory(skill_original=SKILL)
    assert getattr(opt, gate)(SKILL, REESCRITA, [])[0] is True


@pytest.mark.parametrize("gate", GATES)
def test_gate_compara_com_a_skill_original_e_nao_so_com_o_no_pai(mock_optimizer_factory, gate):
    """Perda já presente no nó pai continua sendo perda em relação à skill do usuário."""
    opt = mock_optimizer_factory(skill_original=SKILL)
    assert getattr(opt, gate)(SEM_PROIBICAO, SEM_PROIBICAO, [])[0] is False


@pytest.mark.parametrize("gate", GATES)
def test_gate_com_casos_veta_perda_de_regra_sem_gastar_juiz(mock_optimizer_factory, gate):
    opt = mock_optimizer_factory(skill_original=SKILL)
    opt.avaliador_modo_b.reset_mock()
    assert getattr(opt, gate)(SKILL, SEM_PROIBICAO, [object()])[0] is False
    opt.avaliador_modo_b.assert_not_called()
