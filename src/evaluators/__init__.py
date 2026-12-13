"""Avaliadores: prova prática, checagem de regras e estimativa de valor."""

from src.evaluators.preservation import PreservationResult, check_preservation
from src.evaluators.semantic import get_embedder

__all__ = ["PreservationResult", "check_preservation", "get_embedder"]
