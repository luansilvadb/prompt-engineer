from dataclasses import replace
from unittest.mock import MagicMock, call

from src.domain.mcts import MCTSNode

SKILL = "Resuma o texto em três frases."
NEW = "Faça um resumo do texto com 3 frases."


def _logs(opt):
    return [args[0] for args, _ in opt._emitter.emit_log.call_args_list]


def test_optimizer_cognitivo_regression(mock_optimizer_factory):
    opt = mock_optimizer_factory(skill_original="foo")
    assert hasattr(opt, 'agent_cognitivo')
    assert 'mutador_cognitivo' in opt.mutation_bandit._counts


def test_time_gate_aborts_before_expansion(mock_optimizer_factory):
    """Time-gate preventivo deve abortar iteração ANTES de chamar _expand_node."""
    opt = mock_optimizer_factory(skill_original="test")
    # Faz _remaining_time retornar valor < min_time_for_gates_s + 60 (default: 10+60=70)
    opt._remaining_time = MagicMock(return_value=5.0)
    opt.config = replace(opt.config, min_time_for_gates_s=10.0)

    root = MCTSNode(instruction="test")
    opt.selection = MagicMock(return_value=root)
    opt._expand_node = MagicMock()

    should_break, reward = opt._run_mcts_iteration(root)

    assert should_break is True
    assert reward == 0.0
    opt._expand_node.assert_not_called()
    assert any('Tempo restante insuficiente para gates + simulação' in line for line in _logs(opt))


def test_approved_candidate_is_logged_and_saved(mock_optimizer_factory):
    """Candidata aprovada na triagem: vai para o log, vira nó com a nota da triagem e é gravada em arquivo."""
    opt = mock_optimizer_factory(skill_original=SKILL)
    opt.mutation_bandit.select = MagicMock(return_value='variacao_tom')
    opt.agent.return_value = MagicMock(nova_instrucao=NEW, critica="c")
    opt._save_checkpoint = MagicMock()
    root = MCTSNode(SKILL)

    assert opt._run_mcts_iteration(root) == (False, 1.0)

    [child] = root.children
    assert (child.instruction, child.raw_reward, child.gate_ab_score) == (NEW, 1.0, 1.0)
    assert child.feedback.startswith("Triagem: respondeu melhor que a original em 3 de 3")
    assert opt._save_checkpoint.call_args_list == [call(child, 1.0)]
    name = opt._strategy_registry.get_name('variacao_tom')
    assert f'    [Checkpoint Incremental] Gate A/B aprovado: score=1.000, strat={name}' in _logs(opt)
    assert (
        '    [Checkpoint Incremental] Post-Eval aprovado: score=1.000 (completo: A/B=1.000, Post-Eval=1.000)'
        in _logs(opt)
    )


def test_discovery_is_registered_and_logged(mock_optimizer_factory):
    """Descoberta bem-sucedida entra no registro de estratégias e no log."""
    opt = mock_optimizer_factory(skill_original="test")

    key = opt._register_discovery('Contexto Avançado', 'Descreva o contexto de uso antes das regras.')

    assert key in opt._known_strategies()
    assert opt._strategy_registry.get_name(key) == 'Contexto Avançado'
    assert f'    [Checkpoint Incremental] Descoberta salva: strat=Contexto Avançado, eixo={key}' in _logs(opt)
