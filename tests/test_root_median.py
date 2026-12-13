"""root_median_samples > 1: cada amostra é uma chamada nova ao juiz, não a nota em cache."""

from dataclasses import replace
from unittest.mock import patch

import dspy
import pytest

from src.domain.mcts import MCTSNode
from src.infrastructure.dspy_impl import DSPyAvaliadorModoB, NormalizingLM
from src.signatures import AvaliacaoModoB

SKILL = "Revise o texto do usuário. Nunca altere citações. Responda em português."
# A original não vai ao juiz (empata consigo mesma); para medir a mediana é preciso outro texto.
OUTRA = SKILL + " Aponte cada correção."


class JuizSimulado:
    """Juiz que dá uma nota diferente a cada chamada."""

    def __init__(self, notas):
        self.notas = list(notas)
        self.chamadas = 0

    def __call__(self, **_):
        nota = self.notas[self.chamadas]
        self.chamadas += 1
        return AvaliacaoModoB(
            manteve_regras_criticas=True,
            nota_clareza=nota,
            nota_formatacao=nota,
            nota_robustez=nota,
            nota_densidade_informacional=nota,
            nota_acionabilidade=nota,
            nota_anti_fragilidade=nota,
            feedback_detalhado=f"nota {nota}",
            defeitos_encontrados=[],
        )


@pytest.fixture
def optimizer_com_juiz(mock_optimizer_factory):
    def _create(notas, amostras=3):
        opt = mock_optimizer_factory(skill_original=SKILL, avaliador_modo_b=JuizSimulado(notas))
        opt.config = replace(opt.config, root_median_samples=amostras)
        return opt

    return _create


def test_raiz_com_tres_amostras_faz_tres_chamadas_e_usa_a_mediana(optimizer_com_juiz):
    opt = optimizer_com_juiz([90.0, 50.0, 70.0])
    root = MCTSNode(OUTRA)

    opt._evaluate_root(root, opt.config.root_median_samples)

    assert opt.avaliador_modo_b.chamadas == 3
    assert "nota 70" in root.feedback  # feedback da amostra mediana, não de outra
    assert root.raw_reward == opt.simulation(OUTRA)[0]  # a mediana passa a ser a nota em cache
    assert opt.avaliador_modo_b.chamadas == 3


def test_melhor_no_e_reavaliado_e_a_guarda_usa_a_mediana(optimizer_com_juiz):
    """Nota alta de sorte na busca; a mediana das reavaliações é pior que a raiz."""
    opt = optimizer_com_juiz([40.0, 95.0, 30.0])
    root, child = MCTSNode(SKILL), MCTSNode(OUTRA)
    root.raw_reward, child.raw_reward = 0.7, 0.95

    with patch.object(opt, "_select_and_log_best_node", return_value=(child, 0.7)):
        assert opt._format_best_node(root) == root.instruction

    assert opt.avaliador_modo_b.chamadas == 3


def test_cancelamento_antes_da_primeira_amostra_nao_quebra(optimizer_com_juiz):
    opt = optimizer_com_juiz([])
    opt._emitter.is_cancelled.return_value = True
    root = MCTSNode(SKILL)

    opt._evaluate_root(root, 3)

    assert root.raw_reward == 0.0


def test_tres_amostras_chegam_ao_provedor_apesar_do_cache_do_dspy(mock_optimizer_factory, provedor_local):
    """Os três prompts são idênticos: sem ``fresh_answers`` o cache do DSPy responderia dois deles."""
    endereco, pedidos = provedor_local
    lm = NormalizingLM(dspy.LM("openai/juiz-simulado", api_key="x", api_base=endereco, temperature=0.0))
    opt = mock_optimizer_factory(skill_original=SKILL, avaliador_modo_b=DSPyAvaliadorModoB())
    root = MCTSNode(OUTRA)

    with dspy.context(lm=lm, adapter=dspy.JSONAdapter()):
        opt._evaluate_root(root, 3)

    assert len(pedidos) == 3
    assert "pedido" in root.feedback
    assert root.raw_reward > 0
