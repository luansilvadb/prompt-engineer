"""Evolui a skill por ataque e defesa.

A campeã começa na original. A cada rodada, o atacante cria pedidos para quebrá-la, o inventor propõe
comportamentos novos trazidos de outras áreas, e cada ideia vira uma desafiante, que responde aos mesmos
ataques. Quem vence às cegas vira campeã e é atacada de novo. No fim, a última campeã vai à prova final.
"""

import contextvars
import json
import math
import threading
import time
import uuid
from collections.abc import Callable
from concurrent.futures import Executor, Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from src.domain.agent_interfaces import IEvolucao, IProvaPratica
from src.domain.config import MCTSConfig
from src.domain.events import JobEventEmitter
from src.evaluators.practical_proof import (
    MAX_SIZE_RATIO,
    NEUTRAL_SCORE,
    REQUESTS,
    WINS_NEEDED,
    PracticalProof,
    Verdict,
)
from src.experience_store import Experience, SqliteExperienceStore, hash_instruction
from src.utils.fresh_answers import fresh_answers
from src.utils.pause import pause

STALE_ROUNDS = 2  # rodadas seguidas sem campeã nova que encerram a busca
FAILED_ROUNDS = 3  # rodadas seguidas com falha técnica que encerram a busca
FAILED_ROUND_PAUSE_S = 30
TRIES = 2  # da mesma chamada, depois de um erro, e da mesma ideia, depois de uma recusa
RATE_LIMIT_PAUSE_S = 15
ASKED_SIZE = 0.9  # parte do limite de tamanho pedida ao autor: modelos não contam caracteres com exatidão
TOKENS_PER_CALL = 2000  # estimativa conservadora
FAILURES_KEPT = 8
EXCERPT = 1500  # caracteres de cada ataque e de cada resposta mostrados ao inventor


@dataclass(eq=False)
class Version:
    """Uma versão da skill e o que se sabe dela."""

    instruction: str
    parent: "Version | None" = None  # a campeã que ela desafiou
    idea: str = ""  # o comportamento novo, como o inventor o descreveu
    critica: str = ""
    feedback: str = ""
    score: float = NEUTRAL_SCORE  # fração dos ataques vencidos contra a campeã
    failures: list[str] = field(default_factory=list)  # onde foi mal: é por aí que será atacada
    visits: int = 1  # rodadas de que participou
    node_id: str = field(default_factory=lambda: str(uuid.uuid4()))

    @property
    def title(self) -> str:
        """O nome da ideia: o que vem antes dos dois-pontos."""
        return self.idea.split(":")[0].strip(" *#")[:80]

    @property
    def depth(self) -> int:
        return self.parent.depth + 1 if self.parent else 0


def _listing(items: list[str]) -> str:
    return "\n".join(f"- {item}" for item in items)


