"""O programa inteiro sai igual à gravação de referência, feita com o código de antes do enxugamento.

Se a mudança de comportamento for de propósito, grave de novo no mesmo commit, com a diferença explicada:
``python -m tests.reference.record tests/reference/data``.
"""

import difflib
import importlib.metadata
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "tests" / "reference" / "data"
VERSIONS = json.loads((DATA / "versoes.json").read_text(encoding="utf-8"))


def _readable(folder, name):
    """As linhas do arquivo, com os textos longos de volta no lugar."""
    texts = json.loads((folder / "textos.json").read_text(encoding="utf-8"))
    content = (folder / name).read_text(encoding="utf-8") if (folder / name).exists() else ""
    return re.sub(r'"@(\w{16})"', lambda ref: json.dumps(texts[ref[1]], ensure_ascii=False), content).splitlines()


def _around(old, new, width=160):
    start = next((i for i, (a, b) in enumerate(zip(old, new, strict=False)) if a != b), min(len(old), len(new)))
    start = max(0, start - width // 2)
    return f"  antes: {old[start : start + width]}\n  agora: {new[start : start + width]}"


def _first_difference(name, recorded):
    old, new = _readable(DATA, name), _readable(recorded, name)
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        if tag != "equal":
            return f"{name}, linha {i1 + 1}:\n" + _around("\n".join(old[i1:i2]), "\n".join(new[j1:j2]))
    return f"{name}: só muda a numeração dos textos"


@pytest.mark.skipif(
    VERSIONS != {name: importlib.metadata.version(name) for name in VERSIONS},
    reason=f"a referência foi gravada com {VERSIONS}; outra versão monta as mensagens de outro jeito",
)
def test_o_programa_sai_igual_a_referencia(tmp_path):
    done = subprocess.run(
        [sys.executable, "-m", "tests.reference.record", str(tmp_path)],
        cwd=ROOT,
        env=os.environ | {"PYTHONHASHSEED": "0", "PYTHONUTF8": "1"},
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert done.returncode == 0, done.stderr[-4000:]
    names = {p.relative_to(folder).as_posix() for folder in (DATA, tmp_path) for p in folder.rglob("*.json")}
    different = [
        name
        for name in sorted(names - {"textos.json"})
        if not ((DATA / name).exists() and (tmp_path / name).exists())
        or (DATA / name).read_bytes() != (tmp_path / name).read_bytes()
    ]
    assert not different, f"{len(different)} arquivos mudaram. " + "\n".join(
        _first_difference(name, tmp_path) for name in different[:3]
    )
    assert (DATA / "textos.json").read_bytes() == (tmp_path / "textos.json").read_bytes()
