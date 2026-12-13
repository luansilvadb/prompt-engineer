"""Os jobs em memória. As funções travam o dicionário porque a API e a otimização rodam em threads diferentes."""

import asyncio
import threading


class JobState:
    def __init__(self) -> None:
        self.logs: list[str] = []
        self.mcts_nodes: list[dict] = []
        self.status = "idle"
        self.result: str | None = None
        self.original_skill = ""
        self.model_name: str | None = None
        self.model_prefix: str | None = None
        self.api_base: str | None = None
        self.api_key: str | None = None
        self.regras_adicionais = ""
        self.is_deleted = False
        self.events_queue: asyncio.Queue = asyncio.Queue()


jobs: dict[str, JobState] = {}
_jobs_lock = threading.Lock()


def get_job(job_id: str) -> JobState | None:
    with _jobs_lock:
        return jobs.get(job_id)


def set_job(job_id: str, job: JobState) -> None:
    with _jobs_lock:
        jobs[job_id] = job


def remove_job(job_id: str) -> None:
    with _jobs_lock:
        jobs.pop(job_id, None)


def _cancel(job: JobState, reason: str) -> None:
    job.status = "cancelled"
    job.events_queue.put_nowait({"type": "log", "data": {"text": f"\n[!] {reason}"}})


def cancel_job(job_id: str) -> None:
    with _jobs_lock:
        job = jobs.get(job_id)
        if job and job.status == "running":
            _cancel(job, "OTIMIZAÇÃO INTERROMPIDA PELO USUÁRIO.")


def cancel_all_active_jobs() -> None:
    with _jobs_lock:
        for job in jobs.values():
            if job.status in ("running", "idle"):
                _cancel(job, "OTIMIZAÇÃO CANCELADA POR NOVA REQUISIÇÃO.")
