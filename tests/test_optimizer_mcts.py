from unittest.mock import MagicMock

from src.domain.mcts import MCTSNode


def test_optimizer_mcts_iteration_cancelled(mock_optimizer_factory):
    opt = mock_optimizer_factory(skill_original="skill")
    opt._emitter.is_cancelled = MagicMock(return_value=True)

    assert opt._run_mcts_iteration(MCTSNode("skill")) == (True, 0.0)


def test_optimizer_mcts_iteration_happy_path(mock_optimizer_factory, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    opt = mock_optimizer_factory(skill_original="skill")
    root = MCTSNode(instruction="skill")
    child = MCTSNode(instruction="child", parent=root)
    child.gate_ab_score = 2 / 3
    opt._expand_node = MagicMock(return_value=child)

    should_break, reward = opt._run_mcts_iteration(root)

    assert should_break is False
    assert reward == child.raw_reward == 2 / 3
    assert child.feedback == opt._proof.judge("child").note
    assert child.visits == root.visits == 1


def test_optimizer_mcts_iteration_max_children(mock_optimizer_factory):
    """Nó sem vaga para mais um filho: a iteração passa sem chamar o modelo."""
    opt = mock_optimizer_factory(skill_original="skill")
    root = MCTSNode(instruction="skill")
    root.children.append(MCTSNode(instruction="child", parent=root))
    root.max_children_allowed = MagicMock(return_value=1)
    opt.selection = MagicMock(return_value=root)
    opt._expand_node = MagicMock()

    assert opt._run_mcts_iteration(root) == (False, 0.0)
    opt._expand_node.assert_not_called()
