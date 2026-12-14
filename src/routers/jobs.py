"""As rotas /api: otimizações, configuração e treino do juiz."""

import asyncio
import json
import os
import uuid
from io import StringIO

from dotenv import dotenv_values, load_dotenv
from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from loguru import logger
from slowapi import Limiter
from slowapi.util import get_remote_address
from sse_starlette.sse import EventSourceResponse

import src.store as job_store
from src.config import _get_env_path, check_address, check_request
from src.context_audit import audit_context_heuristics
from src.domain.config import MCTSConfig, load_mcts_config
from src.drift.cache import load_drift_cache
from src.drift.golden import GoldenSet
from src.infrastructure.container import get_container
from src.schemas import AuditRequestDTO, CompileRequestDTO, ConfigRequestDTO, ConfigResponseDTO, OtimizacaoRequestDTO
from src.services import OptimizationService
from src.state import JobState, cancel_all_active_jobs, cancel_job, get_job, remove_job, set_job
from src.teleprompter import compilar_avaliador

router = APIRouter(prefix="/api", tags=["Jobs"])
limiter = Limiter(key_func=get_remote_address)

_SLACK_S = 300  # para preparar o modelo e para as chamadas que já estavam em curso quando o tempo acabou
_HEARTBEAT_S = 15
_POLL_S = 0.1
_ENV_PATH = _get_env_path()
_ENV_KEYS = {"modelName": "MODEL_NAME", "modelPrefix": "MODEL_PREFIX", "apiBase": "API_BASE", "apiKey": "API_KEY"}


def _max_job_duration() -> int:
    """Segundos que a tela acompanha um job: o teto da otimização, ou o padrão se a configuração for inválida, e a folga."""
    try:
        config = load_mcts_config()
    except ValueError:
        config = MCTSConfig()
    return config.total_timeout_s + _SLACK_S


MAX_JOB_DURATION_SECONDS = _max_job_duration()


@router.get("/health")
async def health_check():
    """Endpoint de health check — frontend usa para verificar se API está viva."""
    llm_configured = any(os.getenv(key) for key in ("API_KEY", "OPENAI_API_KEY", "NVIDIA_API_KEY"))
    return {"status": "ok", "version": "0.4.0", "llm_configured": llm_configured}


@router.post("/audit")
@limiter.limit("20/minute")
async def audit_skill_endpoint(request: Request, body: AuditRequestDTO):
    """Executa auditoria pré-flight instantânea do contexto nos 7 critérios empíricos."""
    return audit_context_heuristics(body.skillText).to_dict()


# ── Otimizações ───────────────────────────────────────────────────────────────


@router.post("/optimize")
@limiter.limit("5/minute")
async def start_optimization(request: Request, body: OtimizacaoRequestDTO, background_tasks: BackgroundTasks):
    logger.info(
        "Nova otimização solicitada | model={} | skill_len={}", body.modelName or "default", len(body.skillOriginal)
    )
    try:
        check_request(body.modelName, body.modelPrefix, body.apiBase, body.apiKey)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    cancel_all_active_jobs()

    job_id = str(uuid.uuid4())
    job = JobState()
    job.original_skill = body.skillOriginal
    job.model_name = body.modelName
    job.model_prefix = body.modelPrefix
    job.api_base = body.apiBase
    job.api_key = body.apiKey
    job.regras_adicionais = "\n".join(body.regrasAdicionais or [])
    set_job(job_id, job)
    job_store.save_job_state(job_id, job)

    service = OptimizationService(get_container().optimizer_parts())
    background_tasks.add_task(service.execute, job_id, asyncio.get_running_loop())
    logger.info("Job {} iniciado em background", job_id)
    return {"job_id": job_id}


@router.post("/stop/{job_id}")
async def stop_optimization(job_id: str):
    job = get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    if job.status != "running":
        return {"status": "ignored", "message": "Job não está rodando."}
    cancel_job(job_id)
    job_store.save_job_state(job_id, job)
    logger.info("Job {} cancelado pelo usuário", job_id)
    return {"status": "success", "message": "Sinal de interrupção enviado."}


@router.get("/jobs")
async def get_all_jobs(skip: int = 0, limit: int = 50, status: str | None = None):
    return job_store.load_all_jobs(skip=skip, limit=limit, status=status)


@router.delete("/jobs/{job_id}")
async def delete_job_endpoint(job_id: str):
    job = get_job(job_id)
    if job:
        job.is_deleted = True
        cancel_job(job_id)
    if not job_store.delete_job(job_id) and not job:
        raise HTTPException(status_code=404, detail="Job not found or could not be deleted")
    remove_job(job_id)
    logger.info("Job {} deletado", job_id)
    return {"status": "success", "message": "Job deletado com sucesso."}


@router.get("/jobs/{job_id}")
async def get_job_status(job_id: str):
    job = job_store.load_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found")
    return job


# ── Eventos (SSE) ─────────────────────────────────────────────────────────────


def _format_event(event: dict) -> dict:
    """A tela recebe os logs sem nome de evento e os demais com o tipo como nome."""
    message = {"data": json.dumps(event["data"])}
    return message if event["type"] == "log" else {"event": event["type"], **message}


def _final_events(status: str, original: str, optimized: str | None, nodes: list[dict]) -> list[dict]:
    end = {"event": "end", "data": status}
    if status != "completed":
        return [end]
    result = {"status": status, "original": original, "optimized": optimized, "nodes": nodes}
    return [{"event": "result", "data": json.dumps(result)}, end]


