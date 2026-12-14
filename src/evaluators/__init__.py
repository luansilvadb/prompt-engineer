"""Avaliadores: prova prática e checagem de regras."""

from src.evaluators.preservation import PreservationResult, check_preservation
from src.evaluators.semantic import get_embedder

__all__ = ["PreservationResult", "check_preservation", "get_embedder"]
