from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class VereditoComparacao:
    """vencedora: "A", "B" ou "empate"."""

    vencedora: str
    motivo: str


class IProvaPratica(Protocol):
    """Chamadas de LLM da prova prática; quem decide com elas é ``src.evaluators.practical_proof``."""

    def gerar_pedidos(self, skill: str, quantidade: int) -> list[str]: ...

    def executar(self, skill: str, pedido: str) -> str: ...

    def comparar(self, objetivo: str, pedido: str, resposta_a: str, resposta_b: str) -> VereditoComparacao: ...
