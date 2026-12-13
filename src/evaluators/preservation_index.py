"""Índice da candidata por conceito: diz em quais unidades cada palavra da original aparece.

Sem ele a checagem de preservação compararia cada palavra da original com cada palavra da
candidata, regra por regra, e o custo cresceria com o quadrado do número de regras.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence

import numpy as np

from src.evaluators import preservation_lexicon as lex

# Maior trecho comparado com uma regra, em unidades: a reescrita pode dividir uma regra em várias.
WINDOW = 3


class ConceptIndex:
    """Vetores com uma posição por unidade; ``coverage`` soma os pesos das palavras encontradas."""

    def __init__(self, units: Sequence[Iterable[str]], weights: Mapping[str, float] | None = None):
        self.size = len(units)
        self.weights = weights or {}
        self._units_with: dict[str, list[int]] = defaultdict(list)
        for position, words in enumerate(units):
            for word in words:
                self._units_with[word].append(position)
        self._similar: dict[str, set[str]] = defaultdict(set)
        for word in self._units_with:
            for key in lex.concept_keys(word):
                self._similar[key].add(word)
        self._hits: dict[str, np.ndarray] = {}

    def hits(self, word: str) -> np.ndarray:
        """Verdadeiro nas unidades que dizem ``word``, um sinônimo ou a mesma família."""
        if word not in self._hits:
            found = np.zeros(self.size, dtype=bool)
            for other in {w for key in lex.concept_keys(word) for w in self._similar.get(key, ())}:
                if lex.same_concept(word, other):
                    found[self._units_with[other]] = True
            self._hits[word] = found
        return self._hits[word]

    def has(self, word: str) -> bool:
        return bool(self.hits(word).any())

    def count(self, words: Iterable[str]) -> np.ndarray:
        """Quantas das palavras cada unidade tem."""
        return sum((self.hits(w).astype(int) for w in words), np.zeros(self.size, dtype=int))

    def coverage(self, words: Sequence[str], size: int = 1, where: np.ndarray | bool = True) -> np.ndarray:
        """Cobertura (0-1) das palavras em cada trecho de ``size`` unidades, contando só as unidades em ``where``."""
        weights = [self.weights.get(w, 1.0) for w in words]
        hits = (weight * spread(self.hits(w) & where, size) for w, weight in zip(words, weights, strict=True))
        return sum(hits, np.zeros(self.size)) / sum(weights)


def spread(mask: np.ndarray, size: int) -> np.ndarray:
    """Verdadeiro na posição i se alguma das unidades i..i+size-1 está marcada."""
    result = mask.copy()
    for step in range(1, size):
        result[:-step or None] |= mask[step:]
    return result


def best(scores: np.ndarray) -> float:
    return float(scores.max()) if scores.size else 0.0
