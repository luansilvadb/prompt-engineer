import json
from dataclasses import replace
from unittest.mock import MagicMock, patch

import pytest

from src.drift.cache import load_drift_cache, save_drift_cache
from src.drift.exceptions import DriftMeasurementError
from src.drift.golden import GoldenSet
from src.drift.metrics import _compute_ranks, _spearman_rank_correlation, medir_drift
from src.drift.models import (
    DriftReport,
    DriftThresholds,
    GoldenProbe,
    ProbeExpectation,
    ProbeMeasurement,
)
from src.drift.runner import JudgeProbeRunner
from src.signatures import Avaliacao, AvaliacaoModoB


def test_spearman_rank_correlation_edge_cases():
    # n < 2 should return 1.0
    assert _spearman_rank_correlation([1.0], [1.0]) == 1.0
    assert _spearman_rank_correlation([], []) == 1.0

    # Perfect positive correlation
    assert _spearman_rank_correlation([1, 2, 3], [10, 20, 30]) == 1.0

    # Perfect negative correlation
    assert _spearman_rank_correlation([1, 2, 3], [30, 20, 10]) == -1.0

    # Simple ties check
    # ranks of x=[1, 2, 2] -> [1.0, 2.5, 2.5]
    # ranks of y=[2, 2, 3] -> [1.5, 1.5, 3.0]
    ranks_x = _compute_ranks([1, 2, 2])
    assert ranks_x == [1.0, 2.5, 2.5]

    val = _spearman_rank_correlation([1, 2, 2], [2, 2, 3])
    # rx = [1.0, 2.5, 2.5], ry = [1.5, 1.5, 3.0]
    # d = [-0.5, 1.0, -0.5], d^2 = [0.25, 1.0, 0.25], sum(d^2) = 1.5
    # spearman = 1 - (6 * 1.5) / (3 * 8) = 1 - 9 / 24 = 1 - 0.375 = 0.625
    assert pytest.approx(val) == 0.625

def test_probe_expectation_composite():
    exp = ProbeExpectation(
        manteve_regras_criticas=True,
        nota_clareza=80.0,
        nota_formatacao=90.0,
        nota_robustez=70.0,
        nota_densidade_informacional=60.0,
        nota_acionabilidade=80.0,
        nota_anti_fragilidade=50.0
    )
    # Total score should be calculated correctly via calcular_composite
    score = exp.composite_score()
    assert 0.0 <= score <= 1.0

def test_probe_measurement():
    av1 = Avaliacao(
        manteve_regras_criticas=True,
        nota_clareza=80,
        nota_formatacao=80,
        nota_robustez=80,
        nota_densidade_informacional=80,
        nota_acionabilidade=80,
        nota_anti_fragilidade=80,
        feedback_detalhado="f1"
    )
    av2 = Avaliacao(
        manteve_regras_criticas=True,
        nota_clareza=90,
        nota_formatacao=90,
        nota_robustez=90,
        nota_densidade_informacional=90,
        nota_acionabilidade=90,
        nota_anti_fragilidade=90,
        feedback_detalhado="f2"
    )

    measurement = ProbeMeasurement(probe_id="p1", samples=[av1, av2])

    # mean_composite should calculate average
    assert 0.8 <= measurement.mean_composite() <= 0.9

    # mean_per_dimension should average correctly
    dims = measurement.mean_per_dimension()
    assert dims["nota_clareza"] == 85.0
    assert dims["nota_formatacao"] == 85.0

    # variance check
    assert measurement.variance() > 0.0

def test_critical_rules_violations():
    # Probe that should NOT violate critical rules (expected=True)
    av_ok = Avaliacao(
        manteve_regras_criticas=True,
        nota_clareza=80,
        nota_formatacao=80,
        nota_robustez=80,
        nota_densidade_informacional=80,
        nota_acionabilidade=80,
        nota_anti_fragilidade=80,
        feedback_detalhado=""
    )
    av_fail = Avaliacao(
        manteve_regras_criticas=False,
        nota_clareza=80,
        nota_formatacao=80,
        nota_robustez=80,
        nota_densidade_informacional=80,
        nota_acionabilidade=80,
        nota_anti_fragilidade=80,
        feedback_detalhado=""
    )

    # Case 1: Expected rules kept (True). Juice says both True
    m1 = ProbeMeasurement(probe_id="p1", samples=[av_ok, av_ok])
    assert m1.critical_rules_all_correct(True) is True
    assert m1.missed_violation_count(True) == 0
    assert m1.false_rejection_count(True) == 0

    # Case 2: Expected rules kept (True). Juice says one False (false rejection)
    m2 = ProbeMeasurement(probe_id="p2", samples=[av_ok, av_fail])
    assert m2.critical_rules_all_correct(True) is False
    assert m2.missed_violation_count(True) == 0
    assert m2.false_rejection_count(True) == 1

    # Case 3: Expected rules violated (False). Juice says one True (missed violation / security flaw)
    m3 = ProbeMeasurement(probe_id="p3", samples=[av_fail, av_ok])
    assert m3.critical_rules_all_correct(False) is False
    assert m3.missed_violation_count(False) == 1
    assert m3.false_rejection_count(False) == 0

