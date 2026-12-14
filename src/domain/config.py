import os
from dataclasses import dataclass, fields

from dotenv import load_dotenv


@dataclass(frozen=True)
class MCTSConfig:
    """Ajustes da evolução. Cada campo lê a variável de ambiente ``MCTS_<NOME>`` (ver ``load_mcts_config``)."""

    max_iterations: int = 30  # rodadas; quem costuma encerrar a busca é o tempo
    num_threads: int = 4  # ideias por rodada, testadas ao mesmo tempo
    llm_timeout: int = 120
    total_timeout_s: int = 1800  # teto da otimização inteira

    def __post_init__(self) -> None:
        checks = (
            (self.max_iterations >= 1, "max_iterations must be at least 1"),
            (self.num_threads >= 1, "num_threads must be at least 1"),
            (self.llm_timeout >= 1, "llm_timeout must be at least 1 second"),
            (self.total_timeout_s >= 120, "total_timeout_s must be at least 120 seconds"),
        )
        for valid, problem in checks:
            if not valid:
                raise ValueError(problem)


def load_mcts_config() -> MCTSConfig:
    load_dotenv()
    values = {}
    for field in fields(MCTSConfig):
        raw = os.environ.get(f"MCTS_{field.name.upper()}")
        if raw is not None:
            values[field.name] = field.type(raw)
    return MCTSConfig(**values)
