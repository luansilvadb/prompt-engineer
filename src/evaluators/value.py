"""Estimativa da qualidade de uma skill só pelo texto, sem chamar o modelo.

É o ``prior`` do nó na árvore: orienta a seleção antes de haver recompensa observada.
"""

import re

BIAS = 0.3
WEIGHTS = {
    "length": 0.15,
    "structure": 0.20,
    "format": 0.15,
    "robustness": 0.20,
    "diversity": 0.15,
    "completeness": 0.15,
}
IMPERATIVE = re.compile(
    r"\b(DEVE|NUNCA|SEMPRE|OBRIGATÓRIO|PROIBIDO|CRITICAL|MUST|NEVER|ALWAYS)\b",
    re.IGNORECASE,
)
EXAMPLE = re.compile(r"(?:exemplo|example|ex:|e\.g\.)", re.IGNORECASE)
ANTIPATTERN = re.compile(r"(?:anti.?padr|nunca|never|avoid|não faça)", re.IGNORECASE)


def _features(text: str) -> dict[str, float]:
    chars = len(text)
    lines = text.strip().split("\n")
    headers = sum(line.strip().startswith("#") for line in lines)
    lists = sum(bool(re.match(r"^\s*[-*]\s", line)) for line in lines)
    bolds = len(re.findall(r"\*\*[^*]+\*\*", text))
    code_blocks = text.count("```") // 2
    words = re.findall(r"[a-záàâãéêíóôõúç]+", text.lower())
    # Ordens no começo e no fim: as do meio o modelo tende a esquecer.
    edges = len(IMPERATIVE.findall(text[: chars // 4])) + len(IMPERATIVE.findall(text[3 * chars // 4 :]))
    return {
        "length": 1.0 - abs(min(max(chars, 500), 8000) - 3000) / 3000.0,
        "structure": min(1.0, (headers + lists) / len(lines) * 10),
        "format": min(1.0, (headers + bolds + lists + code_blocks) / len(lines) * 5),
        "robustness": min(1.0, edges / 6.0),
        "diversity": min(1.0, len(set(words)) / max(1, len(words)) * 2),
        "completeness": 0.5 * bool(EXAMPLE.search(text)) + 0.5 * bool(ANTIPATTERN.search(text)),
    }


def estimate_value(text: str) -> float:
    """Nota estimada, de 0 a 1."""
    features = _features(text)
    return max(0.0, min(1.0, BIAS + sum(weight * features[name] for name, weight in WEIGHTS.items())))
