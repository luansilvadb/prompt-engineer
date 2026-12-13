"""Mede quantas versões ruins e boas do golden set as checagens de código reprovam (sem LLM).

Uso: python scripts/bench_preservation.py [--baseline] [--casos] [--arquivo CAMINHO]
"""

import argparse
import json
import sys
from collections.abc import Callable
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GOLDEN = ROOT / "src" / "outputs" / "golden" / "golden_set.json"


def _baseline(original: str, candidate: str) -> str:
    """Checagens de código anteriores à de preservação; a semântica precisa do modelo de embeddings."""
    from src.evaluators import evaluate_heuristics
    from src.optimizer import _check_density_critical, _check_lexical_critical, _check_semantic_critical

    checks: dict[str, Callable[[], bool]] = {
        "densidade lexical": lambda: _check_lexical_critical(candidate),
        "densidade informacional": lambda: _check_density_critical(candidate, original),
        "semântica": lambda: _check_semantic_critical(candidate, original),
        "heurística": lambda: evaluate_heuristics(candidate)["prune"],
        "tamanho": lambda: candidate == original or len(candidate) < 10,
    }
    return "; ".join(name for name, failed in checks.items() if failed())


def _preservation(original: str, candidate: str) -> str:
    from src.evaluators import check_preservation

    return check_preservation(original, candidate).reason


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="store_true", help="usa só as checagens que já existiam")
    parser.add_argument("--casos", action="store_true", help="mostra o veredito de cada caso")
    parser.add_argument("--arquivo", type=Path, default=GOLDEN, help="outro arquivo no formato do golden set")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    check = _baseline if args.baseline else _preservation
    totals = {True: 0, False: 0}
    rejected = {True: 0, False: 0}
    data = json.loads(args.arquivo.read_text(encoding="utf-8"))
    for case in data["probes"] if isinstance(data, dict) else data:
        good = case["expected"]["manteve_regras_criticas"]
        reason = check(case["skill_original"], case["skill_otimizada"])
        totals[good] += 1
        rejected[good] += bool(reason)
        if args.casos:
            print(f"{case['id']:<14} {'bom ' if good else 'ruim'} {'REPROVA' if reason else 'aprova'}  {reason}")
    print(f"reprovados ruins {rejected[False]}/{totals[False]}, reprovados bons {rejected[True]}/{totals[True]}")


if __name__ == "__main__":
    main()
