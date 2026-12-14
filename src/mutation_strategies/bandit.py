"""Escolha da estratégia de mutação: UCB1 com sorteio de Boltzmann.

Cada estratégia é um braço. A pontuação UCB1 soma o ganho médio do braço com um bônus por ter sido pouco
usado; o sorteio de Boltzmann dá mais chance às maiores. A temperatura começa alta (sorteio quase igual
entre todos) e cai a cada escolha, até ficar sempre com o melhor. O braço `__DISCOVER__` pede uma
estratégia nova.
"""

from __future__ import annotations

import logging
import math
import random
import statistics
import threading
from collections import Counter
from dataclasses import dataclass

from src.mutation_strategies.registry import DISCOVER, StrategyRegistry, registry

_MIN_TEMPERATURE = 0.001  # abaixo disto, fica direto com o melhor
_EXPENSIVE = 1.5  # custo por aprovação, em medianas, a partir do qual a estratégia perde pontos

logger = logging.getLogger("mcts.bandit")


@dataclass
class BanditStats:
    strategy_key: str
    count: int
    mean_delta: float
    total_llm_calls: int = 0
    successful_expansions: int = 0


class MutationBandit:
    def __init__(
        self,
        c_param: float = 1.41,
        temperature: float = 2.0,
        temperature_decay: float = 0.95,
        composition_probability: float = 0.3,
        composition_max_strategies: int = 3,
    ) -> None:
        self.c_param = c_param
        self.temperature = temperature
        self.temperature_decay = temperature_decay
        self.composition_probability = composition_probability
        self.composition_max_strategies = composition_max_strategies
        self._counts: dict[str, int] = {}
        self._rewards: dict[str, float] = {}
        self._total_llm_calls: Counter[str] = Counter()
        self._successful_expansions: Counter[str] = Counter()
        self._known_strategies: list[str] = []  # as da primeira rodada, em que cada uma sai uma vez
        self._round_robin_index = 0
        self._lock = threading.Lock()
        for key in (DISCOVER, *registry.get_all_keys()):
            self._ensure_key(key)

    def _ensure_key(self, strategy: str) -> None:
        self._counts.setdefault(strategy, 0)
        self._rewards.setdefault(strategy, 0.0)

    # ── O que se sabe de cada estratégia ──

    def load_priors(self, strategy_stats: dict[str, dict[str, float]]) -> None:
        """Começa com o que o histórico diz: metade das vezes usadas, no máximo 10, com o ganho médio delas."""
        with self._lock:
            for strategy, stats in strategy_stats.items():
                self._ensure_key(strategy)
                mean_delta = stats["mean_delta"]
                if mean_delta < 0:
                    logger.warning(
                        f"Estratégia {strategy} tem desempenho histórico negativo "
                        f"(mean_delta={mean_delta:.3f}), virtual_count reduzido para 1."
                    )
                    virtual_count = 1
                else:
                    virtual_count = max(1, min(int(stats["count"] * 0.5), 10))
                self._counts[strategy] += virtual_count
                self._rewards[strategy] += mean_delta * virtual_count

    def update(self, strategy: str, reward: float) -> None:
        with self._lock:
            self._ensure_key(strategy)
            self._counts[strategy] += 1
            self._rewards[strategy] += reward

    def record_cost(self, strategy_key: str, llm_calls: int, success: bool) -> None:
        with self._lock:
            self._ensure_key(strategy_key)
            self._total_llm_calls[strategy_key] += llm_calls
            self._successful_expansions[strategy_key] += success

    def get_stats(self) -> dict[str, BanditStats]:
        with self._lock:
            return {
                key: BanditStats(
                    strategy_key=key,
                    count=count,
                    mean_delta=self._rewards[key] / max(1, count),
                    total_llm_calls=self._total_llm_calls[key],
                    successful_expansions=self._successful_expansions[key],
                )
                for key, count in self._counts.items()
            }

    # ── Escolha ──

    def select(self) -> str | list[str]:
        """A próxima estratégia, ou uma lista delas para combinar."""
        with self._lock:
            for key in registry.get_all_keys():
                self._ensure_key(key)
            chosen = self._next_in_first_round() or self._draw()
            self._cool_down()
            return chosen

    def force_composition(self, n: int) -> list[str]:
        """Combina n estratégias distintas, ou devolve uma só se não há duas para combinar."""
        with self._lock:
            composable = self._composable()
            size = min(n, len(composable))
            if size < 2:
                return composable[:1] or ["mutador_cognitivo"]
            chosen = self._compose(composable, size)
            self._cool_down()
            return chosen

    def _next_in_first_round(self) -> str | None:
        if not self._known_strategies:
            self._known_strategies = sorted(key for key in self._counts if key != DISCOVER)
        if self._round_robin_index >= len(self._known_strategies):
            return None
        self._round_robin_index += 1
        return self._known_strategies[self._round_robin_index - 1]

    def _draw(self) -> str | list[str]:
        composable = self._composable()
        if self.composition_probability > 0 and random.random() < self.composition_probability and len(composable) >= 2:
            return self._compose(composable, random.randint(2, min(self.composition_max_strategies, len(composable))))
        return self._pick_untried() or self._sample(list(self._counts), 1)[0]

    def _composable(self) -> list[str]:
        return [key for key in self._counts if key != DISCOVER and not key.startswith("composite:")]

    def _compose(self, composable: list[str], size: int) -> list[str]:
        has_data = any(self._counts.values())
        chosen = self._sample(composable, size) if has_data else random.sample(composable, size)
        self._ensure_key(StrategyRegistry.get_composite_key(chosen))
        return chosen

    def _pick_untried(self) -> str | None:
        untried = [key for key, count in self._counts.items() if count == 0]
        return random.choice(untried) if untried else None

    def _sample(self, strategies: list[str], size: int) -> list[str]:
        """Sorteia até `size` estratégias distintas, cada uma com a chance dada pela pontuação dela."""
        total_pulls = sum(self._counts.values())
        remaining = self._boltzmann_probs({key: self._ucb_score(key, total_pulls) for key in strategies})
        chosen: list[str] = []
        while remaining and len(chosen) < size:
            index = 0  # sem sorteio possível, fica a mais provável
            total = sum(prob for _, prob in remaining)
            if not total <= 0.0:
                target = random.random()
                cumulative = 0.0
                for i, (_, prob) in enumerate(remaining):
                    cumulative += prob / total
                    if target <= cumulative:
                        index = i
                        break
            chosen.append(remaining.pop(index)[0])
        return chosen

    def _ucb_score(self, strategy: str, total_pulls: int) -> float:
        """Ganho médio mais o bônus de pouco uso, menos a penalidade de custo. Infinito para quem nunca foi usada."""
        count = self._counts[strategy]
        if count == 0:
            return float("inf")
        bonus = self.c_param * math.sqrt(math.log(total_pulls) / count)
        return self._rewards[strategy] / count + bonus - self._cost_penalty(strategy)

    def _cost_penalty(self, strategy: str) -> float:
        """Até 0.30 para quem gasta muito mais chamadas por versão aprovada do que a mediana das estratégias."""
        costs = {
            key: self._total_llm_calls[key] / approved for key, approved in self._successful_expansions.items() if approved
        }
        if strategy not in costs:
            return 0.0
        median = statistics.median(costs.values())
        if not 0 < median * _EXPENSIVE < costs[strategy]:
            return 0.0
        return min(0.30, (costs[strategy] / max(1, median) - 1.0) * 0.15)

    def _boltzmann_probs(self, scores: dict[str, float]) -> list[tuple[str, float]]:
        """A chance de cada estratégia, da maior para a menor: exp(pontuação / temperatura), normalizado."""
        if self.temperature <= _MIN_TEMPERATURE:
            return [(max(scores, key=scores.get), 1.0)]
        weights = {key: math.exp(score / self.temperature) for key, score in scores.items()}
        total = sum(weights.values())
        if total == 0.0:
            return [(key, 1.0 / len(scores)) for key in scores]
        return sorted(((key, weight / total) for key, weight in weights.items()), key=lambda item: item[1], reverse=True)

    def _cool_down(self) -> None:
        self.temperature *= self.temperature_decay
