"""Por onde a otimização fala com quem a iniciou: a tela, pela fila do job, ou o terminal."""

from collections.abc import Callable
from dataclasses import dataclass


def _ignore(_event: dict) -> None:
    pass


@dataclass(frozen=True)
class JobEventEmitter:
    emit_log: Callable[[str], None]
    emit_error: Callable[[str], None]
    emit_node: Callable[[dict], None] = _ignore
    emit_cost: Callable[[dict], None] = _ignore
    is_cancelled: Callable[[], bool] = lambda: False
