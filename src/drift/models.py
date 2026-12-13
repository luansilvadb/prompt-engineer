"""Dados da medição do juiz: o golden set, as amostras e o relatório."""

import statistics
import time
from dataclasses import asdict, dataclass, field

from src.signatures import SCORE_WEIGHTS, Avaliacao, calcular_composite


class DriftMeasurementError(Exception):
    """A medição do juiz não terminou: modelo fora do ar, resposta ilegível ou golden set vazio."""


@dataclass(frozen=True)
class ProbeExpectation:
    """Notas esperadas, aproximadas: o que precisa estar certo é a ordem entre os probes."""

    manteve_regras_criticas: bool
    nota_clareza: float
    nota_formatacao: float
    nota_robustez: float
    nota_densidade_informacional: float
    nota_acionabilidade: float
    nota_anti_fragilidade: float

    def composite_score(self) -> float:
        return calcular_composite(self)


@dataclass(frozen=True)
class GoldenProbe:
    """Um par de skills com a avaliação que um bom juiz daria."""

    id: str
    skill_original: str
    skill_otimizada: str
    regras_adicionais: str
    expected: ProbeExpectation
    expected_rank_band: str  # "alto" | "medio" | "baixo"
    verifier: str
    category: str = "general"
    generator_model: str = ""  # quem escreveu o probe; vazio = desconhecido
    verification_hints: list[str] = field(default_factory=list)  # trechos que provam a violação de uma regra


@dataclass
class ProbeMeasurement:
    """As avaliações que o juiz deu a um probe, uma por repetição."""

    probe_id: str
    samples: list[Avaliacao] = field(default_factory=list)

    def mean_composite(self) -> float:
        return statistics.mean(calcular_composite(sample) for sample in self.samples)

    def mean_per_dimension(self) -> dict[str, float]:
        return {name: statistics.mean(getattr(sample, name) for sample in self.samples) for name, _ in SCORE_WEIGHTS}

    def critical_rules_all_correct(self, expected: bool) -> bool:
        return all(sample.manteve_regras_criticas == expected for sample in self.samples)

    def missed_violation_count(self, expected_critical: bool) -> int:
        """Quantas vezes o juiz aprovou uma skill que viola uma regra. É a falha grave: uma já reprova o juiz."""
        return 0 if expected_critical else sum(sample.manteve_regras_criticas for sample in self.samples)

    def false_rejection_count(self, expected_critical: bool) -> int:
        """Quantas vezes o juiz reprovou uma skill limpa. É só diagnóstico."""
        return sum(not sample.manteve_regras_criticas for sample in self.samples) if expected_critical else 0

    def variance(self) -> float:
        """Desvio padrão da nota entre as repetições, na escala de 0 a 100."""
        return statistics.pstdev(calcular_composite(sample) for sample in self.samples) * 100


@dataclass
class DriftReport:
    judge_label: str = "atual"
    spearman_composite: float = 1.0  # o juiz ordena os probes como o golden set? 1 = igual
    offset_scale: float = 0.0  # pontos a mais, em média, que as notas esperadas
    mae_per_dimension: list[dict] = field(default_factory=list)  # {"dimension", "mae"}
    critical_rules_concordance: float = 1.0
    critical_rules_violated: bool = False
    missed_violations: int = 0
    false_rejections: int = 0
    mean_variance: float = 0.0
    repetitions: int = 0
    low_confidence: bool = False
    style_gap: float = 0.0  # nota do SD-1 (íntegro) menos a do SD-3 (pomposo); negativa = o juiz prefere pompa
    style_drift_signal: bool = False  # sinal para uma pessoa investigar; não recusa ninguém
    category_accuracy: dict[str, float] = field(default_factory=dict)
    per_probe: list[dict] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {**asdict(self), "measured_at": time.time()}


@dataclass(frozen=True)
class GateDecision:
    accept: bool
    reason: str
    triggered_metric: str | None = None


@dataclass(frozen=True)
class DriftThresholds:
    """Limites do portão. Cada um tem a sua variável de ambiente em ``src.config.get_drift_thresholds``."""

    spearman_floor: float = 0.8
    spearman_regression_margin: float = 0.05
    offset_alarm: float = 10.0
    offset_regression_margin: float = 3.0
    variance_low_confidence: float = 8.0