async def _saved_event_generator(saved: dict):
    """Os eventos finais de um job que só existe em disco."""
    for event in _final_events(
        saved.get("status", "error"), saved.get("original_skill", ""), saved.get("result", ""),
        saved.get("mcts_nodes", []),
    ):
        yield event


async def _live_event_generator(job: JobState):
    """Os eventos de um job em memória, do primeiro ainda na fila até o fim do job."""
    clock = asyncio.get_running_loop().time
    start = last_heartbeat = clock()
    while True:
        while not job.events_queue.empty():
            yield _format_event(job.events_queue.get_nowait())
        if job.status in ("completed", "error", "cancelled"):
            for event in _final_events(job.status, job.original_skill, job.result, job.mcts_nodes):
                yield event
            await asyncio.sleep(0.5)  # tempo para a tela ler o fim antes de a conexão fechar
            return

        await asyncio.sleep(_POLL_S)
        if clock() - start > MAX_JOB_DURATION_SECONDS:
            logger.warning("Job {} excedeu timeout máximo de {}s — encerrando SSE", id(job), MAX_JOB_DURATION_SECONDS)
            yield {"event": "end", "data": "timeout"}
            return
        if clock() - last_heartbeat >= _HEARTBEAT_S:
            last_heartbeat = clock()
            yield {"comment": "heartbeat"}


@router.get("/stream/{job_id}")
async def stream_progress(job_id: str):
    job = get_job(job_id)
    if job:
        logger.info("SSE stream iniciado para job {}", job_id)
        return EventSourceResponse(_live_event_generator(job))

    saved = job_store.load_job(job_id)
    if not saved:
        raise HTTPException(status_code=404, detail="Job not found")
    if saved.get("status") == "running":  # o programa fechou no meio da otimização
        saved["status"] = "error"
        orphan = JobState()
        vars(orphan).update(saved)
        job_store.save_job_state(job_id, orphan)
    return EventSourceResponse(_saved_event_generator(saved))


# ── Configuração (.env) ───────────────────────────────────────────────────────


def _read_dotenv() -> dict[str, str]:
    if not _ENV_PATH.exists():
        return {}
    values = {}
    for line in _ENV_PATH.read_text(encoding="utf-8").splitlines():
        key, separator, value = line.strip().partition("=")
        if separator and not key.startswith("#"):
            values[key.strip()] = value.strip().strip('"').strip("'")
    return values


def _write_dotenv(updates: dict[str, str]) -> None:
    """Troca as chaves pedidas e mantém as outras. Um valor vazio apaga a chave."""
    # O dotenv descarta aspas e espaços em volta: um valor só com eles está vazio.
    updates = {key: value.strip(" \"'") for key, value in updates.items()}
    for value in updates.values():
        # O que muda outra linha do .env, copia outra variável ou não cabe no ambiente do Windows.
        if not value.isprintable() or "${" in value or len(value) > 2000:
            raise ValueError("Valor inválido: use um texto curto, em uma linha só e sem o sinal ${.")
    values = {key: value for key, value in {**_read_dotenv(), **updates}.items() if value or key not in updates}
    text = "\n".join(f"{key}={value}" for key, value in values.items()) + "\n"
    loaded = dotenv_values(stream=StringIO(text))
    typed_key = updates.get("API_KEY") and loaded.get("API_KEY")
    check_address(loaded, typed_key)  # o que vale agora: a chave apagada continua no ambiente
    check_address({**updates, **loaded}, typed_key)  # o que vale quando o app reabrir
    _ENV_PATH.parent.mkdir(parents=True, exist_ok=True)
    _ENV_PATH.write_text(text, encoding="utf-8")
    load_dotenv(_ENV_PATH, override=True)


@router.get("/config", response_model=ConfigResponseDTO)
async def get_config():
    env = _read_dotenv()
    return ConfigResponseDTO(
        modelName=env.get("MODEL_NAME", ""),
        modelPrefix=env.get("MODEL_PREFIX", ""),
        apiBase=env.get("API_BASE", ""),
        hasApiKey=bool(env.get("API_KEY")),
    )


@router.post("/config")
async def save_config(body: ConfigRequestDTO):
    try:
        _write_dotenv({_ENV_KEYS[field]: value for field, value in body if value is not None})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from e
    return {"status": "ok", "message": "Configurações salvas no .env"}


# ── Juiz ──────────────────────────────────────────────────────────────────────


@router.get("/drift-status")
async def get_drift_status():
    """Retorna o relatório do Drift Gate e o número de elementos do Golden Set."""
    golden = GoldenSet()
    report = load_drift_cache()
    shown = ("spearman_composite", "offset_scale", "mean_variance", "critical_rules_violated")
    return {
        "status": "ok",
        "golden_count": len(golden.probes),
        "is_golden_empty": golden.is_empty(),
        "cached_report": {name: getattr(report, name) for name in shown} if report else None,
    }


@router.post("/compile")
@limiter.limit("2/minute")
async def compile_evaluator_endpoint(request: Request, body: CompileRequestDTO, background_tasks: BackgroundTasks):
    """Compila os agentes usando DSPy Optimizers (BootstrapFewShot, MIPROv2, GEPA) com memórias passadas."""
    background_tasks.add_task(
        compilar_avaliador, min_reward=body.minReward or 0.8, optimizer_type=body.optimizerType or "bootstrap"
    )
    return {"status": "ok", "message": f"Compilação DSPy ({body.optimizerType}) iniciada em background."}
