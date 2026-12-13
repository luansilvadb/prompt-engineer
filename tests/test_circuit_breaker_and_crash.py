"""
Testes de Circuit Breaker e Crash Prevention no Optimizer.

Cobre:
  - Crash NoneType: _discover_strategy não crasha quando nome_estrategia é None.
  - Circuit Breaker Preventivo: _discover_strategy não submete LLM quando deadline passou.
  - Preservação de strat no log: _last_iter_strategy reflete estratégia real mesmo com abort.
  - Abort de Batch: _run_single_iteration pula iterações quando _remaining_time <= 0.
"""

from dataclasses import replace
from unittest.mock import MagicMock

from src.domain.agent_interfaces import DiscoveredStrategy
from src.domain.mcts import MCTSNode


def test_discover_strategy_handles_none_nome_estrategia(mock_optimizer_factory):
    """Quando o LLM retorna nome_estrategia=None, a descoberta cai na primeira estratégia conhecida, sem crash."""
    opt = mock_optimizer_factory()
    opt.strategy_discoverer.return_value = DiscoveredStrategy(nome_estrategia=None, prompt_estrategia="algum prompt")
    opt.mutation_bandit.select = MagicMock(return_value='__DISCOVER__')

    result = opt._pick_strategy(MCTSNode("skill original", feedback="feedback"))

    assert result == opt._known_strategies()[0] != '__DISCOVER__'
    opt._emitter.emit_log.assert_any_call('[Discovery] nome_estrategia vazio/None, usando fallback')


def test_circuit_breaker_prevents_llm_submit_when_deadline_passed(mock_optimizer_factory):
    """Quando _remaining_time <= 0, _discover_strategy não chama o modelo."""
    opt = mock_optimizer_factory()
    opt._remaining_time = MagicMock(return_value=0.0)

    result = opt._discover_strategy(MCTSNode("skill original", feedback="feedback"))

    opt.strategy_discoverer.assert_not_called()
    assert result is None
    assert opt._iteration_circuit_broken is True
    opt._emitter.emit_log.assert_any_call(
        '    [Circuit Breaker] Deadline já passado, abortando submissão de discovery'
    )


def test_last_iter_strategy_preserved_when_abort_after_expansion(mock_optimizer_factory):
    """O tempo que acaba durante a expansão não apaga o filho já provado nem a estratégia dele do log."""
    opt = mock_optimizer_factory()
    root = MCTSNode(instruction="root")
    child = MCTSNode(instruction="child", parent=root, mutation_strategy="compressao", depth=1)
    child.gate_ab_score = 1.0
    opt._save_checkpoint = MagicMock()
    opt._expand_node = MagicMock(return_value=child)
    opt._check_iteration_abort = MagicMock(side_effect=[False, True])

    assert opt._run_mcts_iteration(root) == (False, 1.0)
    assert opt._last_iter_strategy == 'compressao'
    assert opt._last_iter_depth == 1


def test_batch_abort_skips_remaining_iterations(mock_optimizer_factory):
    """Quando _remaining_time <= 0, _run_single_iteration deve pular iterações restantes."""
    opt = mock_optimizer_factory()
    opt.config = replace(opt.config, max_iterations=10)
    opt._remaining_time = MagicMock(side_effect=[30.0, 30.0] + [0.0] * 8)
    opt._run_mcts_iteration = MagicMock(return_value=(False, 0.5))
    root = MCTSNode(instruction="root")

    zeros = errors = 0
    for i in range(opt.config.max_iterations):
        should_break, zeros, errors = opt._run_single_iteration(root, i, zeros, errors)
        if should_break:
            break

    # Parou na iteração de índice 2, e as duas primeiras rodaram
    assert i == 2
    assert should_break is True
    assert opt._run_mcts_iteration.call_count == 2
    opt._emitter.emit_log.assert_any_call('[Batch Abort] Deadline esgotado, pulando iterações 3-10')
