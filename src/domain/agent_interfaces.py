from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class SelfReflectiveOutput:
    critica: str
    nova_instrucao: str


@dataclass(frozen=True)
class MutadorCognitivoAgentOutput:
    critica: str
    raciocinio_estruturado: str
    nova_instrucao: str


@dataclass
class DiscoveredStrategy:
    nome_estrategia: str
    prompt_estrategia: str

    def __post_init__(self):
        if self.nome_estrategia is None:
            object.__setattr__(self, 'nome_estrategia', '')


class IStrategyDiscoverer(Protocol):
    def __call__(
        self,
        skill_atual: str,
        feedbacks_recentes: str,
        estrategias_conhecidas: str,
    ) -> DiscoveredStrategy:
        ...


class ISelfReflectiveAgent(Protocol):
    def __call__(
        self,
        instrucao_anterior: str,
        nota_anterior: str,
        feedback_juiz: str,
        estrategia_mutacao: str,
    ) -> SelfReflectiveOutput:
        ...


class IMutadorCognitivoAgent(Protocol):
    def __call__(
        self,
        instrucao_anterior: str,
        nota_anterior: str,
        feedback_juiz: str,
        estrategia_mutacao: str,
    ) -> MutadorCognitivoAgentOutput:
        ...


@dataclass(frozen=True)
class VereditoComparacao:
    """vencedora: "A", "B" ou "empate"."""

    vencedora: str
    motivo: str


class IProvaPratica(Protocol):
    """Chamadas de LLM da prova prática; quem decide com elas é ``src.evaluators.practical_proof``."""

    def gerar_pedidos(self, skill: str, quantidade: int) -> list[str]:
        ...

    def executar(self, skill: str, pedido: str) -> str:
        ...

    def comparar(self, objetivo: str, pedido: str, resposta_a: str, resposta_b: str) -> VereditoComparacao:
        ...
