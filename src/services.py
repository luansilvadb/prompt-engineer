import asyncio
import logging
import threading
import time

import dspy

from src.config import setup
from src.infrastructure.events import JobEventEmitter
from src.optimizer import Optimizer
from src.state import JobState, get_job
from src.store import save_job_state, save_optimized_skill
from src.teleprompter import compilar_avaliador

logger = logging.getLogger(__name__)

HEARTBEAT_S = 30.0


def _create_emitter(job_id: str, job: JobState, loop) -> JobEventEmitter:
    """Leva os eventos da otimização à fila da tela e ao arquivo do job."""

    def send(kind: str, data: dict) -> None:
        job.last_activity_time = time.time()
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
        on_log=on_log,
        on_error=on_log,
        on_node=on_node,
        on_cost=lambda cost: send("cost", cost),
        is_cancelled=lambda: job.status == "cancelled",
    )


def _run_bg_compiler(lm) -> None:
    try:
        compilar_avaliador(lm=lm)
    except Exception as e:
        print(f"[!] Erro ao rodar compilação em background: {e}")


def _job_heartbeat(job: JobState, stop: threading.Event) -> None:
    """Marca o job como ativo durante chamadas longas ao modelo, que não geram eventos.

    Sem isso, o detector de órfãos do SSE encerraria jobs legítimos."""
    while not stop.wait(HEARTBEAT_S):
        job.last_activity_time = time.time()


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
        finished = threading.Event()
        threading.Thread(target=_job_heartbeat, args=(job, finished), daemon=True).start()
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
                threading.Thread(target=_run_bg_compiler, args=(lm,), daemon=True).start()
        except Exception as e:
            if job.status != "cancelled":
                emitter.emit_error(f"\n[!] Erro fatal durante a execução: {e}")
                job.status = "error"
                save_job_state(job_id, job)
                logger.error(
                    "Job {} falhou | duração={:.1f}s | model={} | erro={}",
                    job_id, time.time() - start, job.model_name, e,
                )
        finally:
            finished.set()

    def _finish(self, job_id: str, job: JobState, best: str, emitter: JobEventEmitter, elapsed: float) -> None:
        """Guarda o resultado. De um job cancelado, só fica a versão que mudou; de um deletado, nada."""
        changed = best.strip() != job.original_skill.strip()
        if job.status == "cancelled":
            if not job.is_deleted and best and changed:
                output_file = save_optimized_skill(best)
                job.result = best
                save_job_state(job_id, job)
                emitter.emit_log(f"\n[+] Resultado parcial preservado em '{output_file}'")
            logger.info("Job {} cancelado após {:.1f}s | model={}", job_id, elapsed, job.model_name)
            return
        if job.is_deleted:
            logger.info("Job {} descartado (marcado como deletado) após {:.1f}s", job_id, elapsed)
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
            "Job {} concluído com sucesso | duração={:.1f}s | model={} | nodes={} | result_file={}",
            job_id, elapsed, job.model_name, len(job.mcts_nodes), output_file,
        )
