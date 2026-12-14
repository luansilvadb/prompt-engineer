"""Espera que o usuário pode interromper."""

import time
from collections.abc import Callable

STEP_S = 0.5  # o máximo que um cancelamento espera para ser visto


def pause(seconds: float, time_left: Callable[[float], float]) -> None:
    """Espera ``seconds``, ou só até ``time_left(teto)`` zerar: o tempo acabou ou o usuário cancelou."""
    while (step := min(STEP_S, seconds, time_left(seconds))) > 0:
        time.sleep(step)
        seconds -= step
