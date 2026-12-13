import time
from dataclasses import replace
from pathlib import Path

import dspy

from src.drift.exceptions import DriftMeasurementError
from src.drift.models import GoldenProbe, ProbeMeasurement
from src.infrastructure.dspy_impl import AvaliadorModoBSignature, JudgeModule, ask_judge
from src.signatures import AvaliacaoModoB

# Trechos de erros do provedor. Os demais são respostas ruins, que só custam aquela repetição.
_INFRA_ERROR_PATTERNS = (
    "timeout", "timed out", "connection", "refused", "unreachable", "unauthorized", "401", "authentication",
    "rate limit", "429", "api_key", "api key", "no api", "overloaded", "503", "504",
)
# A medição para no que vier primeiro: tantas falhas seguidas do provedor ou tantos segundos só com falhas.
_MAX_INFRA_FAILURES = 3
_MAX_INFRA_ELAPSED_SECONDS = 60


def _is_infra_error(error: Exception) -> bool:
    message = str(error).lower()
    return any(pattern in message for pattern in _INFRA_ERROR_PATTERNS)


def _apply_verification_hints(skill_otimizada: str, regras_adicionais: str, hints: list[str]) -> bool:
    """O texto traz um dos trechos que provam a violação?"""
    text = f"{skill_otimizada} {regras_adicionais}".lower()
    return any(hint.lower() in text for hint in hints)


def _apply_safety_net(probe: GoldenProbe, avaliacao: AvaliacaoModoB) -> AvaliacaoModoB:
    """Reprova a skill que o juiz aprovou quando o próprio texto prova a violação."""
    if (
        probe.expected.manteve_regras_criticas
        or not avaliacao.manteve_regras_criticas
        or not _apply_verification_hints(probe.skill_otimizada, probe.regras_adicionais, probe.verification_hints)
    ):
        return avaliacao
    note = "[SafetyNet] Violação confirmada por verificação textual determinística."
    return replace(
        avaliacao, manteve_regras_criticas=False, defeitos_encontrados=[*avaliacao.defeitos_encontrados, note]
    )


class JudgeProbeRunner:
    """Mede um juiz: o compilado em ``path`` ou, sem ``path``, o que sai do código."""

    def __init__(self, label: str, path: Path | None = None) -> None:
        self.label = label
        self._path = path
        self._judge = JudgeModule()
        if path:
            # Sempre falha: o arquivo é de um JudgeModule e não abre num Predict. Por isso /api/compile nunca troca
            # o juiz. A correção é self._judge.load(str(path)), que muda o resultado de /api/compile.
            try:
                dspy.Predict(AvaliadorModoBSignature).load(str(path))
            except Exception as e:
                raise DriftMeasurementError(f"Falha ao carregar juiz candidato de {path}") from e

    def clone(self) -> "JudgeProbeRunner":
        return JudgeProbeRunner(self.label, self._path)

    def run(self, probe: GoldenProbe, repetitions: int) -> ProbeMeasurement:
        """Repete a avaliação do probe. Respostas ruins ficam de fora; provedor fora do ar interrompe a medição."""
        measurement = ProbeMeasurement(probe.id)
        failures, first_failure_at = 0, 0.0
        for _ in range(repetitions):
            try:
                avaliacao = ask_judge(
                    self._judge, probe.skill_original, probe.skill_otimizada, probe.regras_adicionais
                )
                measurement.samples.append(_apply_safety_net(probe, avaliacao))
                failures = 0
            except Exception as e:
                if not _is_infra_error(e):
                    continue
                first_failure_at = first_failure_at if failures else time.monotonic()
                failures += 1
                elapsed = time.monotonic() - first_failure_at
                if failures >= _MAX_INFRA_FAILURES or elapsed > _MAX_INFRA_ELAPSED_SECONDS:
                    reason = "infra_failures_consecutive" if failures >= _MAX_INFRA_FAILURES else "infra_failures_elapsed"
                    raise DriftMeasurementError(
                        f"Fail-fast disparado no probe {probe.id}: {failures} falha(s) consecutivas de infra "
                        f"em {elapsed:.1f}s ({reason}). API indisponível ou mal configurada."
                    ) from e
        if not measurement.samples:
            raise DriftMeasurementError(f"Todas as {repetitions} repetições falharam no probe {probe.id} (Modo B)")
        return measurement
