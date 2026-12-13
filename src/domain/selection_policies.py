"""Políticas de seleção: qual filho a busca visita a seguir."""

import math
from typing import Protocol

from src.domain.config import MCTSConfig
from src.domain.mcts import MCTSNode


class ISelectionPolicy(Protocol):
    def select(
        self, node: MCTSNode, config: MCTSConfig, bandit_stats: dict[str, float] | None = None
    ) -> MCTSNode | None: ...


def _with_prior(q: float, child: MCTSNode, config: MCTSConfig) -> float:
    """Knowledge bias: mistura a estimativa inicial do filho à média observada."""
    weight = config.knowledge_bias_lambda
    return weight * child.prior + (1 - weight) * q


def _with_rave(q: float, child: MCTSNode, parent_visits: int, config: MCTSConfig, strategy_means: dict) -> float:
    """RAVE: mistura a média da estratégia do filho, com peso menor quanto mais visitado é o pai."""
    if child.mutation_strategy not in strategy_means:
        return q
    beta = math.sqrt(config.rave_k / (3 * parent_visits + config.rave_k))
    return (1 - beta) * q + beta * strategy_means[child.mutation_strategy]


class _Policy:
    def select(
        self, node: MCTSNode, config: MCTSConfig, bandit_stats: dict[str, float] | None = None
    ) -> MCTSNode | None:
        parent_visits = max(1, node.visits)
        return max(
            node.children,
            key=lambda child: self._value(child, parent_visits, config, bandit_stats or {}),
            default=None,
        )

    def _value(self, child: MCTSNode, parent_visits: int, config: MCTSConfig, strategy_means: dict) -> float:
        raise NotImplementedError


class PUCTPolicy(_Policy):
    """PUCT (AlphaZero) com RAVE e progressive bias (Chaslot et al.)."""

    def _value(self, child: MCTSNode, parent_visits: int, config: MCTSConfig, strategy_means: dict) -> float:
        with child.lock:
            visits = child.visits + child.virtual_losses
            q = (child.q_value - child.virtual_losses * config.virtual_loss_weight) / max(1, visits)
        q = _with_rave(_with_prior(q, child, config), child, parent_visits, config, strategy_means)
        exploration = config.c_param * child.prior * math.sqrt(parent_visits) / (1 + visits)
        return q + exploration + config.c_bias * child.prior / (1 + visits)


class UCB1Policy(_Policy):
    def _value(self, child: MCTSNode, parent_visits: int, config: MCTSConfig, strategy_means: dict) -> float:
        if child.visits == 0:
            return math.inf
        q = _with_prior(child.q_value / child.visits, child, config)
        return q + config.c_param * math.sqrt(math.log(parent_visits) / child.visits)


class UCB1TunedPolicy(_Policy):
    """UCB1-Tuned (Auer et al., 2002): explora mais os filhos de recompensa instável. Com RAVE."""

    def _value(self, child: MCTSNode, parent_visits: int, config: MCTSConfig, strategy_means: dict) -> float:
        with child.lock:
            visits = child.visits + child.virtual_losses
            if visits == 0:
                return math.inf
            q = (child.q_value - child.virtual_losses * config.virtual_loss_weight) / visits
            spread = child.variance() + math.sqrt(2.0 * math.log(parent_visits) / visits)
        q = _with_prior(_with_rave(q, child, parent_visits, config, strategy_means), child, config)
        return q + config.c_param * math.sqrt(math.log(parent_visits) / visits * min(0.25, spread))


def create_selection_policy(config: MCTSConfig) -> ISelectionPolicy:
    policies = {"puct": PUCTPolicy, "ucb1_tuned": UCB1TunedPolicy, "ucb1": UCB1Policy}
    return policies[config.selection_policy]()
