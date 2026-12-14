"""Similaridade de sentido entre frases, com os vetores guardados em memória."""

import logging

import numpy as np
from sentence_transformers import SentenceTransformer, util

logger = logging.getLogger(__name__)

# Global singleton to avoid reloading the model
_embedder = None
_embedder_failed = False
_vectors: dict[str, np.ndarray] = {}
_MAX_VECTORS = 8192  # 384 números por frase: cerca de 12 MB


def get_embedder():
    global _embedder
    if _embedder is None:
        _embedder = SentenceTransformer("paraphrase-multilingual-MiniLM-L12-v2")
    return _embedder


def similarities(texts: list[str], passages: list[str]) -> list[list[float]] | None:
    """Similaridade (cosseno) de cada texto com cada trecho; ``None`` se o modelo não puder ser carregado.

    A falha é lembrada: sem rede, cada nova tentativa de baixar o modelo travaria a busca.
    """
    global _embedder_failed
    if _embedder_failed:
        return None
    try:
        model = get_embedder()
    except Exception as error:
        _embedder_failed = True
        logger.warning("Modelo de embeddings indisponível; comparação só por palavras: %s", error)
        return None
    # As frases da original se repetem a cada candidata, e as da candidata, entre uma checagem e outra.
    vectors = {text: _vectors[text] for text in {*texts, *passages} if text in _vectors}
    if new := [text for text in dict.fromkeys([*texts, *passages]) if text not in vectors]:
        vectors.update(zip(new, model.encode(new, convert_to_tensor=True).cpu().numpy(), strict=True))
        if len(_vectors) + len(new) > _MAX_VECTORS:
            _vectors.clear()
        _vectors.update((text, vectors[text]) for text in new[:_MAX_VECTORS])
    return util.cos_sim(*(np.stack([vectors[text] for text in group]) for group in (texts, passages))).tolist()
