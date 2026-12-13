from unittest.mock import MagicMock, patch

from src.evaluators import get_embedder


def test_singleton_loading():
    """get_embedder() must always return the same instance (singleton pattern)."""
    with patch('src.evaluators.semantic.SentenceTransformer') as mock_st:
        mock_st.return_value = MagicMock()
        # Reset singleton so our mock is used
        import src.evaluators.semantic as sem
        original = sem._embedder
        sem._embedder = None
        try:
            embedder1 = get_embedder()
            embedder2 = get_embedder()
            assert embedder1 is embedder2
            assert mock_st.call_count == 1  # model loaded only once
        finally:
            sem._embedder = original  # restore previous state
