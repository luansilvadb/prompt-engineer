import datetime
import json
import os
import re
import uuid
from pathlib import Path

JOBS_DIR = Path('src/outputs/jobs')

# O id chega pela URL e vira nome de arquivo: sem barra, ponto nem dois-pontos, ele não sai de JOBS_DIR.
_JOB_ID = re.compile(r'[A-Za-z0-9_-]+')


def save_optimized_skill(content: str) -> Path:
    """
    Salva o conteúdo da skill otimizada em um arquivo com timestamp.
    Retorna o caminho (Path) do arquivo salvo.
    """
    output_dir = Path('src/outputs/skills')
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.datetime.now().strftime('%Y%m%d_%H%M%S')
    output_file = output_dir / f'skill_otimizada_{timestamp}.md'
    output_file.write_text(content, encoding='utf-8')
    return output_file

def init_store():
    JOBS_DIR.mkdir(parents=True, exist_ok=True)

def save_job_state(job_id: str, job) -> None:
    init_store()
    file_path = JOBS_DIR / f"{job_id}.json"

    # We serialize all fields except the events_queue and api keys for security
    state_dict = {
        "id": job_id,
        "status": job.status,
        "original_skill": job.original_skill,
        "result": job.result,
        "logs": job.logs,
        "mcts_nodes": job.mcts_nodes,
        "model_name": job.model_name,
        "model_prefix": job.model_prefix,
        "regras_adicionais": job.regras_adicionais
    }

    # Write atomically via temp file with unique suffix to avoid WinError 32
    # race condition when SSE and background task write concurrently
    temp_id = uuid.uuid4().hex[:8]
    temp_path = file_path.with_suffix(f".{temp_id}.tmp")
    try:
        with open(temp_path, 'w', encoding='utf-8') as f:
            json.dump(state_dict, f, ensure_ascii=False, indent=2)
        os.replace(temp_path, file_path)
    except OSError as e:
        # Cleanup temp file on failure
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        print(f"[Store] Failed to save job {job_id}: {e}")
    except Exception as e:
        if temp_path.exists():
            try:
                temp_path.unlink()
            except OSError:
                pass
        print(f"[Store] Failed to save job {job_id}: {e}")

def _read_job_summary(file_path: Path, status: str = None) -> dict:
    try:
        mtime = file_path.stat().st_mtime
        with open(file_path, encoding='utf-8') as f:
            data = json.load(f)
            job_status = data.get("status", "unknown")

            if status and job_status != status:
                return None

            return {
                "id": data.get("id", file_path.stem),
                "status": job_status,
                "model_name": data.get("model_name"),
                "original_skill": data.get("original_skill", "")[:100] + "...",
                "updated_at": mtime
            }
    except Exception as e:
        print(f"[Store] Error loading job file {file_path}: {e}")
        return None

def load_all_jobs(skip: int = 0, limit: int = 50, status: str = None) -> dict:
    init_store()
    jobs = []
    for file_path in JOBS_DIR.glob('*.json'):
        job_data = _read_job_summary(file_path, status)
        if job_data:
            jobs.append(job_data)

    jobs.sort(key=lambda x: x["updated_at"], reverse=True)

    total = len(jobs)
    items = jobs[skip : skip + limit]

    return {
        "total": total,
        "items": items,
        "skip": skip,
        "limit": limit
    }

def load_job(job_id: str) -> dict:
    init_store()
    file_path = JOBS_DIR / f"{job_id}.json"
    if not _JOB_ID.fullmatch(job_id) or not file_path.exists():
        return None

    try:
        with open(file_path, encoding='utf-8') as f:
            return json.load(f)
    except Exception as e:
        print(f"[Store] Error loading job {job_id}: {e}")
        return None

def delete_job(job_id: str) -> bool:
    init_store()
    file_path = JOBS_DIR / f"{job_id}.json"
    if _JOB_ID.fullmatch(job_id) and file_path.exists():
        try:
            file_path.unlink()
            return True
        except Exception as e:
            print(f"[Store] Error deleting job {job_id}: {e}")
            return False
    return False
