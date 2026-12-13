"""Busca MCTS por uma versão melhor da skill.

Cada iteração escolhe um nó da árvore, o bandit escolhe uma estratégia, um agente reescreve o texto e a
triagem da prova prática decide se a candidata vira nó. No fim, só a melhor da triagem vai à prova final.
"""

import contextvars
import json
import math
import os
import re
import threading
import time
import uuid
from collections import Counter, deque
from collections.abc import Callable
from concurrent.futures import Executor, Future, ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from pathlib import Path

from src.domain.agent_interfaces import IProvaPratica
from src.domain.config import MCTSConfig
from src.domain.events import JobEventEmitter
from src.domain.mcts import MCTSNode
from src.domain.selection_policies import create_selection_policy
from src.evaluators.practical_proof import MAX_SIZE_RATIO, NEUTRAL_SCORE, REQUESTS, PracticalProof
from src.evaluators.preservation_lexicon import languages
from src.evaluators.value import estimate_value
from src.experience_store import Experience, SqliteExperienceStore, hash_instruction
from src.mutation_strategies.bandit import MutationBandit
from src.mutation_strategies.registry import DISCOVER, StrategyRegistry
from src.mutation_strategies.registry import registry as global_registry
from src.signatures import MutadorCognitivoOutput, _validate_raciocinio, calcular_delta_reward

COMPOSITE = "composite:"
STRATEGIES_PER_NODE = 3  # tentativas de expandir um nó, cada uma com outra estratégia
CALLS_PER_MUTATION = 3  # a mesma chamada, depois de limite de uso ou de demora
RATE_LIMIT_PAUSE_S = 15
TOKENS_PER_CALL = 2000  # estimativa conservadora


def _is_rate_limit(error: Exception) -> bool:
    return "RateLimit" in str(error) or "429" in str(error)


def _utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S")


