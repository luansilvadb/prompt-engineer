"""Os jobs e as skills prontas em disco."""

import datetime
import json
import os
import re
import uuid
from contextlib import suppress
from pathlib import Path

JOBS_DIR = Path("src/outputs/jobs")
SKILLS_DIR = Path("src/outputs/skills")

# O id chega pela URL e vira nome de arquivo: sem barra, ponto nem dois-pontos, ele não sai de JOBS_DIR.
_JOB_ID = re.compile(r"[\w-]+")

# A chave da API fica de fora.
_SAVED_FIELDS = (
    "status", "original_skill", "result", "logs", "mcts_nodes", "model_name", "model_prefix", "regras_adicionais",
)


def save_optimized_skill(content: str) -> Path:
    """Guarda uma cópia da skill com a data e a hora no nome. Devolve o caminho."""
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    output_file = SKILLS_DIR / f"skill_otimizada_{datetime.datetime.now():%Y%m%d_%H%M%S}.md"
    output_file.write_text(content, encoding="utf-8")
    return output_file


def _job_path(job_id: str) -> Path:
    return JOBS_DIR / f"{job_id}.json"


def save_job_state(job_id: str, job) -> None:
    """Grava num arquivo temporário de nome único e troca. A tela e a otimização podem gravar ao mesmo tempo."""
    JOBS_DIR.mkdir(parents=True, exist_ok=True)
    temp_path = JOBS_DIR / f"{job_id}.{uuid.uuid4().hex[:8]}.tmp"
    data = {"id": job_id, **{field: getattr(job, field) for field in _SAVED_FIELDS}}
    try:
        temp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(temp_path, _job_path(job_id))
    except Exception as e:
        with suppress(OSError):
            temp_path.unlink(missing_ok=True)
        print(f"[Store] Failed to save job {job_id}: {e}")


def _read_job_summary(file_path: Path) -> dict | None:
    try:
        data = json.loads(file_path.read_text(encoding="utf-8"))
        return {
            "id": data.get("id", file_path.stem),
            "status": data.get("status", "unknown"),
            "model_name": data.get("model_name"),
            "original_skill": data.get("original_skill", "")[:100] + "...",
            "updated_at": file_path.stat().st_mtime,
        }
    except Exception as e:
        print(f"[Store] Error loading job file {file_path}: {e}")
        return None


def load_all_jobs(skip: int = 0, limit: int = 50, status: str | None = None) -> dict:
    """Uma página dos resumos, do mais novo ao mais antigo."""
    summaries = [summary for path in JOBS_DIR.glob("*.json") if (summary := _read_job_summary(path))]
    jobs = sorted(
        (job for job in summaries if not status or job["status"] == status),
        key=lambda job: job["updated_at"],
        reverse=True,
    )
    return {"total": len(jobs), "items": jobs[skip : skip + limit], "skip": skip, "limit": limit}


def load_job(job_id: str) -> dict | None:
    path = _job_path(job_id)
    if not _JOB_ID.fullmatch(job_id) or not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        print(f"[Store] Error loading job {job_id}: {e}")
        return None


def delete_job(job_id: str) -> bool:
    path = _job_path(job_id)
    if not _JOB_ID.fullmatch(job_id) or not path.exists():
        return False
    try:
        path.unlink()
        return True
    except Exception as e:
        print(f"[Store] Error deleting job {job_id}: {e}")
        return False