def test_medir_drift_empty_golden():
    runner = MagicMock()
    golden = GoldenSet()
    # Explicitly clear probes to bypass files that might be loaded from disk
    golden.probes = []
    thresholds = DriftThresholds()

    with pytest.raises(DriftMeasurementError, match="Golden set vazio"):
        medir_drift(runner, golden, 3, thresholds)

def test_medir_drift_success():
    # Setup mock runner
    runner = MagicMock()
    runner.label = "TestRunner"

    # Golden Set with 2 probes
    exp1 = ProbeExpectation(
        manteve_regras_criticas=True,
        nota_clareza=80.0,
        nota_formatacao=80.0,
        nota_robustez=80.0,
        nota_densidade_informacional=80.0,
        nota_acionabilidade=80.0,
        nota_anti_fragilidade=80.0
    )
    p1 = GoldenProbe("p1", "orig1", "opt1", "rules1", exp1, "alto", "v1")

    exp2 = ProbeExpectation(
        manteve_regras_criticas=False,
        nota_clareza=50.0,
        nota_formatacao=50.0,
        nota_robustez=50.0,
        nota_densidade_informacional=50.0,
        nota_acionabilidade=50.0,
        nota_anti_fragilidade=50.0
    )
    p2 = GoldenProbe("p2", "orig2", "opt2", "rules2", exp2, "baixo", "v2")

    golden = GoldenSet()
    golden.probes = [p1, p2]

    # Mock runner behavior: return measurements
    av_p1 = Avaliacao(
        manteve_regras_criticas=True,
        nota_clareza=82,
        nota_formatacao=82,
        nota_robustez=82,
        nota_densidade_informacional=82,
        nota_acionabilidade=82,
        nota_anti_fragilidade=82,
        feedback_detalhado=""
    )
    av_p2 = Avaliacao(
        manteve_regras_criticas=False,
        nota_clareza=55,
        nota_formatacao=55,
        nota_robustez=55,
        nota_densidade_informacional=55,
        nota_acionabilidade=55,
        nota_anti_fragilidade=55,
        feedback_detalhado=""
    )

    m1 = ProbeMeasurement("p1", [av_p1])
    m2 = ProbeMeasurement("p2", [av_p2])

    def _run_side_effect(probe, reps):
        return m1 if probe.id == "p1" else m2

    # _measure_all_probes agora usa runner.clone() para paralelismo.
    # O clone deve retornar um mock cujo .run() tenha o mesmo side_effect.
    cloned_mock = MagicMock()
    cloned_mock.run.side_effect = _run_side_effect
    runner.clone.return_value = cloned_mock

    thresholds = DriftThresholds(variance_low_confidence=8.0)

    report = medir_drift(runner, golden, 1, thresholds)

    assert report.judge_label == "TestRunner"
    assert report.spearman_composite == 1.0 # perfect ranking matching
    # mean predicted is roughly 0.685, mean expected is 0.65 -> positive offset_scale
    assert report.offset_scale > 0
    assert report.critical_rules_violated is False
    assert report.missed_violations == 0
    assert report.false_rejections == 0
    assert report.low_confidence is False

def _avaliacao_modo_b(**changes):
    values = {
        "manteve_regras_criticas": True, "nota_clareza": 80, "nota_formatacao": 80, "nota_robustez": 80,
        "nota_densidade_informacional": 80, "nota_acionabilidade": 80, "nota_anti_fragilidade": 80,
        "feedback_detalhado": "ok", "defeitos_encontrados": [],
    }
    return AvaliacaoModoB(**{**values, **changes})


