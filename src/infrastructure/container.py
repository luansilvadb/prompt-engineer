"""Monta as dependências do programa a partir da configuração."""

import sys
import threading
from typing import Any

from src.domain.config import MCTSConfig, load_mcts_config
from src.experience_store import SqliteExperienceStore
from src.infrastructure.dspy_impl import DSPyEvolucao, DSPyProvaPratica, check_compiled_judge


class Container:
    def __init__(self) -> None:
        check_compiled_judge()
        self._config = load_mcts_config()
        self._agents = {"evolucao": DSPyEvolucao(), "prova_pratica": DSPyProvaPratica()}
        self._experience_store: SqliteExperienceStore | None = None

    def get_config(self) -> MCTSConfig:
        return self._config

    def get_experience_store(self) -> SqliteExperienceStore:
        if self._experience_store is None:
            self._experience_store = SqliteExperienceStore()
        return self._experience_store

    def optimizer_parts(self) -> dict[str, Any]:
        """As peças de um ``Optimizer``."""
        return {**self._agents, "config": self._config, "experience_store": self.get_experience_store()}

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
