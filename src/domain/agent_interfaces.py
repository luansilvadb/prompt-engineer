from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class VereditoComparacao:
    """vencedora: "A", "B" ou "empate". falha: o que ainda falta na melhor das duas respostas."""

    vencedora: str
    motivo: str
    falha: str = ""


@dataclass(frozen=True)
class NovaVersao:
    instrucao: str
    critica: str


class IProvaPratica(Protocol):
    """Chamadas de LLM da prova prática; quem decide com elas é ``src.evaluators.practical_proof``."""

    def gerar_pedidos(self, skill: str, quantidade: int) -> list[str]: ...

    def executar(self, skill: str, pedido: str) -> str: ...

    def comparar(self, objetivo: str, pedido: str, resposta_a: str, resposta_b: str) -> VereditoComparacao: ...


class IEvolucao(Protocol):
    """Chamadas de LLM que atacam a skill e inventam a próxima versão; quem as encadeia é ``src.optimizer``."""

    def atacar(self, skill: str, falhas: str, o_que_melhorar: str, quantidade: int) -> list[str]: ...

    def inventar(
        self, skill: str, falhas: str, o_que_melhorar: str, ideias_testadas: str, quantidade: int
    ) -> list[str]: ...

    def aplicar(
        self, original: str, skill: str, ideia: str, o_que_melhorar: str, limite: int, recusa: str
    ) -> NovaVersao: ...