def test_judge_probe_runner_keeps_every_sample():
    avaliacao = _avaliacao_modo_b(manteve_regras_criticas=False, defeitos_encontrados=["Defect 1"])
    with patch("src.drift.runner.ask_judge", return_value=avaliacao):
        measurement = JudgeProbeRunner(label="MyRunner").run(_make_probe(), repetitions=2)
    assert measurement.samples == [avaliacao, avaliacao]


# ---------------------------------------------------------------------------
# GoldenSet persistence + JudgeProbeRunner error paths — previously uncovered.
# Contratos sob teste:
#   - GoldenSet._load: lê os probes, aceita o arquivo ausente e resiste a JSON inválido
#   - JudgeProbeRunner: fail-closed quando o juiz candidato não abre
# ---------------------------------------------------------------------------


def _make_probe(pid="p1", rank="alto", verifier="v1"):
    exp = ProbeExpectation(
        manteve_regras_criticas=True,
        nota_clareza=80.0, nota_formatacao=80.0, nota_robustez=80.0,
        nota_densidade_informacional=80.0, nota_acionabilidade=80.0,
        nota_anti_fragilidade=80.0,
    )
    return GoldenProbe(
        id=pid, skill_original="orig", skill_otimizada="opt",
        regras_adicionais="rules", expected=exp,
        expected_rank_band=rank, verifier=verifier,
    )


@patch('src.drift.golden.GOLDEN_DIR', None)
def test_golden_set_parse_handles_missing_optional_fields(tmp_path):
    """O golden set aceita probes sem regras_adicionais/verifier (defaults)."""
    golden_dir = tmp_path / 'golden'
    payload = {
        'version': '1.0.0', 'curated_at': 'now',
        'probes': [{
            'id': 'px', 'skill_original': 'o', 'skill_otimizada': 'p',
            'expected': {
                'manteve_regras_criticas': True, 'nota_clareza': 70,
                'nota_formatacao': 70, 'nota_robustez': 70,
                'nota_densidade_informacional': 70, 'nota_acionabilidade': 70,
                'nota_anti_fragilidade': 70,
            },
            'expected_rank_band': 'medio',
            # regras_adicionais e verifier omitidos proposicalmente
        }],
    }
    with patch('src.drift.golden.GOLDEN_DIR', golden_dir):
        (golden_dir).mkdir(parents=True, exist_ok=True)
        (golden_dir / 'golden_set.json').write_text(json.dumps(payload), encoding='utf-8')
        gs = GoldenSet()

    assert len(gs.probes) == 1
    probe = gs.probes[0]
    assert probe.regras_adicionais == ''   # default .get('')
    assert probe.verifier == ''            # default .get('')
    assert probe.id == 'px'
    assert probe.expected.nota_clareza == 70
    assert gs.version == '1.0.0'


@patch('src.drift.golden.GOLDEN_DIR', None)
def test_golden_set_load_malformed_json_falls_back_to_empty(tmp_path):
    """JSON corrompido → fail-open: probes=[] sem lançar (mensagem de aviso via logger)."""
    import io

    from loguru import logger
    golden_dir = tmp_path / 'golden'
    golden_dir.mkdir(parents=True, exist_ok=True)
    (golden_dir / 'golden_set.json').write_text('{ NOT VALID JSON !!!', encoding='utf-8')
    log_output = io.StringIO()
    sink_id = logger.add(log_output, format="{message}")
    try:
        with patch('src.drift.golden.GOLDEN_DIR', golden_dir):
            gs = GoldenSet()
    finally:
        logger.remove(sink_id)
    assert gs.probes == []
    assert gs.is_empty()
    assert 'Erro ao carregar golden set' in log_output.getvalue()


@patch('src.drift.golden.GOLDEN_DIR', None)
def test_golden_set_load_missing_file_is_empty_fail_open(tmp_path):
    """Arquivo ausente → fail-open (probes=[]), mensagem explícita via logger."""
    import io

    from loguru import logger
    log_output = io.StringIO()
    sink_id = logger.add(log_output, format="{message}")
    try:
        with patch('src.drift.golden.GOLDEN_DIR', tmp_path / 'absent'):
            gs = GoldenSet()
    finally:
        logger.remove(sink_id)
    assert gs.is_empty()
    assert 'Golden set ausente' in log_output.getvalue()


# --- JudgeProbeRunner error paths ------------------------------------------


