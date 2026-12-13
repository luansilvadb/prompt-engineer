import os
from dataclasses import dataclass, fields

from dotenv import load_dotenv

SELECTION_POLICIES = ("puct", "ucb1_tuned", "ucb1")


@dataclass(frozen=True)
class MCTSConfig:
    """Ajustes da busca. Cada campo lê a variável de ambiente ``MCTS_<NOME>`` (ver ``load_mcts_config``)."""

    gamma: float = 0.95
    c_param: float = 1.41
    progressive_alpha: float = 0.5
    progressive_c: float = 2.0
    value_threshold: float = 0.2
    max_iterations: int = 10
    bandit_c_param: float = 1.41
    bandit_temperature: float = 2.0
    bandit_temperature_decay: float = 0.95
    cognitivo_prior_count: int = 4
    cognitivo_prior_mean_delta: float = 0.05
    mcts_early_termination_threshold: float = 0.95
    rave_k: float = 10.0
    virtual_loss_weight: float = 1.0
    num_threads: int = 4
    root_median_samples: int = 1
    selection_policy: str = "puct"
    c_bias: float = 0.5
    max_depth: int = 20
    sufficiency_threshold: float = 0.95
    knowledge_bias_lambda: float = 0.3
    llm_timeout: int = 60
    composition_max_strategies: int = 3
    composition_probability: float = 0.3
    iteration_timeout_s: int = 300
    iteration_llm_call_limit: int = 50
    composite_timeout_s: int = 45
    min_time_for_gates_s: float = 10.0
    total_timeout_s: int = 600  # teto da otimização inteira

    def __post_init__(self) -> None:
        checks = (
            (
                self.selection_policy in SELECTION_POLICIES,
                f"selection_policy deve ser um de {SELECTION_POLICIES}, recebeu '{self.selection_policy}'",
            ),
            (0.0 < self.gamma <= 1.0, "gamma must be in (0.0, 1.0]"),
            (self.c_param > 0.0, "c_param must be positive"),
            (self.progressive_c > 0.0, "progressive_c must be positive"),
            (0.0 < self.progressive_alpha <= 1.0, "progressive_alpha must be in (0.0, 1.0]"),
            (0.0 <= self.value_threshold <= 1.0, "value_threshold must be in [0.0, 1.0]"),
            (self.max_iterations >= 1, "max_iterations must be at least 1"),
            (
                self.root_median_samples >= 1 and self.root_median_samples % 2 == 1,
                f"root_median_samples must be an odd integer >= 1, got {self.root_median_samples}",
            ),
            (self.max_depth >= 1, "max_depth must be at least 1"),
            (0.0 <= self.sufficiency_threshold <= 1.0, "sufficiency_threshold must be in [0.0, 1.0]"),
            (0.0 <= self.knowledge_bias_lambda <= 1.0, "knowledge_bias_lambda must be in [0.0, 1.0]"),
            (self.llm_timeout >= 1, "llm_timeout must be at least 1 second"),
            (self.composition_max_strategies >= 2, "composition_max_strategies must be at least 2"),
            (0.0 <= self.composition_probability <= 1.0, "composition_probability must be in [0.0, 1.0]"),
            (self.iteration_timeout_s >= 30, "iteration_timeout_s must be at least 30 seconds"),
            (self.iteration_llm_call_limit >= 10, "iteration_llm_call_limit must be at least 10"),
            (self.composite_timeout_s >= 20, "composite_timeout_s must be at least 20 seconds"),
            (
                1.0 <= self.min_time_for_gates_s <= 60.0,
                f"min_time_for_gates_s must be in [1.0, 60.0], got {self.min_time_for_gates_s}",
            ),
            (self.total_timeout_s >= 120, "total_timeout_s must be at least 120 seconds"),
        )
        for valid, problem in checks:
            if not valid:
                raise ValueError(problem)


def load_mcts_config() -> MCTSConfig:
    load_dotenv()
    values = {}
    for field in fields(MCTSConfig):
        raw = os.environ.get(f"MCTS_{field.name.removeprefix('mcts_').upper()}")
        if raw is not None:
            values[field.name] = field.type(raw)
    return MCTSConfig(**values)
