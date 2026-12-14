import asyncio
import logging
import threading
import time

import dspy

from src.config import setup
from src.domain.events import JobEventEmitter
from src.optimizer import Optimizer
from src.state import JobState, get_job
from src.store import save_job_state, save_optimized_skill
from src.teleprompter import compilar_avaliador

logger = logging.getLogger(__name__)


def _create_emitter(job_id: str, job: JobState, loop) -> JobEventEmitter:
    """Leva os eventos da otimização à fila da tela e ao arquivo do job."""

    def send(kind: str, data: dict) -> None:
        asyncio.run_coroutine_threadsafe(job.events_queue.put({"type": kind, "data": data}), loop)

    def on_log(text: str) -> None:
        job.logs.append(text)
        send("log", {"text": text})
        save_job_state(job_id, job)

    def on_node(node: dict) -> None:
        index = next((i for i, existing in enumerate(job.mcts_nodes) if existing["id"] == node["id"]), None)
        if index is None:
            job.mcts_nodes.append(node)
        else:
            job.mcts_nodes[index] = node
        send("node", node)
        save_job_state(job_id, job)

    return JobEventEmitter(
        emit_log=on_log,
        emit_error=on_log,
        emit_node=on_node,
        emit_cost=lambda cost: send("cost", cost),
        is_cancelled=lambda: job.status == "cancelled",
    )


def _run_bg_compiler() -> None:
    try:
        compilar_avaliador()
    except Exception as e:
        print(f"[!] Erro ao rodar compilação em background: {e}")


class OptimizationService:
    def __init__(self, optimizer_parts: dict) -> None:
        self._optimizer_parts = optimizer_parts

    def execute(self, job_id: str, loop) -> None:
        job = get_job(job_id)
        if job.status == "cancelled":
            return
        job.status = "running"
        save_job_state(job_id, job)

        start = time.time()
        emitter = _create_emitter(job_id, job, loop)
        try:
            emitter.emit_log("[*] Configurando o provedor e modelo de IA...")
            lm = setup(
                model_name=job.model_name, model_prefix=job.model_prefix, api_base=job.api_base, api_key=job.api_key
            )
            optimizer = Optimizer(
                skill_original=job.original_skill,
                emitter=emitter,
                regras_adicionais=job.regras_adicionais,
                **self._optimizer_parts,
            )
            with dspy.context(lm=lm):
                best = optimizer.optimize()
            self._finish(job_id, job, best, emitter, time.time() - start)
            if job.status == "completed":
                threading.Thread(target=_run_bg_compiler, daemon=True).start()
        except Exception as e:
            if job.status != "cancelled":
                emitter.emit_error(f"\n[!] Erro fatal durante a execução: {e}")
                job.status = "error"
                save_job_state(job_id, job)
                logger.error(
                    "Job %s falhou | duração=%.1fs | model=%s | erro=%s",
                    job_id, time.time() - start, job.model_name, e,
                )

    def _finish(self, job_id: str, job: JobState, best: str, emitter: JobEventEmitter, elapsed: float) -> None:
        """Guarda o resultado. De um job cancelado, só fica a versão que mudou; de um deletado, nada."""
        changed = best.strip() != job.original_skill.strip()
        if job.status == "cancelled":
            if not job.is_deleted and best and changed:
                output_file = save_optimized_skill(best)
                job.result = best
                save_job_state(job_id, job)
                emitter.emit_log(f"\n[+] Resultado parcial preservado em '{output_file}'")
            logger.info("Job %s cancelado após %.1fs | model=%s", job_id, elapsed, job.model_name)
            return
        if job.is_deleted:
            logger.info("Job %s descartado (marcado como deletado) após %.1fs", job_id, elapsed)
            return

        output_file = save_optimized_skill(best)
        job.result = best
        job.status = "completed"
        save_job_state(job_id, job)
        if changed:
            emitter.emit_log(f"\n[+] Skill otimizada preservada no histórico em '{output_file}'")
        else:
            emitter.emit_log(f"\n[*] A skill original foi mantida. Cópia no histórico: '{output_file}'")
        logger.info(
            "Job %s concluído com sucesso | duração=%.1fs | model=%s | nodes=%s | result_file=%s",
            job_id, elapsed, job.model_name, len(job.mcts_nodes), output_file,
        )
