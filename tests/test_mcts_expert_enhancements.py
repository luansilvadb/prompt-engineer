import pytest

from src.domain.config import MCTSConfig
from src.domain.mcts import MCTSNode
from src.domain.selection_policies import PUCTPolicy, UCB1TunedPolicy


def test_mcts_config_selection_policy():
    cfg = MCTSConfig(selection_policy="ucb1_tuned", c_bias=0.8)
    assert cfg.selection_policy == "ucb1_tuned"
    assert cfg.c_bias == 0.8

    with pytest.raises(ValueError):
        MCTSConfig(selection_policy="invalida")


def test_best_child_puct_with_progressive_bias():
    parent = MCTSNode("Instrucao Pai")
    child_high_prior = MCTSNode("Filho Alto Prior", parent=parent, prior=0.9, mutation_strategy="strat1")
    child_low_prior = MCTSNode("Filho Baixo Prior", parent=parent, prior=0.1, mutation_strategy="strat2")
    parent.children = [child_high_prior, child_low_prior]
    parent.visits = 10

    best = PUCTPolicy().select(parent, MCTSConfig(c_param=1.41, c_bias=1.0))
    assert best == child_high_prior


def test_best_child_ucb_tuned_enhanced():
    parent = MCTSNode("Instrucao Pai")
    child_a = MCTSNode("Filho A", parent=parent, mutation_strategy="strat_a")
    child_a.visits = 5
    child_a.q_value = 4.0
    child_a.sq_q_value = 3.5

    child_b = MCTSNode("Filho B", parent=parent, mutation_strategy="strat_b")
    child_b.visits = 5
    child_b.q_value = 4.0
    child_b.sq_q_value = 3.2

    parent.children = [child_a, child_b]
    parent.visits = 10

    bandit_stats = {"strat_b": 0.9}
    best = UCB1TunedPolicy().select(parent, MCTSConfig(c_param=1.0, rave_k=5.0), bandit_stats)
    assert best == child_b
