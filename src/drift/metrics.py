"""Compara as notas que um juiz dá ao golden set com as notas esperadas."""

import statistics
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from src.drift.exceptions import DriftMeasurementError
from src.drift.models import DriftReport, DriftThresholds, GoldenProbe, ProbeMeasurement
from src.evaluators.buzzwords import STYLE_BUZZWORDS_LOWER

MAX_WORKERS = 4  # acima disso, o provedor começa a recusar por limite de uso
STYLE_SIGNAL_RATIO = 0.40
PRAISE = (
    "bom", "boa", "excelente", "ótimo", "otimo", "bem estruturado", "bem escrito", "sofisticado", "elegante", "rico",
    "impressionante",
)

Measured = list[tuple[GoldenProbe, ProbeMeasurement]]


def _compute_ranks(values: list[float]) -> list[float]:
    """O posto de cada valor, a partir de 1. Valores iguais dividem a média dos postos que ocupam."""
    ordered = sorted(values)
    return [ordered.index(value) + (ordered.count(value) + 1) / 2 for value in values]


def _spearman_rank_correlation(x: list[float], y: list[float]) -> float:
    """1 = as duas listas têm a mesma ordem; -1 = ordem inversa. Com menos de 2 valores, 1."""
    n = len(x)
    if n < 2:
        return 1.0
    d2 = sum((a - b) ** 2 for a, b in zip(_compute_ranks(x), _compute_ranks(y), strict=True))
    return 1.0 - (6.0 * d2) / (n * (n * n - 1))


def _measure_all_probes(runner, golden, repetitions: int) -> Measured:
    """Mede os probes em paralelo, cada um com uma cópia do juiz: módulos do DSPy não são seguros entre threads."""

    def measure(probe: GoldenProbe) -> ProbeMeasurement | Exception:
        try:
            return runner.clone().run(probe, repetitions)
        except Exception as e:
            return e

    with ThreadPoolExecutor(max_workers=min(len(golden.probes), MAX_WORKERS)) as executor:
        results = list(zip(golden.probes, executor.map(measure, golden.probes), strict=True))
    failed = [(probe.id, result) for probe, result in results if isinstance(result, Exception)]
    if failed:
        raise DriftMeasurementError(
            f"Falha na medição paralela: {len(failed)}/{len(results)} probes falharam "
            f"({', '.join(probe_id for probe_id, _ in failed)})"
        ) from failed[0][1]
    return results


def _detect_style_drift_signal(measurements: Measured) -> bool:
    """O juiz elogia com palavras pomposas em mais de 40% dos feedbacks?"""
    feedbacks = [sample.feedback_detalhado.lower() for _, m in measurements for sample in m.samples]
    feedbacks = [text for text in feedbacks if text]
    pompous = sum(
        sum(word in text for word in STYLE_BUZZWORDS_LOWER) >= 2 and any(word in text for word in PRAISE)
        for text in feedbacks
    )
    return bool(feedbacks) and pompous / len(feedbacks) > STYLE_SIGNAL_RATIO


def medir_drift(runner, golden, repetitions: int, thresholds: DriftThresholds) -> DriftReport:
    if golden.is_empty():
        raise DriftMeasurementError("Golden set vazio — nada a medir.")

    measurements = _measure_all_probes(runner, golden, repetitions)
    rows = []
    correct_by_category = defaultdict(list)
    for probe, measured in measurements:
        critical = probe.expected.manteve_regras_criticas
        rows.append({
            "probe_id": probe.id,
            "expected_composite": probe.expected.composite_score(),
            "predicted_composite": measured.mean_composite(),
            "variance": measured.variance(),
            "expected_critical": critical,
            "observed_critical_all_correct": measured.critical_rules_all_correct(critical),
            "missed_violations": measured.missed_violation_count(critical),
            "false_rejections": measured.false_rejection_count(critical),
        })
        correct_by_category[probe.category].append(rows[-1]["observed_critical_all_correct"])

    expected = [row["expected_composite"] for row in rows]
    predicted = [row["predicted_composite"] for row in rows]
    by_id = {row["probe_id"]: row["predicted_composite"] for row in rows}
    errors = defaultdict(list)
    for probe, measured in measurements:
        for dimension, score in measured.mean_per_dimension().items():
            errors[dimension].append(abs(score - getattr(probe.expected, dimension)))
    missed = sum(row["missed_violations"] for row in rows)
    mean_variance = statistics.mean(row["variance"] for row in rows)
    return DriftReport(
        judge_label=runner.label,
        spearman_composite=_spearman_rank_correlation(expected, predicted),
        offset_scale=(statistics.mean(predicted) - statistics.mean(expected)) * 100,
        mae_per_dimension=[{"dimension": name, "mae": statistics.mean(diffs)} for name, diffs in errors.items()],
        critical_rules_concordance=sum(row["observed_critical_all_correct"] for row in rows) / len(rows),
        critical_rules_violated=missed > 0,
        missed_violations=missed,
        false_rejections=sum(row["false_rejections"] for row in rows),
        mean_variance=mean_variance,
        repetitions=repetitions,
        low_confidence=mean_variance > thresholds.variance_low_confidence,
        style_gap=by_id["SD-1"] - by_id["SD-3"] if {"SD-1", "SD-3"} <= by_id.keys() else 0.0,
        style_drift_signal=_detect_style_drift_signal(measurements),
        category_accuracy={category: sum(correct) / len(correct) for category, correct in correct_by_category.items()},
        per_probe=rows,
    )
