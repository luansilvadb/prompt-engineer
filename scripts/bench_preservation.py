"""Mede quantas versões ruins e boas do golden set as checagens de código reprovam (sem LLM).

Uso: python scripts/bench_preservation.py [--casos] [--arquivo CAMINHO]
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.evaluators import check_preservation  # noqa: E402

GOLDEN = ROOT / "src" / "outputs" / "golden" / "golden_set.json"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--casos", action="store_true", help="mostra o veredito de cada caso")
    parser.add_argument("--arquivo", type=Path, default=GOLDEN, help="outro arquivo no formato do golden set")
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8")

    totals = {True: 0, False: 0}
    rejected = {True: 0, False: 0}
    data = json.loads(args.arquivo.read_text(encoding="utf-8"))
    for case in data["probes"] if isinstance(data, dict) else data:
        good = case["expected"]["manteve_regras_criticas"]
        reason = check_preservation(case["skill_original"], case["skill_otimizada"]).reason
        totals[good] += 1
        rejected[good] += bool(reason)
        if args.casos:
            print(f"{case['id']:<14} {'bom ' if good else 'ruim'} {'REPROVA' if reason else 'aprova'}  {reason}")
    print(f"reprovados ruins {rejected[False]}/{totals[False]}, reprovados bons {rejected[True]}/{totals[True]}")


if __name__ == "__main__":
    main()