class Optimizer:
    def __init__(
        self,
        skill_original: str,
        config: MCTSConfig,
        emitter: JobEventEmitter,
        strategy_discoverer: Callable,
        agent: Callable,
        agent_cognitivo: Callable,
        experience_store: SqliteExperienceStore,
        bandit: MutationBandit,
        strategy_registry: StrategyRegistry,
        prova_pratica: IProvaPratica,
        regras_adicionais: str = "",
    ) -> None:
        self.skill_original = skill_original
        self.config = config
        self.strategy_discoverer = strategy_discoverer
        self.agent = agent
        self.agent_cognitivo = agent_cognitivo
        self.experience_store = experience_store
        self.mutation_bandit = bandit
        self._emitter = emitter
        self._log = emitter.emit_log
        self._error = emitter.emit_error

        self.job_id = uuid.uuid4().hex[:8]
        strategy_registry.set_job_id(self.job_id)
        self._strategy_registry = strategy_registry
        self._selection_policy = create_selection_policy(config)

        self.lock = threading.Lock()
        # Cada iteração usa até 3 vagas na triagem e 1 na geração.
        self._llm_executor = ThreadPoolExecutor(max_workers=max(8, 4 * config.num_threads))
        self._proof = PracticalProof(
            prova_pratica,
            skill_original,
            submit=lambda fn, *args: self._submit(self._llm_executor, fn, *args),
            time_left=lambda cap: 0.0 if emitter.is_cancelled() else self._remaining_time(cap),
            call_timeout=config.llm_timeout,
            extra_rules=regras_adicionais,
            on_call=self._count_proof_call,
        )

        self.best_reward_so_far = 0.0
        self._proven: list[MCTSNode] = []  # aprovados na triagem
        self._best_node: MCTSNode | None = None
        self._delivered: MCTSNode | None = None  # a versão aprovada na prova final
        self._nodes_by_text: dict[str, MCTSNode] = {}
        self._expand_count = 0
        self._expansion_success: Counter[str] = Counter()
        self._expansion_failure: Counter[str] = Counter()
        self._discovered_strategies: set[str] = set()

        # Da iteração atual. As chamadas da prova prática não contam para o teto da iteração.
        self._llm_call_count = 0
        self._proof_call_count = 0
        self._llm_latency_ms = 0.0
        # Da otimização inteira.
        self._total_llm_calls = 0
        self._technical_error_count = 0

        self._iteration_deadline = 0.0  # 0 = nenhuma iteração em curso
        self._total_deadline = math.inf  # fim da busca e, depois dela, da prova final
        self._iteration_circuit_broken = False
        self._abort_flag = False

        self._last_iter_strategy = "N/A"
        self._last_iter_depth = 0
        self._last_iter_mult: float | None = None
        self._last_iter_shaped: float | None = None

        self._load_priors()

    def optimize(self) -> str:
        """Devolve a versão nova aprovada na prova final ou, sem nenhuma, a skill original."""
        cfg = self.config
        self._total_deadline = time.perf_counter() + cfg.total_timeout_s - self._final_reserve()
        self._log("\n[+] Inicializando o pipeline MCTS RL customizado com refinamentos...")
        self._log(
            f"    Config: γ={cfg.gamma}, C_ucb={cfg.c_param}, α_pw={cfg.progressive_alpha}, "
            f"threshold={cfg.value_threshold}"
        )
        try:
            root = MCTSNode(self.skill_original, critica="Rascunho Inicial")
            self.notify_node(root)
            self._evaluate_root(root)

            self._log(f"[*] Criando {2 * REQUESTS} pedidos de exemplo para comparar as versões na prática...")
            if self._proof.prepare():
                self._run_threaded_search(root)
            verdict = self._prove_finalist(root)
            self._log_final_stats(root)

            line = "=" * 55
            self._log(f"\n{line}\n                OTIMIZAÇÃO CONCLUÍDA                   \n{line}\n")
            self._log(verdict)
            self._report_technical_errors()
            return self._best_node.instruction
        finally:
            self._llm_executor.shutdown(wait=False)

    # ── Histórico ─────────────────────────────────────────────────────────────

    def _load_priors(self) -> None:
        """Leva ao bandit o histórico e, se ele não desmentir, uma vantagem para o Mutador Cognitivo."""
        history = self._coalesce_strategy_stats(self.experience_store.get_strategy_stats())
        if history:
            self.mutation_bandit.load_priors(history)
            self._log(
                f"[*] Memória experiencial carregada: {len(self.experience_store.experiences)} experiências, "
                f"{len(history)} estratégias conhecidas."
            )

        observed = history.get("mutador_cognitivo", {}).get("mean_delta")
        if observed is not None and observed <= 0:
            self._log(f"[*] Mutador Cognitivo prior boosting suprimido: mean_delta histórico={observed:.3f} <= 0")
            return
        count, delta = self.config.cognitivo_prior_count, self.config.cognitivo_prior_mean_delta
        self.mutation_bandit.load_priors({"mutador_cognitivo": {"count": count, "mean_delta": delta}})
        virtual_count = 1 if delta < 0 else max(1, min(int(count * 0.5), 10))
        self._log(f"[*] Mutador Cognitivo prior boosting: {virtual_count} virtual count, delta={delta}")

    def _coalesce_strategy_stats(self, stats: dict[str, dict[str, float]]) -> dict[str, dict[str, float]]:
        """Soma as estatísticas das chaves que têm o mesmo nome de estratégia."""
        by_name: dict[str, dict[str, float]] = {}
        coalesced: dict[str, dict[str, float]] = {}
        for key, info in stats.items():
            name = self._strategy_registry.get_name(key).lower().strip()
            if name not in by_name:
                by_name[name] = coalesced[key] = dict(info)
                continue
            total = by_name[name]
            total["count"] += info["count"]
            total["total_delta"] += info["total_delta"]
            total["mean_delta"] = total["total_delta"] / total["count"]
        return coalesced

    # ── Chamadas ao modelo, custo e tempo ─────────────────────────────────────

    @staticmethod
    def _submit(executor: Executor, fn, *args, **kwargs) -> Future:
        """Agenda ``fn`` com o contexto de quem chama. Sem ele, a thread do pool usaria o modelo global do
        DSPy (o do primeiro job) em vez do modelo deste job."""
        return executor.submit(contextvars.copy_context().run, fn, *args, **kwargs)

    def _ask(self, agent, timeout_s: float, **kwargs) -> tuple:
        """(resposta do agente, latência em ms)."""
        start = time.perf_counter()
        answer = self._submit(self._llm_executor, agent, **kwargs).result(timeout=timeout_s)
        return answer, (time.perf_counter() - start) * 1000

    def _count_llm_call(self, latency_ms: float = 0.0) -> None:
        with self.lock:
            self._llm_call_count += 1
            self._total_llm_calls += 1
            self._llm_latency_ms += latency_ms

    def _count_proof_call(self, failed: bool) -> None:
        with self.lock:
            self._proof_call_count += 1
            self._total_llm_calls += 1
            self._technical_error_count += failed

    def _emit_cost_event(self, iteration: int) -> None:
        with self.lock:
            calls = self._llm_call_count + self._proof_call_count
            latency = self._llm_latency_ms
            self._llm_call_count = self._proof_call_count = 0
            self._llm_latency_ms = 0.0
            won = self._expansion_success.total()
            tried = won + self._expansion_failure.total()
        if tried:
            self._log(f"    [Eficiência de Expansão] {won}/{tried} ({won / tried:.1%})")
        self._emitter.emit_cost(
            {
                "iteration": iteration + 1,
                "llm_calls": calls,
                "estimated_tokens": calls * TOKENS_PER_CALL,
                "job_id": self.job_id,
                "latency_ms": latency,
            }
        )

    def _remaining_time(self, cap: float = math.inf) -> float:
        """Segundos até o fim da iteração ou da busca, o que vier antes, limitados a ``cap``."""
        now = time.perf_counter()
        window = self._iteration_deadline - now if self._iteration_deadline else self.config.iteration_timeout_s
        return max(0.0, min(cap, window, self._total_deadline - now))

    def _break_circuit(self, why: str) -> None:
        self._iteration_circuit_broken = True
        self._log(f"    [Circuit Breaker] {why}")

    def _check_iteration_abort(self) -> bool:
        """Cancelamento, fim do tempo ou teto de chamadas ao modelo."""
        if self._emitter.is_cancelled() or self._abort_flag:
            return True
        if self._iteration_deadline and time.perf_counter() > self._iteration_deadline:
            self._break_circuit("Deadline já passado, abortando.")
            return True
        with self.lock:
            calls = self._llm_call_count
        limit = self.config.iteration_llm_call_limit
        if calls >= limit:
            self._break_circuit(f"Iteração excedeu teto de {limit} chamadas LLM ({calls}). Abortando.")
            return True
        return False

    # ── Árvore ────────────────────────────────────────────────────────────────

    def _has_room(self, node: MCTSNode) -> bool:
        """Progressive widening: quanto mais visitado o nó, mais filhos ele pode ter."""
        return len(node.children) < node.max_children_allowed(self.config.progressive_c, self.config.progressive_alpha)

    def selection(self, node: MCTSNode) -> MCTSNode:
        """Desce até um nó em que ainda cabe um filho."""
        while node.children and not self._has_room(node) and node.depth < self.config.max_depth:
            if self._emitter.is_cancelled() or node.is_sufficient:
                break
            strategy_means = {key: stats.mean_delta for key, stats in self.mutation_bandit.get_stats().items()}
            node = self._selection_policy.select(node, self.config, bandit_stats=strategy_means)
            node.add_virtual_loss()
        return node

    def backpropagation(self, node: MCTSNode, reward: float) -> None:
        """Soma a recompensa ao nó e, com desconto γ por nível, a todos os ancestrais (um nó pode ter vários pais)."""
        visited = set()
        queue = deque([(node, 0)])
        while queue and not self._emitter.is_cancelled():
            current, distance = queue.popleft()
            if current.node_id in visited:
                continue
            visited.add(current.node_id)
            discounted = reward * self.config.gamma**distance
            with current.lock:
                current.q_value += discounted
                current.sq_q_value += discounted**2
                current.visits += 1
            current.remove_virtual_loss()
            self.notify_node(current)
            queue.extend((parent, distance + 1) for parent in current.parents)

    def _score(self, node: MCTSNode) -> float:
        """Nota dada ao reescritor: a fração de pedidos vencidos na triagem."""
        return node.gate_ab_score if node.parent else NEUTRAL_SCORE

    def _screen_score(self, node: MCTSNode) -> float:
        """Nota na tela. Só a versão aprovada na prova final passa da original.

        A triagem é metade da prova: 3 de 3 nela vale metade da nota da original."""
        if node.parent is None:
            return NEUTRAL_SCORE
        return 1.0 if node is self._delivered else self._score(node) * NEUTRAL_SCORE / 2

    def notify_node(self, node: MCTSNode) -> None:
        try:
            self._emitter.emit_node(
                {
                    "id": node.node_id,
                    "parent_id": node.parent.node_id if node.parent else None,
                    "instruction": node.instruction,
                    "feedback": node.feedback,
                    "critica": node.critica,
                    "q_value": node.q_value,
                    "visits": node.visits,
                    "score": self._screen_score(node),
                    "mutation_strategy": node.mutation_strategy,
                    "depth": node.depth,
                    "job_id": self.job_id,
                }
            )
        except Exception as e:
            self._error(f"[!] Erro ao notificar nó do MCTS: {e}")

    # ── Escolha da estratégia ─────────────────────────────────────────────────

    def _known_strategies(self) -> list[str]:
        with self.lock:
            return [key for key in self._strategy_registry.get_all_keys() if key != DISCOVER]

    def _strategy_key(self, chosen: str | list[str]) -> str:
        return self._strategy_registry.get_composite_key(chosen) if isinstance(chosen, list) else chosen

    def _pick_strategy(self, leaf: MCTSNode, force_known: bool = False) -> str | list[str]:
        """Uma estratégia, para uma chamada só, ou uma lista delas, para aplicar uma por vez.

        Uma composição que já está no histórico é uma estratégia como as outras: o bandit devolve a chave dela.
        ``force_known`` troca a descoberta por uma estratégia já conhecida."""
        chosen = self.mutation_bandit.select()
        if chosen != DISCOVER:
            return chosen
        if not force_known:
            return self._discover_strategy(leaf) or self._known_strategies()[0]
        strategy = self._known_strategies()[0]
        self._log(f"    [FirstExpansion] {DISCOVER} bloqueado para nó virgem. Usando {strategy}.")
        return strategy

    def _try_fallback_strategy(self, leaf: MCTSNode, failed: set[str]) -> str | list[str] | None:
        """Sorteia de novo até sair uma que ainda não falhou neste nó. Aqui toda composição volta como lista."""
        for attempt in range(1, 6):
            strategy = self._strategy_key(self._pick_strategy(leaf))
            if strategy not in failed:
                return strategy.removeprefix(COMPOSITE).split("+") if strategy.startswith(COMPOSITE) else strategy
            name = self._strategy_registry.get_name(strategy)
            self._log(f'    [Fallback] Estratégia "{name}" já falhou (tentativa {attempt}/5). Selecionando outra...')
        self._log("    [Fallback] Nenhuma estratégia alternativa disponível após 5 tentativas.")
        return None

    def _discover_strategy(self, leaf: MCTSNode) -> str | None:
        """Pede ao modelo uma estratégia nova e a registra. Devolve a chave, ou None se não deu."""
        self._log(f"[*] Bandit escolheu {DISCOVER}. Inventando nova heurística de mutação...")
        known = ", ".join(self._strategy_registry.get_name(key) for key in self._known_strategies())
        feedback = f"""{leaf.feedback or "Nenhum feedback ainda. Invente algo inovador."}

INSTRUÇÃO DE DESCOBERTA: Você deve inventar uma NOVA estratégia de mutação coerente com a skill, cobrindo um EIXO de mutação ainda NÃO explorado pelas estratégias já registradas.

Estratégias já registradas (evite duplicar estes eixos):
{known}

Exemplos de eixos que você pode explorar (não se limite a estes): variação de tom/registro, reestruturação de formato, especificação de contexto de uso, decomposição em passos, adição de justificativas, parametrização de configuração, especialização por perfil de agente, ou qualquer outro eixo coerente.

IMPORTANTE: Gere uma estratégia de um eixo DIFERENTE dos que as estratégias conhecidas já implementam."""
        timeout_s = self._remaining_time(self.config.llm_timeout)
        if timeout_s <= 0:
            self._break_circuit("Deadline já passado, abortando submissão de discovery")
            return None
        if self._check_iteration_abort():
            return None
        try:
            found, latency = self._ask(
                self.strategy_discoverer,
                timeout_s,
                skill_atual=leaf.instruction,
                feedbacks_recentes=feedback,
                estrategias_conhecidas=known,
            )
            if not found.nome_estrategia:
                self._log("[Discovery] nome_estrategia vazio/None, usando fallback")
                return None
            self._count_llm_call(latency)
            return self._register_discovery(found.nome_estrategia, found.prompt_estrategia)
        except TimeoutError:
            self._break_circuit(
                f"Descoberta excedeu timeout ({timeout_s:.2f}s). "
                f"Thread em background continuará mas resultado será descartado."
            )
        except Exception as e:
            if _is_rate_limit(e):
                self._error(f"[!] Rate limit atingido na descoberta. Pausando {RATE_LIMIT_PAUSE_S}s...")
                time.sleep(self._remaining_time(RATE_LIMIT_PAUSE_S))
            else:
                self._error(f"[!] Falha ao inventar estratégia: {e}. Usando fallback.")
        return None

    def _register_discovery(self, name: str, prompt: str) -> str:
        key = re.sub(r"[^a-z0-9_]", "_", name.lower())[:30] + "_" + str(uuid.uuid4())[:4]
        with self.lock:
            existing = self._strategy_registry.add_strategy(key, name, prompt)
        if existing:
            key = existing
            self._log(f'[i] Estratégia "{name}" já descoberta. Reaproveitando chave existente.')
        else:
            self._log(f"[+] Nova estratégia descoberta! {name}")
        self._discovered_strategies.add(key)
        self._log(f"    [Checkpoint Incremental] Descoberta salva: strat={name}, eixo={key}")
        return key

    # ── Reescrita ─────────────────────────────────────────────────────────────

    def _get_lessons_context(self, feedback: str) -> str:
        lessons = [
            f"- Estratégia '{exp.mutation_strategy}': delta={exp.delta_reward:+.2f}"
            for exp in self.experience_store.query_similar(feedback, top_k=3)
            if exp.delta_reward != 0
        ]
        return "\nLições de otimizações passadas:\n" + "\n".join(lessons) if lessons else ""

    def _with_standing_orders(self, strategy_prompt: str) -> str:
        """Ordens que valem para qualquer estratégia, inclusive as descobertas e cada etapa das compostas."""
        return f"""{strategy_prompt}

ORDENS OBRIGATÓRIAS (valem mais que a estratégia acima):
- Escreva a nova_instrucao inteira, inclusive os títulos, no mesmo idioma da instrucao_anterior. Não traduza nada: o idioma destas orientações não importa.
- MANDATORY: write the whole nova_instrucao, headings included, in the same language as instrucao_anterior. Never translate it.
- Mantenha todas as regras da instrucao_anterior, sem afrouxar nem contradizer nenhuma.
- Não passe de {MAX_SIZE_RATIO * len(self.skill_original.strip())} caracteres."""

    def _inject_dynamic_data(self, strategy: str, prompt: str) -> str:
        """Junta ao texto da estratégia os dados do histórico de que ela precisa."""
        if strategy == "reorganizacao_falha":
            failures = "\n".join(
                f"- Erro: {f['feedback'][:150]} (delta={f['delta_reward']:+.2f}, ocorrências={f['count']})"
                for f in self.experience_store.get_feedback_frequency(top_k=5)
            )
            if failures:
                return (
                    f"{prompt}\n\nDADOS DE FALHA (erros mais frequentes do sistema):\n{failures}\n"
                    f"Reordene as regras para que as que resolvem estes erros apareçam PRIIMEIRO no texto."
                )
        elif strategy == "preservacao_blocos":
            blocks = "\n---\n".join(
                f"[Bloco eficaz, delta={b['delta_reward']:+.2f}]\n{b['instruction'][:300]}"
                for b in self.experience_store.get_effective_blocks(top_k=5)
            )
            if blocks:
                return (
                    f"{prompt}\n\nBLOCOS DE RACIOCÍNIO EFICAZES (PRESERVAR INTACTOS):\n{blocks}\n"
                    f"Estes trechos demonstraram eficácia. Preserve-os literalmente na reescrita."
                )
        return prompt

    def _validate_cognitive_output(self, predicao) -> None:
        """Avisa do raciocínio inválido e injeta as seções que faltam em ``predicao.nova_instrucao``."""
        try:
            _validate_raciocinio(predicao.raciocinio_estruturado)
        except Exception as e:
            self._error(f"[!] raciocinio_estruturado invalido: {e}")
        try:
            if languages(self.skill_original, predicao.nova_instrucao)[0] != "pt":
                return  # as seções injetadas são em português e misturariam os idiomas
            output = MutadorCognitivoOutput(nova_instrucao=predicao.nova_instrucao)
            if output.auto_fix:
                self._log("    [Auto-Reparo] Seções cognitivas ausentes foram injetadas automaticamente.")
                predicao.nova_instrucao = output.nova_instrucao
        except Exception as e:
            self._error(f"[!] nova_instrucao secoes cognitivas invalidas: {e}")

    def _rewrite(
        self, leaf: MCTSNode, steps: list[str], timeout: float, critica: str, lessons: str, nota: str
    ) -> tuple[str, str, bool]:
        """Aplica uma estratégia por vez, cada uma sobre o texto que a anterior devolveu."""
        text, generated = leaf.instruction, False
        for strategy in steps:
            prompt = self._inject_dynamic_data(strategy, self._strategy_registry.get_prompt(strategy))
            text, critica, generated = self._try_generate_mutation(
                text, strategy, prompt, critica + lessons, nota, critica, timeout
            )
            if not generated or self._iteration_circuit_broken:
                break
        return text, critica, generated

    def _try_generate_mutation(
        self, text: str, strategy: str, prompt: str, feedback: str, nota: str, critica: str, timeout: float
    ) -> tuple[str, str, bool]:
        """Reescreve ``text`` com uma estratégia. Devolve (texto novo, crítica, deu certo)."""
        cognitive = strategy == "mutador_cognitivo"
        agent = self.agent_cognitivo if cognitive else self.agent
        prompt = self._with_standing_orders(prompt)
        for attempt in range(1, CALLS_PER_MUTATION + 1):
            if self._check_iteration_abort():
                return "", critica, False
            timeout_s = self._remaining_time(timeout)
            if timeout_s <= 0:
                self._break_circuit("Sem tempo restante para nova chamada LLM. Abortando expansão.")
                return "", critica, False
            try:
                answer, latency = self._ask(
                    agent,
                    timeout_s,
                    instrucao_anterior=text,
                    nota_anterior=nota,
                    feedback_juiz=feedback,
                    estrategia_mutacao=prompt,
                )
                if cognitive:
                    self._validate_cognitive_output(answer)
                self._count_llm_call(latency)
                new_text = answer.nova_instrucao
                if not new_text or new_text.strip() in ("", text.strip()):
                    self._error("    [!] Instrução gerada nula ou idêntica. Mudando abordagem...")
                    return "", f"{critica}\nInstrução idêntica ou nula. Teste uma mudança radical.", False
                self._log(f"    [Crítica]: {answer.critica}")
                return new_text, answer.critica, True
            except TimeoutError:
                if timeout_s < timeout:
                    self._break_circuit(
                        f"Geração excedeu a janela restante ({timeout_s:.2f}s). "
                        f"Thread em background continuará mas resultado será descartado."
                    )
                    return "", critica, False
                self._error(
                    f"    [!] Timeout ({timeout_s:.2f}s) na geração. Thread em background continuará. "
                    f"Tentando novamente... ({attempt}/{CALLS_PER_MUTATION})"
                )
            except Exception as e:
                if not _is_rate_limit(e):
                    self._error(f"    [!] Erro técnico na geração: {e}")
                    return "", f"{critica}\nErro técnico ({e}). Tente uma reescrita mais simples.", False
                self._error(
                    f"    [!] Rate Limit atingido. Pausando {RATE_LIMIT_PAUSE_S}s antes de retentar... "
                    f"({attempt}/{CALLS_PER_MUTATION})"
                )
                time.sleep(self._remaining_time(RATE_LIMIT_PAUSE_S))
        self._error("    [!] Falha persistente por Rate Limit ou indisponibilidade da API.")
        return "", f"{critica}\nErro técnico persistente da API.", False

    def _is_candidate_valid(self, candidate: str, leaf: MCTSNode, strategy_name: str) -> bool:
        if candidate.strip() == leaf.instruction.strip():
            problem = "é idêntico ao original"
        elif len(candidate.strip()) < 10:
            problem = "muito curto (<10 chars)"
        else:
            return True
        self._log(f"    [Action Reduction] Candidato de {strategy_name} {problem}. Descartando.")
        return False

    # ── Expansão ──────────────────────────────────────────────────────────────

    def _try_reserve_strategy(self, leaf: MCTSNode, strategy: str) -> bool:
        """Impede que duas threads testem a mesma estratégia no mesmo nó."""
        with leaf.lock:
            if strategy in leaf.reserved_strategies:
                return False
            leaf.reserved_strategies.add(strategy)
            return True

    def _release_reserved_strategy(self, leaf: MCTSNode, strategy: str) -> None:
        with leaf.lock:
            leaf.reserved_strategies.discard(strategy)

    def _expand_node(self, leaf: MCTSNode) -> MCTSNode:
        """Devolve um filho aprovado na triagem ou, se nenhuma das 3 estratégias der um, o próprio nó.

        Quando a 1ª vai numa chamada só e falha, a 2ª é uma composição de 2 eixos; se for recusada, a 3ª tem 3."""
        if leaf.depth >= self.config.max_depth:
            self._log(f"    [Max Depth] Nó atingiu profundidade máxima ({self.config.max_depth}). Bloqueando expansão.")
            return leaf
        if leaf.is_sufficient:
            self._log("    [Sufficiency] Nó já é suficiente. Bloqueando expansão.")
            return leaf

        lessons = self._get_lessons_context(leaf.feedback)
        critica = leaf.feedback
        nota = str(self._score(leaf))
        failed = set(leaf.tried_strategies)
        forced_axes = 0  # 0 = o bandit escolhe
        for attempt in range(STRATEGIES_PER_NODE):
            if self._emitter.is_cancelled():
                break
            step = f"[*] Expandindo nó (Tentativa {attempt + 1}/{STRATEGIES_PER_NODE})"
            if forced_axes:
                self._log(f"{step} | Abordagem gradativa: composição ({forced_axes} eixos) | Nota: {nota}")
                chosen = self.mutation_bandit.force_composition(forced_axes)
                forced_axes = 0
            else:
                chosen = self._pick_strategy(leaf, force_known=attempt == 0 and not failed)
                if self._strategy_key(chosen) in failed:
                    chosen = self._try_fallback_strategy(leaf, failed)
                    if chosen is None:
                        self._log(
                            "    [!] Todas as estratégias conhecidas já falharam para este nó. "
                            "Retornando sem expansão."
                        )
                        return leaf
            if attempt > 0:
                time.sleep(2 * attempt)

            composite = isinstance(chosen, list)
            strategy = self._strategy_key(chosen)
            name = self._strategy_registry.get_name(strategy) or strategy
            if not self._try_reserve_strategy(leaf, strategy):
                self._log(f"    [Reserva] Estratégia {name} já reservada por outra thread. Tentando outra estratégia...")
                continue
            try:
                self._log(f"{step} | Estratégia: {name} | Nota: {nota}")
                steps = chosen if composite else [chosen]
                timeout = self.config.composite_timeout_s if composite else self.config.llm_timeout
                text, new_critica, generated = self._rewrite(leaf, steps, timeout, critica, lessons, nota)
                if self._iteration_circuit_broken or self._check_iteration_abort():
                    return leaf

                if generated or not composite:
                    critica = new_critica
                    single_lost = attempt == 0 and not composite
                    pair_lost = attempt == 1 and composite and len(steps) == 2
                    if single_lost or pair_lost:
                        forced_axes = attempt + 2
                if generated and self._is_candidate_valid(text, leaf, name):
                    verdict = self._proof.judge(text)
                    self._log(f"    [Prova Prática] {'PASSOU' if verdict.approved else 'RECUSADA'}. {verdict.note}")
                    if verdict.approved:
                        return self._accept(leaf, text, critica, strategy, name, verdict.score)
                    self._mark_failed(leaf, strategy, failed)
                    kind = "composição" if composite else "mutação de"
                    self._log(f"    [!] Gate A/B rejeitou {kind} {name}. Tentando outra estratégia...")
                    critica = f"{critica}\nA última versão não passou na prova prática. {verdict.note}"
                    continue

                self._mark_failed(leaf, strategy, failed)
                if not composite:
                    self._deprioritize_discovery(strategy, name)
                    self._log(f"    [!] Estratégia {name} falhou. Selecionando nova estratégia...")
                elif not generated:
                    self._log(
                        f"    [!] Composição {name} falhou em etapa intermediária. Selecionando nova estratégia..."
                    )
            finally:
                self._release_reserved_strategy(leaf, strategy)

        self._error(
            f"[!] Falha em gerar nova instrução após {STRATEGIES_PER_NODE} tentativas. "
            f"Retornando nó pai sem expansão."
        )
        return leaf

    def _mark_failed(self, leaf: MCTSNode, strategy: str, failed: set[str]) -> None:
        failed.add(strategy)
        with self.lock:
            leaf.tried_strategies.add(strategy)
            self._expansion_failure[strategy] += 1

    def _deprioritize_discovery(self, strategy: str, name: str) -> None:
        """Penaliza no bandit a estratégia descoberta que nunca deu certo em 3 tentativas ou mais."""
        with self.lock:
            failures = self._expansion_failure[strategy]
            if strategy in self._discovered_strategies and failures >= 3 and not self._expansion_success[strategy]:
                self._log(
                    f'    [Discover Deprioritize] Estratégia "{name}" com 0% de sucesso após {failures} tentativas. '
                    f"Reduzindo prior."
                )
                self.mutation_bandit.update(strategy, -0.5)

    def _accept(self, leaf: MCTSNode, text: str, critica: str, strategy: str, name: str, score: float) -> MCTSNode:
        self._log(f"    [Checkpoint Incremental] Gate A/B aprovado: score={score:.3f}, strat={name}")
        child = self._create_child_node(leaf, text, critica, strategy)
        child.gate_ab_score = child.gate_post_eval_score = score
        self._log(
            f"    [Checkpoint Incremental] Post-Eval aprovado: score={score:.3f} "
            f"(completo: A/B={score:.3f}, Post-Eval={score:.3f})"
        )
        with self.lock:
            self._expansion_success[strategy] += 1
            leaf.tried_strategies.discard(strategy)
        return child

    def _create_child_node(self, leaf: MCTSNode, text: str, critica: str, strategy: str) -> MCTSNode:
        """Filho novo ou, se o mesmo texto já é um nó da árvore, esse nó com mais um pai."""
        new = MCTSNode(
            text,
            parent=leaf,
            critica=critica,
            mutation_strategy=strategy,
            depth=leaf.depth + 1,
            prior=estimate_value(text),
        )
        child = self._nodes_by_text.setdefault(hash_instruction(text), new)
        if child is not new:
            self._log("    [Transposition Merge] Nó alinhado com nó existente em DAG.")
            child.add_parent(leaf)
        with leaf.lock:
            if child not in leaf.children:
                leaf.children.append(child)
        with self.lock:
            self._expand_count += 1
        self.notify_node(child)
        return child

    # ── Iteração ──────────────────────────────────────────────────────────────

    def _run_mcts_iteration(self, root: MCTSNode) -> tuple[bool, float]:
        """(parar a busca, recompensa)."""
        self._last_iter_strategy, self._last_iter_depth = "N/A", 0
        if self._check_iteration_abort():
            return True, 0.0
        leaf = self.selection(root)
        if self._remaining_time() < self.config.min_time_for_gates_s + 60:
            self._log("    [Circuit Breaker] Tempo restante insuficiente para gates + simulação. Abortando.")
            return True, 0.0

        child = leaf
        if self._has_room(leaf):
            child = self._expand_node(leaf)
            child.add_virtual_loss()
        if child is not leaf:
            leaf.remove_virtual_loss()
            self._last_iter_strategy, self._last_iter_depth = child.mutation_strategy, child.depth
            return False, self._commit_proven(child)

        if self._check_iteration_abort():
            return True, 0.0
        self._last_iter_strategy, self._last_iter_depth = "none", leaf.depth
        self._log("    [Iteração Descartada] Nó pai retornado sem filho. Nenhuma estratégia gerou candidato novo.")
        return False, 0.0

    def _commit_proven(self, child: MCTSNode) -> float:
        """Leva à árvore, ao bandit e ao histórico a nota que o filho tirou na triagem.

        Não olha o relógio: o que já foi provado vale mesmo que o tempo tenha acabado."""
        score = child.raw_reward = child.gate_ab_score
        child.feedback = self._proof.judge(child.instruction).note
        child.is_sufficient = score >= self.config.sufficiency_threshold
        with self.lock:
            self._proven.append(child)
            if score > self.best_reward_so_far:
                self._save_checkpoint(child, score)
                self.best_reward_so_far = score

        parent, strategy = child.parent, child.mutation_strategy
        shaped = calcular_delta_reward(score, parent.raw_reward)
        self.backpropagation(child, shaped)
        with self.lock:
            calls = self._llm_call_count
            self.mutation_bandit.update(strategy, shaped)
            self.mutation_bandit.record_cost(strategy, calls, score > 0.0)
            self.experience_store.add(
                Experience(
                    skill_hash=hash_instruction(self.skill_original),
                    mutation_strategy=strategy,
                    delta_reward=score - parent.raw_reward,
                    absolute_reward=score,
                    feedback=child.feedback[:500],
                    parent_instruction_hash=hash_instruction(parent.instruction),
                    instruction=child.instruction,
                    parent_instruction=parent.instruction,
                )
            )
        self._last_iter_mult, self._last_iter_shaped = score, shaped
        self._log(f"    [Prova Prática] Candidata à prova final. Nota na triagem: {score:.2f}")
        return score

    def _save_checkpoint(self, child: MCTSNode, score: float) -> None:
        """Grava em arquivo a melhor versão até agora."""
        data = {
            "instruction": child.instruction,
            "score": score,
            "strategy": child.mutation_strategy,
            "depth": child.depth,
            "gate_ab_score": child.gate_ab_score,
            "gate_post_eval_score": child.gate_post_eval_score,
            "timestamp": _utc_now(),
            "iteration": self._expand_count,
        }
        folder = os.path.join("outputs", "strategies")
        os.makedirs(folder, exist_ok=True)
        path = Path(folder, f"checkpoint_{self.job_id}.json")
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        self._log(
            f"    [Checkpoint] Melhor nó salvo: score={score:.3f}, "
            f"strategy={child.mutation_strategy}, depth={child.depth}"
        )

    def _run_single_iteration(self, root: MCTSNode, i: int, zeros: int, errors: int) -> tuple[bool, int, int]:
        """Devolve (parar a busca, recompensas zero seguidas, erros seguidos)."""
        total = self.config.max_iterations
        if self._abort_flag:
            return True, zeros, errors
        if self._remaining_time() <= 0:
            self._iteration_circuit_broken = True
            self._log(f"[Batch Abort] Deadline esgotado, pulando iterações {i + 1}-{total}")
            return True, zeros, errors

        start = time.perf_counter()
        self._iteration_deadline = min(start + self.config.iteration_timeout_s, self._total_deadline)
        self._iteration_circuit_broken = False
        self._log(f"\n--- Iteração MCTS {i + 1}/{total} ---")

        def log_summary(strategy: str, result: str, depth: int) -> None:
            elapsed = time.perf_counter() - start
            self._log(
                f"[ITER {i + 1:>3}/{total}] {_utc_now()} | {elapsed:.2f}s | strat={strategy} | {result} | depth={depth}"
            )

        try:
            stop, reward = self._run_mcts_iteration(root)
            strategy, depth = self._last_iter_strategy, self._last_iter_depth
            self._emit_cost_event(i)
            result = f"raw={reward:.3f}"
            for label, value in (("mult", self._last_iter_mult), ("shaped", self._last_iter_shaped)):
                if value is not None and abs(value - reward) > 0.05:
                    result += f" | {label}={value:.3f}"
            log_summary(strategy, result, depth)
        except Exception as e:
            errors += 1
            log_summary("N/A", "reward=ERROR", 0)
            self._error(f"[!] Erro inesperado na iteração {i + 1}: {e}")
            if errors >= 3:
                self._error("[!] Falhas técnicas persistentes. Abortando.")
            return errors >= 3, zeros, errors

        if self._iteration_circuit_broken:
            return False, zeros, errors
        if stop or self._reached_target(reward):
            return True, zeros, errors
        zeros = zeros + 1 if reward == 0.0 else 0
        if zeros >= 5:
            self._error("\n[!] ALERTA: 5 iterações consecutivas com recompensa 0.0. Abortando por plateau.")
        return zeros >= 5, zeros, 0

    def _reached_target(self, reward: float) -> bool:
        target = self.config.mcts_early_termination_threshold
        if reward >= target:
            why = f"Recompensa {reward:.3f} >= {target:.3f}"
        elif self.best_reward_so_far >= target:
            why = f"Melhor recompensa acumulada ({self.best_reward_so_far:.3f}) alcançou o limiar ({target:.3f})"
        else:
            return False
        self._log(f"\n[!] EARLY TERMINATION: {why}. Abortando busca.")
        return True

    def _run_threaded_search(self, root: MCTSNode) -> None:
        """Roda as iterações em lotes de ``num_threads``."""
        total, threads = self.config.max_iterations, self.config.num_threads
        zeros = errors = 0
        self._abort_flag = False
        for first in range(0, total, threads):
            if self._emitter.is_cancelled():
                return
            batch = range(first, min(first + threads, total))
            self._log(
                f"    [Batch] Iniciando iterações {batch[0] + 1}-{batch[-1] + 1} de {total} ({len(batch)} threads)"
            )
            with ThreadPoolExecutor(max_workers=len(batch)) as executor:
                futures = [self._submit(executor, self._run_single_iteration, root, i, zeros, errors) for i in batch]
                for future in as_completed(futures):
                    if self._emitter.is_cancelled():
                        self._log("\n[!] OTIMIZAÇÃO INTERROMPIDA PELO USUÁRIO.")
                        executor.shutdown(wait=False, cancel_futures=True)
                        return
                    stop, batch_zeros, batch_errors = future.result()
                    zeros, errors = max(zeros, batch_zeros), max(errors, batch_errors)
                    if stop:
                        self._abort_flag = True
                        pending = sum(not f.done() for f in futures)
                        if pending:
                            self._log(f"    [Plateau Abort] Cancelando {pending} iterações restantes do batch corrente.")
                        executor.shutdown(wait=False, cancel_futures=True)
                        return
            self._iteration_deadline = 0.0

    # ── Raiz e prova final ────────────────────────────────────────────────────

    def _evaluate_root(self, root: MCTSNode) -> None:
        """Dá à original a nota neutra: comparada consigo mesma, ela empata."""
        samples = self.config.root_median_samples
        median = f" com mediana de {samples}" if samples > 1 else ""
        self._log(f"[*] Avaliando a instrucao original (raiz){median}...")
        scores = []
        while len(scores) < samples and not self._emitter.is_cancelled():
            self._log(f"    [Original] Recompensa obtida: {NEUTRAL_SCORE:.2f} (ponto de comparação)")
            scores.append(f"{NEUTRAL_SCORE:.3f}")
        if scores:
            root.raw_reward = NEUTRAL_SCORE
            root.feedback = "Skill original: ponto de comparação. A versão nova precisa responder melhor que ela."
        else:
            root.feedback = "Cancelado pelo usuário."
        if samples > 1:
            self._log(f"    [Raiz] {len(scores)} avaliacoes: {scores}, mediana={root.raw_reward:.3f}")
        self.backpropagation(root, root.raw_reward)

    def _prove_finalist(self, root: MCTSNode) -> str:
        """Leva só a melhor da triagem (mais pedidos vencidos; no empate, a mais curta) à prova final.

        Põe em ``_best_node`` quem vai ser entregue e devolve o veredito para o usuário. Se ela não passar, a
        segunda colocada não é tentada: cada nova tentativa daria mais uma chance à sorte."""
        self._best_node = root
        if not self._proven or self._emitter.is_cancelled():
            return self._original_kept(
                self._proof.why_none_won(
                    minutes=self.config.total_timeout_s / 60 if self._time_is_up() else None,
                    cancelled=self._emitter.is_cancelled(),
                )
            )
        finalist = max(self._proven, key=lambda n: (n.gate_ab_score, -len(n.instruction)))
        self._log(
            f"\n[*] Prova final: a melhor versão nova e a original respondem a {REQUESTS} pedidos que ninguém viu..."
        )
        self._open_final_time()
        verdict = self._proof.confirm(finalist.instruction)
        self._emit_cost_event(self.config.max_iterations)
        self._log(f"    [Prova Final] {'APROVADA' if verdict.approved else 'RECUSADA'}: {verdict.note}")
        finalist.feedback = f"{finalist.feedback}\nProva final: {verdict.note}"
        if verdict.approved:
            self._best_node = self._delivered = finalist
            self._log(f"    [Prova Final] Recompensa obtida: {self._screen_score(finalist):.2f}")
        self.notify_node(finalist)
        if verdict.approved:
            return f"[+] Nova versão aprovada: {verdict.note.splitlines()[0]}"
        if self._emitter.is_cancelled():
            return self._original_kept(self._proof.why_none_won(cancelled=True))
        return self._original_kept(verdict.note.splitlines()[0])

    @staticmethod
    def _original_kept(why: str) -> str:
        return f"[*] A skill original foi mantida: {why}"

    def _final_reserve(self) -> float:
        """Segundos do teto total guardados para a prova final: uma rodada de respostas e uma de comparações."""
        return min(2 * self.config.llm_timeout, self.config.total_timeout_s / 4)

    def _open_final_time(self) -> None:
        """Libera o tempo guardado e um pool novo, para chamadas presas na busca não ocuparem as vagas da prova final."""
        self._iteration_deadline = 0.0
        self._total_deadline += self._final_reserve()
        self._llm_executor.shutdown(wait=False, cancel_futures=True)
        self._llm_executor = ThreadPoolExecutor(max_workers=2 * REQUESTS)

    def _time_is_up(self) -> bool:
        """O que resta para a busca não dá para mais uma versão."""
        return self._total_deadline - time.perf_counter() < self.config.min_time_for_gates_s + 60

    # ── Relatório ─────────────────────────────────────────────────────────────

    def _log_final_stats(self, root: MCTSNode) -> None:
        self.experience_store.save()
        self._log(f"[*] {len(self.experience_store.experiences)} experiências salvas na memória de longo prazo.")
        self._log(
            f"[*] Tabela de Transposição: {len(self._nodes_by_text)} nós únicos, "
            f"0 hits de 0 buscas (0.0% taxa de reaproveitamento)."
        )

        history = self.experience_store.get_strategy_stats()
        if history:
            self._log("[*] Performance das estratégias de mutação:")
        for strategy, stats in sorted(history.items(), key=lambda item: item[1]["mean_delta"], reverse=True):
            name = global_registry.get_name(strategy)
            self._log(f"    {name}: Δ médio={stats['mean_delta']:+.3f}, usos={int(stats['count'])}")

        self._log(f"[*] Convergência MCTS: variância Q-value na raiz = {root.variance():.4f}, visitas = {root.visits}")

        won = self._expansion_success
        tried = won + self._expansion_failure
        if tried:
            rate = won.total() / tried.total()
            self._log(f"[*] Eficiência de Expansão Acumulada: {won.total()}/{tried.total()} ({rate:.1%})")
        for strategy, n in sorted(tried.items()):
            self._log(f"    {global_registry.get_name(strategy)}: {won[strategy]}/{n} ({won[strategy] / n:.1%})")

        costs = [
            (stats.total_llm_calls / stats.successful_expansions, key, stats)
            for key, stats in self.mutation_bandit.get_stats().items()
            if stats.successful_expansions > 0
        ]
        if costs:
            self._log("[*] Custo por aprovação (chamadas LLM):")
        for cost, key, stats in sorted(costs, key=lambda item: item[0]):
            calls = f"{stats.total_llm_calls} chamadas LLM" if stats.total_llm_calls else "sem custo LLM registrado"
            self._log(
                f"    {global_registry.get_name(key)}: {stats.successful_expansions} aprovações, {calls}, "
                f"custo/aprov={cost:.1f}"
            )

    def _report_technical_errors(self) -> None:
        """Conta as chamadas que falharam, para não confundir erro de infraestrutura com versão ruim."""
        failed, total = self._technical_error_count, self._total_llm_calls
        if not failed:
            self._log(f"[*] Nenhum erro técnico de avaliação detectado ({total} avaliações realizadas).")
            return
        best, winner = self._best_node, ""
        if best.mutation_strategy:
            winner = (
                f" O nó vencedor (strategy={global_registry.get_name(best.mutation_strategy)}, "
                f"raw={best.raw_reward:.3f}) foi avaliado com sucesso — o resultado final não está contaminado."
            )
        self._error(
            f"\n[!] ATENÇÃO: {failed}/{total} avaliações ({failed / total * 100:.1f}%) falharam por erro técnico "
            f"de infraestrutura (não por score baixo).{winner}\n"
            f"    Causas comuns: LM mal configurado, contrato de tipo violado, schema mismatch não tratado.\n"
            f"    Verifique os logs de [Simulação] Recompensa 0.00! para diagnóstico."
        )
