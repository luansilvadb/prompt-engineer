"""Expansão de um nó: composição de estratégias e recusa na prova prática."""

from unittest.mock import MagicMock

import pytest

from src.domain.mcts import MCTSNode
from tests.conftest import FakeProof

ORIGINAL = "Resuma o texto em três frases."


def _answers(*texts):
    return [MagicMock(nova_instrucao=text, critica=f"Crítica de {text}") for text in texts]


def test_composite_is_applied_one_axis_at_a_time(mock_optimizer_factory):
    """Cada eixo da composição reescreve o texto do anterior, e o filho guarda a composição inteira."""
    opt = mock_optimizer_factory(skill_original=ORIGINAL)
    axes = ['compressao_formalizacao', 'enriquecimento_exemplos']
    opt.mutation_bandit.select = MagicMock(return_value=axes)
    middle, final = "Resuma o texto em 3 frases.", "Faça um resumo do texto com 3 frases."
    opt.agent.side_effect = _answers(middle, final)

    child = opt._expand_node(MCTSNode(ORIGINAL))

    assert child.instruction == final
    assert child.critica == f"Crítica de {final}"
    assert child.mutation_strategy == "composite:" + "+".join(axes)
    assert [call.kwargs["instrucao_anterior"] for call in opt.agent.call_args_list] == [ORIGINAL, middle]


def test_composite_with_cognitive_axis_uses_both_agents(mock_optimizer_factory):
    opt = mock_optimizer_factory(skill_original=ORIGINAL)
    opt.mutation_bandit.select = MagicMock(return_value=['mutador_cognitivo', 'compressao_formalizacao'])
    opt.agent_cognitivo.side_effect = _answers("Resuma o texto, sempre em três frases.")
    opt.agent.side_effect = _answers("Faça um resumo do texto com 3 frases.")

    child = opt._expand_node(MCTSNode(ORIGINAL))

    assert child.mutation_strategy == "composite:mutador_cognitivo+compressao_formalizacao"
    assert (opt.agent_cognitivo.call_count, opt.agent.call_count) == (1, 1)


def test_composite_from_history_goes_in_a_single_call(mock_optimizer_factory, monkeypatch):
    """Uma composição do histórico volta do bandit como chave, não como lista: vai inteira numa chamada só, com o
    prazo de uma estratégia isolada, e recusada dá lugar a composições de 2 e de 3 etapas."""
    monkeypatch.setattr("src.optimizer.time.sleep", lambda seconds: None)
    opt = mock_optimizer_factory(skill_original=ORIGINAL, prova_pratica=FakeProof(ORIGINAL, new_wins=False))
    key = "composite:compressao_formalizacao+variacao_tom"
    opt.mutation_bandit.load_priors({key: {"count": 4, "mean_delta": 0.4}})
    versions = (f"Resuma o texto em três frases ({i})." for i in range(6))
    calls = []

    def ask(_agent, timeout_s, **fields):
        calls.append((timeout_s, fields["estrategia_mutacao"]))
        return MagicMock(nova_instrucao=next(versions), critica="c"), 1.0

    opt._ask = ask
    leaf = MCTSNode(ORIGINAL)

    assert opt._expand_node(leaf) is leaf

    assert key in leaf.tried_strategies
    compress, tone = map(opt._strategy_registry.get_prompt, ["compressao_formalizacao", "variacao_tom"])
    joined = f"{compress}\n\n--- PRÓXIMA ESTRATÉGIA ---\n\n{tone}"
    assert calls[0] == (opt.config.llm_timeout, opt._with_standing_orders(joined))
    assert [timeout for timeout, _ in calls[1:]] == [opt.config.composite_timeout_s] * (2 + 3)


def test_rejected_version_does_not_become_a_node(mock_optimizer_factory, monkeypatch):
    """Versão recusada na prova prática: nenhum filho, e a estratégia fica marcada como falha."""
    monkeypatch.setattr("src.optimizer.time.sleep", lambda seconds: None)
    opt = mock_optimizer_factory(skill_original=ORIGINAL, prova_pratica=FakeProof(ORIGINAL, new_wins=False))
    opt.mutation_bandit.select = MagicMock(return_value='compressao_formalizacao')
    opt.agent.return_value = _answers("Faça um resumo do texto com 3 frases.")[0]
    leaf = MCTSNode(ORIGINAL)

    assert opt._expand_node(leaf) is leaf

    assert leaf.children == []
    assert 'compressao_formalizacao' in leaf.tried_strategies
    assert opt._expansion_failure['compressao_formalizacao'] == 1


@pytest.mark.parametrize("reason", ["depth", "sufficient"])
def test_blocked_node_is_not_expanded(mock_optimizer_factory, reason):
    opt = mock_optimizer_factory(skill_original=ORIGINAL)
    leaf = MCTSNode(ORIGINAL, depth=opt.config.max_depth if reason == "depth" else 0)
    leaf.is_sufficient = reason == "sufficient"
    assert opt._expand_node(leaf) is leaf
    opt.agent.assert_not_called()