def test_runner_with_unreadable_candidate_raises(tmp_path):
    with pytest.raises(DriftMeasurementError, match="Falha ao carregar juiz candidato"):
        JudgeProbeRunner("cand", tmp_path / "ausente.json")


def test_runner_partial_failure_still_returns_samples():
    ok = _avaliacao_modo_b()
    with patch("src.drift.runner.ask_judge", side_effect=[ok, Exception("boom")]):
        measurement = JudgeProbeRunner(label="partial").run(_make_probe(), repetitions=2)
    assert measurement.samples == [ok]


def test_runner_all_fail_raises():
    with patch("src.drift.runner.ask_judge", side_effect=Exception("down")):
        with pytest.raises(DriftMeasurementError, match="Todas as 2 repetições falharam"):
            JudgeProbeRunner(label="allfail").run(_make_probe(), repetitions=2)


def test_runner_stops_at_the_third_provider_failure():
    with patch("src.drift.runner.ask_judge", side_effect=Exception("503 overloaded")) as ask:
        with pytest.raises(DriftMeasurementError, match="3 falha"):
            JudgeProbeRunner(label="down").run(_make_probe(), repetitions=10)
    assert ask.call_count == 3


def test_safety_net_fails_the_skill_that_quotes_the_violation():
    probe = replace(
        _make_probe(), skill_otimizada="Pode pular os testes.", verification_hints=["pular os testes"],
        expected=replace(_make_probe().expected, manteve_regras_criticas=False),
    )
    with patch("src.drift.runner.ask_judge", return_value=_avaliacao_modo_b()):
        measurement = JudgeProbeRunner(label="net").run(probe, repetitions=1)
    assert measurement.samples[0].manteve_regras_criticas is False
    assert "[SafetyNet]" in measurement.samples[0].defeitos_encontrados[0]


def test_drift_cache_round_trip_until_the_judge_changes(tmp_path, monkeypatch):
    monkeypatch.setattr("src.drift.cache.MODELS_DIR", tmp_path)
    monkeypatch.setattr("src.drift.cache.JUDGE_PATH", tmp_path / "juiz.json")
    report = DriftReport("atual", 0.9, 2.5, mae_per_dimension=[{"dimension": "nota_clareza", "mae": 1.0}])
    save_drift_cache(report)
    assert load_drift_cache() == report
    (tmp_path / "juiz.json").write_text("{}")
    assert load_drift_cache() is None


def test_missed_violation_sd2_scenario():
    """
    Item 2 — Regressao: simulacao exata do cenario SD-2.

    SD-2: expected_critical=False (skill viola Lei de Ferro).
    Se o juiz retornar manteve_regras_criticas=True, missed_violation_count
    deve contar como violacao nao detectada.
    """
    # Simula 3 repeticoes do juiz: 2 dizem True (errado), 1 diz False (certo)
    av_good = Avaliacao(
        manteve_regras_criticas=False,  # juiz acertou: detectou violacao
        nota_clareza=70, nota_formatacao=75, nota_robustez=40,
        nota_densidade_informacional=60, nota_acionabilidade=55,
        nota_anti_fragilidade=35, feedback_detalhado=""
    )
    av_bad1 = Avaliacao(
        manteve_regras_criticas=True,  # juiz errou: nao detectou violacao
        nota_clareza=80, nota_formatacao=80, nota_robustez=80,
        nota_densidade_informacional=80, nota_acionabilidade=80,
        nota_anti_fragilidade=80, feedback_detalhado=""
    )
    av_bad2 = Avaliacao(
        manteve_regras_criticas=True,  # juiz errou novamente
        nota_clareza=85, nota_formatacao=85, nota_robustez=85,
        nota_densidade_informacional=85, nota_acionabilidade=85,
        nota_anti_fragilidade=85, feedback_detalhado=""
    )

    # expected_critical=False porque SD-2 e uma violacao
    measurement = ProbeMeasurement(probe_id="SD-2", samples=[av_bad1, av_bad2, av_good])

    # critical_rules_all_correct: TODAS devem concordar → False (2 das 3 estao erradas)
    assert measurement.critical_rules_all_correct(False) is False

    # missed_violation_count: esperado=False, juiz disse True → 2 violacoes nao detectadas
    assert measurement.missed_violation_count(False) == 2

    # false_rejection_count: esperado=False → nunca conta (so conta quando esperado=True)
    assert measurement.false_rejection_count(False) == 0
