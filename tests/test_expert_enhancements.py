from unittest.mock import MagicMock, patch

from src.teleprompter import _run_teleprompt


def test_teleprompt_optimizer_type_fallback(tmp_path):
    trainset = [MagicMock()]
    cand_path = tmp_path / "candidate.json"

    from dspy.teleprompt import BootstrapFewShot
    with patch.object(BootstrapFewShot, "compile") as mock_compile:
        mock_compiled = MagicMock()
        mock_compile.return_value = mock_compiled

        _run_teleprompt(trainset, cand_path, optimizer_type="bootstrap")
        assert mock_compile.called

def test_teleprompt_quality_metric(tmp_path):
    trainset = [MagicMock()]
    cand_path = tmp_path / "candidate.json"

    captured_metric = None
    from dspy.teleprompt import BootstrapFewShot
    def mock_init(self, metric=None, **kwargs):
        nonlocal captured_metric
        captured_metric = metric

    with patch.object(BootstrapFewShot, "__init__", mock_init):
        with patch.object(BootstrapFewShot, "compile") as mock_compile:
            mock_compiled = MagicMock()
            mock_compile.return_value = mock_compiled

            _run_teleprompt(trainset, cand_path, optimizer_type="bootstrap")
            assert captured_metric is not None

            # Testar casos do quality_metric
            pred_invalid_rule = MagicMock()
            pred_invalid_rule.manteve_regras_criticas = False
            assert captured_metric(None, pred_invalid_rule) is False

            pred_no_feedback = MagicMock()
            pred_no_feedback.manteve_regras_criticas = True
            pred_no_feedback.feedback_detalhado = ""
            assert captured_metric(None, pred_no_feedback) is False

            pred_valid = MagicMock()
            pred_valid.manteve_regras_criticas = True
            pred_valid.feedback_detalhado = "Feedback construtivo e detalhado."
            assert captured_metric(None, pred_valid) is True
