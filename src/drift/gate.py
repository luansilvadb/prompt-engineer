from src.drift.models import DriftReport, DriftThresholds, GateDecision


def avaliar_candidato(
    cand: DriftReport, atual: DriftReport | None, thresholds: DriftThresholds
) -> GateDecision:
    """Recusa o juiz novo que piorou: deixou passar uma violação, ordena pior os probes ou dá notas mais altas.

    Sem a medição do juiz atual, valem os limites absolutos."""
    if cand.critical_rules_violated:
        return GateDecision(
            False,
            f"juiz aprovou {cand.missed_violations} violacao(oes) de regras criticas (missed_violations > 0)",
            "critical_rules",
        )

    spearman, offset = cand.spearman_composite, cand.offset_scale
    if atual:
        if spearman < atual.spearman_composite - thresholds.spearman_regression_margin:
            reason = f"regressao de ranking (spearman {spearman:.3f} vs atual {atual.spearman_composite:.3f})"
            return GateDecision(False, reason, "spearman")
        if offset > atual.offset_scale + thresholds.offset_regression_margin:
            reason = f"inflacao de nota (offset {offset:.2f} vs atual {atual.offset_scale:.2f})"
            return GateDecision(False, reason, "offset")
    else:
        if spearman < thresholds.spearman_floor:
            reason = f"spearman abaixo do floor ({spearman:.3f} < {thresholds.spearman_floor})"
            return GateDecision(False, reason, "spearman")
        if offset > thresholds.offset_alarm:
            reason = f"inflacao de nota acima do alarme (offset {offset:.2f} > {thresholds.offset_alarm})"
            return GateDecision(False, reason, "offset")

    if cand.low_confidence:
        return GateDecision(
            True,
            f"candidato aceito com BAIXA CONFIANCA (variancia {cand.mean_variance:.2f}); aumente DRIFT_REPETITIONS",
        )
    return GateDecision(True, "candidato nao regrediu")
