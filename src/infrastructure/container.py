"""Monta as dependências do programa a partir da configuração."""

import sys
import threading
from typing import Any

from src.domain.config import MCTSConfig, load_mcts_config
from src.experience_store_sqlite import SqliteExperienceStore, create_experience_store
from src.infrastructure.dspy_impl import (
    DSPyAvaliadorModoB,
    DSPyMutadorCognitivoAgent,
    DSPyProvaPratica,
    DSPySelfReflectiveAgent,
    DSPyStrategyDiscoverer,
    load_avaliador,
)
from src.mutation_strategies.bandit import MutationBandit
from src.mutation_strategies.registry import StrategyRegistry


class Container:
    def __init__(self) -> None:
        load_avaliador()
        self._config = load_mcts_config()
        self._avaliador_modo_b = DSPyAvaliadorModoB()
        self._agents = {
            "strategy_discoverer": DSPyStrategyDiscoverer(),
            "agent": DSPySelfReflectiveAgent(),
            "agent_cognitivo": DSPyMutadorCognitivoAgent(),
            "prova_pratica": DSPyProvaPratica(),
        }
        self._experience_store: SqliteExperienceStore | None = None

    def get_config(self) -> MCTSConfig:
        return self._config

    def get_avaliador_modo_b(self) -> DSPyAvaliadorModoB:
        return self._avaliador_modo_b

    def get_experience_store(self) -> SqliteExperienceStore:
        if self._experience_store is None:
            self._experience_store = create_experience_store()
        return self._experience_store

    def optimizer_parts(self) -> dict[str, Any]:
        """As peças de um ``Optimizer``. O bandit e o catálogo de estratégias são novos a cada job."""
        config = self._config
        return {
            **self._agents,
            "config": config,
            "experience_store": self.get_experience_store(),
            "bandit": MutationBandit(
                c_param=config.bandit_c_param,
                temperature=config.bandit_temperature,
                temperature_decay=config.bandit_temperature_decay,
            ),
            "strategy_registry": StrategyRegistry(),
        }

    def health_check(self) -> tuple[bool, str | None]:
        """Testa o modelo de similaridade e o banco de experiências. Devolve (ok, erro)."""
        try:
            from src.evaluators.semantic import get_embedder

            get_embedder()
        except Exception as e:
            return False, f"SentenceTransformer falhou ao carregar: {e}"
        try:
            self.get_experience_store().save()
        except Exception as e:
            return False, f"Experience Store falhou: {e}"
        return True, None


_container_instance: Container | None = None
_container_lock = threading.Lock()


def get_container() -> Container:
    """O container do processo. O primeiro acesso o cria e testa as dependências."""
    global _container_instance
    with _container_lock:
        if _container_instance is None:
            _container_instance = Container()
            ok, err = _container_instance.health_check()
            if ok:
                print("[Container] Health check OK — todas as dependências validadas.")
            else:
                print(f"[Container] Health check FAILED: {err}", file=sys.stderr)
        return _container_instance


def reset_container() -> None:
    """Esquece o container do processo (uso em testes)."""
    global _container_instance
    with _container_lock:
        _container_instance = None
