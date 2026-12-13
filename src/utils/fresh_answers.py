"""Contexto em que a LLM tem de responder de novo, sem devolver resposta em cache.

Reavaliar a mesma instrução gera um prompt idêntico, e o cache do DSPy responderia sempre a
mesma coisa. O otimizador abre o contexto; o wrapper de LM o consulta.
"""

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_fresh: ContextVar[bool] = ContextVar("fresh_answers", default=False)


@contextmanager
def fresh_answers() -> Iterator[None]:
    token = _fresh.set(True)
    try:
        yield
    finally:
        _fresh.reset(token)


def wants_fresh_answer() -> bool:
    return _fresh.get()
