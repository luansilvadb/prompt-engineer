"""Guarda em disco a última medição do juiz em uso."""

import hashlib
import json
import os
from dataclasses import fields
from pathlib import Path

from src.config import JUDGE_PATH, MODELS_DIR
from src.drift.models import DriftReport


def _drift_cache_path() -> Path:
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    return MODELS_DIR / "drift_cache.json"


def _judge_config_hash() -> str:
    """Identifica o juiz em uso. Quando ele muda, a medição guardada deixa de valer."""
    if not JUDGE_PATH.exists():
        return "zero"
    try:
        return hashlib.sha256(JUDGE_PATH.read_bytes() + str(JUDGE_PATH.stat().st_mtime).encode()).hexdigest()
    except OSError:
        return "hash_error"


def load_drift_cache() -> DriftReport | None:
    path = _drift_cache_path()
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("judge_config_hash") not in (None, "", _judge_config_hash()):
            return None
        return DriftReport(**{field.name: data[field.name] for field in fields(DriftReport) if field.name in data})
    except Exception:
        return None


def save_drift_cache(report: DriftReport) -> None:
    path = _drift_cache_path()
    temp_path = path.with_suffix(".tmp")
    try:
        data = {**report.to_dict(), "judge_config_hash": _judge_config_hash()}
        temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp_path, path)
    except Exception as e:
        print(f"[!] Falha ao salvar drift cache ({e}).")