class Optimizer:
    def __init__(
        self,
        skill_original: str,
        config: MCTSConfig,
        emitter: JobEventEmitter,
        evolucao: IEvolucao,
        prova_pratica: IProvaPratica,
        experience_store: SqliteExperienceStore,
        regras_adicionais: str = "",
    ) -> None:
        self.skill_original = skill_original
        self.config = config
        self.experience_store = experience_store
        self.job_id = uuid.uuid4().hex[:8]
        self._evolution = evolucao
        self._wish = regras_adicionais.strip()
        self._emitter = emitter
        self._log = emitter.emit_log
        self._error = emitter.emit_error

        self._lock = threading.Lock()
        self._llm_executor = ThreadPoolExecutor(max_workers=max(8, REQUESTS * config.num_threads))
        self._proof = PracticalProof(
            prova_pratica,
            skill_original,
            submit=lambda fn, *args: self._submit(self._llm_executor, fn, *args),
            time_left=self._remaining_time,
            call_timeout=config.llm_timeout,
            wish=self._wish,
            on_call=self._count_call,
        )
        self._started = 0.0
        self._total_deadline = math.inf  # fim da busca e, depois dela, da prova final
        self._round = 0
        self._tried: list[str] = []  # cada ideia, com o resultado

        self._round_calls = 0
        self._round_latency_ms = 0.0
        self._total_calls = 0
        self._failed_calls = 0

    def optimize(self) -> str:
        """Devolve a campeã aprovada na prova final ou, sem nenhuma, a skill original."""
        cfg = self.config
        self._started = time.perf_counter()
        self._total_deadline = self._started + cfg.total_timeout_s - self._final_reserve()
        self._log(
            f"\n[+] Evoluindo a skill por ataque e defesa: até {cfg.total_timeout_s / 60:g} minutos, "
            f"com {cfg.num_threads} ideias por rodada."
        )
        original = Version(
            self.skill_original,
            critica="Rascunho Inicial",
            feedback="Skill original: ponto de comparação. A versão nova precisa responder melhor que ela.",
        )
        self._notify(original)
        try:
            self._log(f"[*] Criando os {REQUESTS} pedidos da prova final, que ninguém vê até o fim...")
            champion = self._evolve(original) if self._proof.prepare() else original
            delivered, outcome = self._prove_finalist(original, champion)
            self.experience_store.save()

            line = "=" * 55
            self._log(f"\n{line}\n                OTIMIZAÇÃO CONCLUÍDA                   \n{line}\n")
            self._log(outcome)
            self._report_technical_errors()
            return delivered.instruction
        finally:
            self._llm_executor.shutdown(wait=False)

    # ── Rodadas ───────────────────────────────────────────────────────────────

    def _evolve(self, champion: Version) -> Version:
        """Roda até o tempo acabar ou até 2 rodadas seguidas sem campeã nova. Devolve a última campeã.

        A rodada que falha não diz nada sobre a campeã: não conta como sem avanço e tem limite próprio."""
        stale = failed = 0
        while self._round < self.config.max_iterations and not self._time_is_up():
            self._round += 1
            minutes = int((time.perf_counter() - self._started) / 60)
            self._log(f"\n--- Rodada {self._round} ({minutes} de {self.config.total_timeout_s / 60:g} min) ---")
            try:
                winner = self._run_round(champion)
            except Exception as e:
                failed += 1
                if self._remaining_time(1):
                    self._error(f"[!] A rodada {self._round} falhou: {str(e) or type(e).__name__}")
                elif not self._emitter.is_cancelled():
                    self._log(f"[*] O tempo da busca acabou no meio da rodada {self._round}.")
            else:
                failed = 0
                champion, stale = (winner, 0) if winner else (champion, stale + 1)
            self._emit_cost_event()
            if 0 < failed < FAILED_ROUNDS:
                pause(FAILED_ROUND_PAUSE_S, self._remaining_time)
            if self._emitter.is_cancelled():
                self._log("\n[!] OTIMIZAÇÃO INTERROMPIDA PELO USUÁRIO.")
                break
            if stale == STALE_ROUNDS:
                self._log(f"[*] {STALE_ROUNDS} rodadas seguidas sem avanço. A busca terminou.")
                break
            if failed == FAILED_ROUNDS:
                self._error(f"[!] {FAILED_ROUNDS} rodadas seguidas falharam. A busca terminou.")
                break
        return champion

    def _run_round(self, champion: Version) -> Version | None:
        """Ataca a campeã e põe as ideias novas à prova. Devolve quem tomou o lugar dela, se alguém tomou."""
        attacks = self._ask(
            self._evolution.atacar, champion.instruction, _listing(champion.failures), self._wish, REQUESTS
        )
        answers = self._proof.face(champion.instruction, attacks)
        for i, attack in enumerate(answers, 1):
            self._log(f"    [Ataque {i}] {' '.join(attack.split())[:200]}")
        if len(answers) < WINS_NEEDED:
            raise ValueError(f"a campeã só respondeu a {len(answers)} de {REQUESTS} ataques.")

        shown = [
            f"Pedido: {attack[:EXCERPT]}\nResposta da skill: {answer[:EXCERPT]}" for attack, answer in answers.items()
        ]
        ideas = self._ask(
            self._evolution.inventar,
            champion.instruction,
            "\n\n".join(filter(None, [_listing(champion.failures), *shown])),
            self._wish,
            _listing(self._tried),
            self.config.num_threads,
        )
        ideas = [idea.strip() for idea in ideas if isinstance(idea, str) and idea.strip()][: self.config.num_threads]
        if not ideas:
            raise ValueError("o inventor não trouxe nenhuma ideia.")
        with ThreadPoolExecutor(max_workers=len(ideas)) as pool:
            futures = [self._submit(pool, self._challenge, champion, idea, answers) for idea in ideas]
            results = [result for future in futures if (result := future.result())]
        if all(verdict.undecided for _, verdict in results):
            raise ValueError("nenhuma ideia pôde ser testada até o fim.")

        self._tried += [f"{challenger.idea}\n  Resultado: {verdict.note}" for challenger, verdict in results]
        champion.visits += 1
        winners = [challenger for challenger, verdict in results if verdict.approved]
        winner = max(winners, key=lambda version: (version.score, -len(version.instruction)), default=None)
        if winner:
            self._crown(winner)
        else:  # a campeã fica, e o que os duelos mostraram dela orienta o próximo ataque
            duels = sorted((duel for _, verdict in results for duel in verdict.duels), key=lambda duel: not duel.won)
            found = [duel.weakness(of_new=False) for duel in duels]
            champion.failures = list(dict.fromkeys(filter(None, [*found, *champion.failures])))[:FAILURES_KEPT]
        self._notify(champion)
        return winner

    def _challenge(self, champion: Version, idea: str, answers: dict[str, str]) -> tuple[Version, Verdict] | None:
        """Transforma a ideia em uma desafiante e a leva ao duelo. Barrada antes dele, tem mais uma chance."""
        challenger = Version("", parent=champion, idea=idea)
        limit, refusal = int(ASKED_SIZE * MAX_SIZE_RATIO * len(self.skill_original.strip())), ""
        try:
            for _ in range(TRIES):
                new = self._ask(
                    self._evolution.aplicar,
                    self.skill_original,
                    champion.instruction,
                    idea,
                    self._wish,
                    limit,
                    refusal,
                )
                verdict = self._proof.judge(new.instrucao, answers)
                result = "VENCEU" if verdict.approved else "NÃO PASSOU"
                self._log(f"    [Desafiante] {challenger.title}: {result}. {verdict.note}")
                if not verdict.barred:
                    break
                refusal = verdict.note
        except Exception as e:
            self._error(f"    [!] {challenger.title}: a ideia não foi testada. {str(e) or type(e).__name__}")
            return None
        challenger.instruction = new.instrucao
        challenger.critica = f"{idea}\n\n{new.critica}"
        challenger.feedback = verdict.note
        challenger.score = verdict.score
        challenger.failures = list(filter(None, (duel.weakness(of_new=True) for duel in verdict.duels)))
        if not verdict.barred:
            self._notify(challenger)
        return challenger, verdict

    def _crown(self, winner: Version) -> None:
        self._log(f"[+] Nova campeã: {winner.title}.")
        experience = Experience(
            skill_hash=hash_instruction(self.skill_original),
            mutation_strategy=winner.title,
            delta_reward=winner.score - NEUTRAL_SCORE,
            absolute_reward=winner.score,
            feedback=winner.feedback[:500],
            parent_instruction_hash=hash_instruction(winner.parent.instruction),
            instruction=winner.instruction,
            parent_instruction=winner.parent.instruction,
        )
        try:
            self.experience_store.add(experience)
            self._save_checkpoint(winner)
        except Exception as e:  # sem a cópia em arquivo, ela continua campeã
            self._error(f"    [!] Não consegui gravar a nova campeã em arquivo: {e}")

    def _save_checkpoint(self, champion: Version) -> None:
        """Grava em arquivo a campeã atual, para não se perder se o programa fechar."""
        data = {
            "instruction": champion.instruction,
            "score": champion.score,
            "strategy": champion.title,
            "depth": champion.depth,
            "timestamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S"),
        }
        folder = Path("outputs", "strategies")
        folder.mkdir(parents=True, exist_ok=True)
        Path(folder, f"checkpoint_{self.job_id}.json").write_text(
            json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    # ── Prova final ───────────────────────────────────────────────────────────

    def _prove_finalist(self, original: Version, champion: Version) -> tuple[Version, str]:
        """(a versão a entregar, o veredito para o usuário). Só a última campeã faz a prova.

        Se ela não passar, nenhuma outra é tentada: cada nova tentativa daria mais uma chance à sorte."""
        cancelled = self._emitter.is_cancelled()
        if champion is original or cancelled:
            minutes = self.config.total_timeout_s / 60 if self._time_is_up() else None
            return original, self._original_kept(self._proof.why_none_won(minutes=minutes, cancelled=cancelled))
        self._log(f"\n[*] Prova final: a última campeã e a original respondem a {REQUESTS} pedidos que ninguém viu...")
        self._open_final_time()
        verdict = self._proof.confirm(champion.instruction)
        self._round += 1
        self._emit_cost_event()
        self._log(f"    [Prova Final] {'APROVADA' if verdict.approved else 'RECUSADA'}: {verdict.note}")
        champion.feedback = f"{champion.feedback}\nProva final: {verdict.note}"
        self._notify(champion, delivered=verdict.approved)
        if verdict.approved:
            return champion, f"[+] Nova versão aprovada: {verdict.note.splitlines()[0]}"
        if self._emitter.is_cancelled():
            return original, self._original_kept(self._proof.why_none_won(cancelled=True))
        return original, self._original_kept(verdict.note.splitlines()[0])

    @staticmethod
    def _original_kept(why: str) -> str:
        return f"[*] A skill original foi mantida: {why}"

    def _final_reserve(self) -> float:
        """Segundos do teto total guardados para a prova final: uma rodada de respostas e uma de comparações."""
        return min(2 * self.config.llm_timeout, self.config.total_timeout_s / 4)

    def _open_final_time(self) -> None:
        """Libera o tempo guardado e um pool novo, para chamadas presas na busca não ocuparem as vagas da prova final."""
        self._total_deadline += self._final_reserve()
        self._llm_executor.shutdown(wait=False, cancel_futures=True)
        self._llm_executor = ThreadPoolExecutor(max_workers=2 * REQUESTS)

    # ── Chamadas ao modelo, custo e tempo ─────────────────────────────────────

    @staticmethod
    def _submit(executor: Executor, fn: Callable, *args: Any) -> Future:
        """Agenda ``fn`` com o contexto de quem chama. Sem ele, a thread do pool usaria o modelo global do
        DSPy (o do primeiro job) em vez do modelo deste job."""
        return executor.submit(contextvars.copy_context().run, fn, *args)

    def _ask(self, fn: Callable, *args: Any) -> Any:
        """A resposta de ``fn``, nunca tirada do cache. Depois de um erro, tenta mais uma vez."""
        for attempt in range(1, TRIES + 1):
            timeout_s = self._remaining_time(self.config.llm_timeout)
            if timeout_s <= 0:
                raise TimeoutError("o tempo acabou")
            start = time.perf_counter()
            try:
                with fresh_answers():
                    answer = self._submit(self._llm_executor, fn, *args).result(timeout=timeout_s)
            except Exception as e:
                self._count_call(True)
                why = f"o modelo não respondeu em {timeout_s:.0f} s" if isinstance(e, TimeoutError) else str(e)
                if attempt == TRIES:
                    raise RuntimeError(why) from e
                self._error(f"    [!] Erro técnico ({attempt}/{TRIES}): {why}")
                if "RateLimit" in why or "429" in why:
                    pause(RATE_LIMIT_PAUSE_S, self._remaining_time)
            else:
                self._count_call(False, (time.perf_counter() - start) * 1000)
                return answer

    def _remaining_time(self, cap: float) -> float:
        """Segundos até o fim da busca ou da prova final, limitados a ``cap``. Zero se o usuário cancelou."""
        if self._emitter.is_cancelled():
            return 0.0
        return max(0.0, min(cap, self._total_deadline - time.perf_counter()))

    def _time_is_up(self) -> bool:
        """O que resta para a busca não dá para mais uma rodada."""
        enough = min(self.config.llm_timeout, self.config.total_timeout_s / 10)
        return self._total_deadline - time.perf_counter() < enough

    def _count_call(self, failed: bool, latency_ms: float = 0.0) -> None:
        with self._lock:
            self._round_calls += 1
            self._round_latency_ms += latency_ms
            self._total_calls += 1
            self._failed_calls += failed

    def _emit_cost_event(self) -> None:
        with self._lock:
            calls, latency = self._round_calls, self._round_latency_ms
            self._round_calls, self._round_latency_ms = 0, 0.0
        self._emitter.emit_cost(
            {
                "iteration": self._round,
                "llm_calls": calls,
                "estimated_tokens": calls * TOKENS_PER_CALL,
                "job_id": self.job_id,
                "latency_ms": latency,
            }
        )

    # ── Tela e relatório ──────────────────────────────────────────────────────

    def _notify(self, version: Version, *, delivered: bool = False) -> None:
        """Só a versão aprovada na prova final passa da original na tela: vencer todos os ataques é metade do caminho."""
        score = NEUTRAL_SCORE if version.parent is None else version.score * NEUTRAL_SCORE / 2
        try:
            self._emitter.emit_node(
                {
                    "id": version.node_id,
                    "parent_id": version.parent.node_id if version.parent else None,
                    "instruction": version.instruction,
                    "feedback": version.feedback,
                    "critica": version.critica,
                    "q_value": version.score,
                    "visits": version.visits,
                    "score": 1.0 if delivered else score,
                    "mutation_strategy": version.title,
                    "depth": version.depth,
                    "job_id": self.job_id,
                }
            )
        except Exception as e:
            self._error(f"[!] Erro ao mostrar uma versão na tela: {e}")

    def _report_technical_errors(self) -> None:
        """Conta as chamadas que falharam, para não confundir erro de infraestrutura com versão ruim."""
        failed, total = self._failed_calls, self._total_calls
        if not failed:
            self._log(f"[*] Nenhum erro técnico nas {total} chamadas ao modelo.")
            return
        self._error(
            f"\n[!] ATENÇÃO: {failed} de {total} chamadas ao modelo ({failed / total:.0%}) falharam por erro técnico, "
            "e não por versão ruim.\n"
            "    Causas comuns: modelo mal configurado, limite de uso ou resposta fora do formato pedido."
        )
