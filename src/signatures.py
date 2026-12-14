from dataclasses import dataclass


@dataclass
class Avaliacao:
    """Notas de 0 a 100 dadas pelo juiz; ``AvaliadorModoBSignature`` diz o que cada campo mede."""

    manteve_regras_criticas: bool
    nota_clareza: float
    nota_formatacao: float
    nota_robustez: float
    nota_densidade_informacional: float
    nota_acionabilidade: float
    nota_anti_fragilidade: float
    feedback_detalhado: str

    def __post_init__(self):
        for name, _ in SCORE_WEIGHTS:
            try:
                nota = float(getattr(self, name))
            except (ValueError, TypeError):
                raise ValueError("A nota deve ser um número numérico.")
            if nota < 0 or nota > 100:
                raise ValueError("A nota deve estar rigorosamente entre 0 e 100.")
            setattr(self, name, nota)


@dataclass
class AvaliacaoModoB(Avaliacao):
    defeitos_encontrados: list[str]


# Pesos das 6 dimensões, para todo o programa. Robustez, densidade e acionabilidade valem mais: são as que
# decidem se a skill funciona num agente real. Antes de mudar um peso por causa de erro no golden set,
# confira se os probes com maior desvio não estão mal calibrados; nesse caso, corrija o golden set.
SCORE_WEIGHTS: tuple = (
    ("nota_clareza", 1.0),
    ("nota_formatacao", 0.8),
    ("nota_robustez", 1.2),
    ("nota_densidade_informacional", 1.4),
    ("nota_acionabilidade", 1.4),
    ("nota_anti_fragilidade", 1.2),
)


def calcular_composite(notas) -> float:
    """Média ponderada, de 0 a 1, das 6 notas de qualquer objeto que tenha os atributos ``nota_*``."""
    weighted_sum = 0.0
    for name, weight in SCORE_WEIGHTS:
        weighted_sum += max(0.0, min(100.0, getattr(notas, name, 0.0))) / 100.0 * weight
    return weighted_sum / sum(weight for _, weight in SCORE_WEIGHTS)
