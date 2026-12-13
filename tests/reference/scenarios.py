"""O que o gravador roda: otimizações pelo app e pela linha de comando e todas as rotas da API."""

import json
import os
import random
import sys
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from tests.reference import model as m
from tests.reference.model import ALMOST, BETTER, ENGLISH, LUCKY, PATIENT, PORTUGUESE, TRANSLATED, WORSE, Model
from tests.reference.world import Baton, Hang, world

SKILL_FILE = "skill.md"


@dataclass
class Case:
    """``model`` recebe o cliente HTTP, para o modelo falso poder agir no meio da otimização."""

    name: str
    model: Callable
    skill: str = ENGLISH
    config: dict = field(default_factory=dict)
    body: dict = field(default_factory=dict)
    memory: tuple = ()
    answers: tuple = ()
    command: tuple = ()
    files: dict = field(default_factory=dict)
    play: Callable = None


def memory(
    *rewards, skill=ENGLISH, strategies=("compressao_formalizacao", "reorganizacao_falha", "Compressão e Formalização")
):
    """Experiências antigas, no arquivo do formato antigo, que o app importa ao abrir."""
    return tuple(
        {
            "skill_hash": f"hash{i}",
            "mutation_strategy": strategies[i % len(strategies)],
            "delta_reward": round(reward - 0.5, 3),
            "absolute_reward": reward,
            "feedback": f"Feedback antigo {i} sobre as perguntas do plano.",
            "timestamp": 1_749_000_000.0 + i,
            "parent_instruction_hash": "",
            "instruction": f"{skill}\nOld note {i}: keep every message short.\n",
            "parent_instruction": skill,
        }
        for i, reward in enumerate(rewards)
    )


def fail(*numbers, error=None, kind=None):
    """``events`` do modelo: o mesmo erro em cada uma das chamadas."""
    error = error or Exception("O provedor falhou.")
    return {(kind, n) if kind else n: error for n in numbers}


def rate_limit():
    import litellm

    return litellm.RateLimitError("Too many requests", "openai", "falso")


def say(*versions, **options):
    return lambda _client: Model([v if v.startswith("---") else ENGLISH + v for v in versions], **options)


# ── Pela linha de comando ────────────────────────────────────────────────────


def run_command(case, _client):
    import main

    sys.argv = ["main.py", *case.command]
    try:
        main.main()
    except SystemExit as stop:
        world.note("saída", stop.code)
    except KeyboardInterrupt:
        world.note("saída", "Ctrl+C")


def run_watch(frames=None):
    def play(case, client):
        world.baton = Baton(*([frames] if frames else []))
        run_command(case, client)

    return play


CHECK = ("check", SKILL_FILE)
COMMANDS = [
    Case("check_aceita", say(ALMOST, WORSE, BETTER), command=CHECK, answers=("s",), config={"MCTS_NUM_THREADS": 1}),
    Case("check_descarta", say(BETTER, LUCKY), command=CHECK, answers=("n",)),
    Case("check_sem_melhora", say(LUCKY, WORSE), command=CHECK, config={"MCTS_MAX_ITERATIONS": 3}),
    Case("check_modelo_fora_do_ar", say(BETTER, events=fail(*range(1, 999))), command=CHECK),
    Case("check_sem_arquivo", say(BETTER), command=("check", "nada.md")),
    Case("check_sem_modelo", say(BETTER), command=CHECK, config={"MODEL_NAME": "", "API_KEY": ""}),
    Case("watch", say(LUCKY, BETTER), command=("watch", SKILL_FILE), answers=("y",), play=run_watch()),
    Case("watch_interrompido", say(WORSE, BETTER), command=("watch", SKILL_FILE), play=run_watch(12)),
    Case("audit", say(BETTER), command=("audit", SKILL_FILE)),
    Case("audit_português", say(BETTER), skill=PORTUGUESE, command=("audit", SKILL_FILE)),
    Case("compile_sem_memória", say(BETTER), command=("compile",)),
    Case("compile_pouca_memória", say(BETTER), command=("compile",), memory=memory(0.9, 0.8, 0.4)),
    Case("compile", say(BETTER), command=("compile",), memory=memory(0.9, 0.8, 0.95, 0.7, 0.3)),
    Case("sem_comando", say(BETTER), command=()),
]


# ── Pelo app ─────────────────────────────────────────────────────────────────


def running(client):
    return client.get("/api/jobs", params={"status": "running"}).json()["items"][0]["id"]


def optimize(client, skill, **body):
    reply = client.post("/api/optimize", json={"skillOriginal": skill, **body})
    return reply.json().get("job_id")


def request(client, method, path, **options):
    """Pede e anota a resposta inteira."""
    reply = client.request(method, path, **options)
    if "event-stream" in reply.headers.get("content-type", ""):
        events = [block.split("\r\n") for block in reply.text.strip().split("\r\n\r\n")]
        body = [[line for line in event if not line.startswith(": ping")] for event in events]
    else:
        try:
            body = reply.json()
        except ValueError:
            body = reply.text
    world.note("http", f"{method} {path}", options, reply.status_code, reply.headers.get("content-type"), body)
    return reply


def run_app(case, client):
    job = optimize(client, case.skill, **case.body)
    world.join_threads()
    request(client, "GET", f"/api/stream/{job}")
    request(client, "GET", f"/api/jobs/{job}")
    request(client, "GET", "/api/jobs")


def run_app_then_clean(case, client):
    run_app(case, client)
    job = client.get("/api/jobs").json()["items"][0]["id"]
    for method, path in [("POST", "stop"), ("DELETE", "jobs"), ("GET", "jobs"), ("GET", "stream")]:
        request(client, method, f"/api/{path}/{job}")


def _call(action):
    """Uma ação da tela no meio da otimização."""

    def build(client):
        return Model([ENGLISH + LUCKY, ENGLISH + BETTER], events={("juiz", 4): lambda: action(client)})

    return build


def _second_job(client):
    older = len(world.threads)
    job = optimize(client, ENGLISH + WORSE, modelName="outro")
    world.join_threads(older)
    world.note("segundo", job)


def _delete(client):
    request(client, "DELETE", f"/api/jobs/{running(client)}")


def _stop(client):
    request(client, "POST", f"/api/stop/{running(client)}")


def _stop_after_win(client):
    return Model([ENGLISH + BETTER], events={("juiz", 9): lambda: _stop(client)})


def _discovering(_client):
    names = ("Tom de voz", "", "Tom de voz", "Passo a passo")
    return Model(lambda text, n: text + [WORSE, ALMOST, LUCKY[:-1] + WORSE, "\nOk.\n", LUCKY][n % 5], names=names)


def _failing_discovery(_client):
    errors = [rate_limit(), Exception("O provedor falhou."), Hang("sem resposta"), "sem formato"]
    events = {("descoberta", n): error for n, error in enumerate(errors, 1)}
    return Model(lambda text, n: text + WORSE * (n + 1), events=events, names=("Tom de voz", "Ritmo"))


def _growing(_client):
    return Model(lambda text, n: f"{text}{ALMOST}Remember point {n}.\n")


def _in_sections(text, number):
    return f"## Raciocínio\nPor partes.\n\n## Regras\n{text}{BETTER if number else ''}\n\n## Conclusão\nPronto.\n"


def _strict(_client):
    def grade(original, new):
        return len(new) > len(original), 90.0 if "question mark" in new else 40.0, ["vago"] if "short" in new else []

    return Model([ENGLISH + LUCKY, ENGLISH + BETTER], rigor=grade)


def _few_requests(_client):
    return Model(
        [ENGLISH + BETTER], requests=lambda n, amount: [f"Grill me about plan {i}." for i in range(amount - n)]
    )


SERIAL = {"MCTS_NUM_THREADS": 1}
LONG = {"MCTS_MAX_ITERATIONS": 14, "MCTS_TOTAL_TIMEOUT_S": 7200}
RULES = {"regrasAdicionais": ["Never mention the weather.", "Responda em até 3 frases."]}
OTHER_MODEL = {"modelName": "outro", "modelPrefix": "openai", "apiBase": "http://127.0.0.1:1/v1", "apiKey": "outra"}

APP = [
    Case("aprovada", say(ALMOST, WORSE, BETTER), config=SERIAL),
    Case("aprovada_em_paralelo", say(ALMOST, WORSE, BETTER)),
    Case("recusada", say(WORSE), config=SERIAL),
    Case("recusada_em_paralelo", say(WORSE, WORSE * 2, WORSE * 3), config=LONG),
    Case("perde_na_prova_final", say(LUCKY), config=LONG),
    Case("outra_vence_depois", say(ALMOST, ALMOST + WORSE, LUCKY), config=LONG | SERIAL),
    Case("traduzida", say(TRANSLATED, TRANSLATED + BETTER)),
    Case("grande_demais", say(BETTER + PATIENT * 14, BETTER)),
    Case("idêntica", say("", ALMOST, "\n", "", "", "\n", BETTER), config=LONG | SERIAL),
    Case("vazia", say("---", "---"), config=SERIAL),
    Case("português", lambda _: Model(_in_sections), skill=PORTUGUESE, config=LONG),
    Case(
        "português_com_memória", lambda _: Model(_in_sections), skill=PORTUGUESE, memory=memory(0.6, 0.9, 0.2, 0.7, 0.9)
    ),
    Case("descobertas", _discovering, config=LONG | {"MCTS_COMPOSITION_PROBABILITY": 0}),
    Case("composições", _discovering, config=LONG | SERIAL | {"MCTS_COMPOSITION_PROBABILITY": 1}),
    Case("descobertas_com_falhas", _failing_discovery, config=LONG | {"MCTS_COMPOSITION_PROBABILITY": 0}),
    Case("descoberta_sem_proveito", say(""), config=LONG | SERIAL | {"MCTS_COMPOSITION_PROBABILITY": 0}),
    Case("regras_extras", say(LUCKY, BETTER), body=RULES),
    Case("outro_modelo", say(LUCKY, BETTER), body=OTHER_MODEL | RULES, config=SERIAL),
    Case("juiz_rigoroso", _strict, memory=memory(0.9, 0.95, 0.85)),
    Case("poucos_pedidos", _few_requests),
    Case("raiz_com_mediana", say(WORSE, BETTER), config=SERIAL | {"MCTS_ROOT_MEDIAN_SAMPLES": 3}),
    Case("ucb1", _growing, config=LONG | {"MCTS_SELECTION_POLICY": "ucb1"}),
    Case("ucb1_tuned", _growing, config=LONG | {"MCTS_SELECTION_POLICY": "ucb1_tuned"}),
    Case("para_cedo", say(BETTER), config=LONG | {"MCTS_EARLY_TERMINATION_THRESHOLD": 0.5}),
    Case("árvore_funda", _growing, config=LONG),
    Case("árvore_rasa", _growing, config=LONG | {"MCTS_MAX_DEPTH": 1}),
    Case("busca_longa", _growing, config=SERIAL | {"MCTS_MAX_ITERATIONS": 45, "MCTS_TOTAL_TIMEOUT_S": 99999}),
    Case("memória", say(WORSE, ALMOST, BETTER), memory=memory(*[0.9, 0.3, 0.65, 0.5, 0.82] * 5)),
    Case("modelo_falha", say(BETTER, events=fail(*range(1, 999))), config=SERIAL),
    Case("falha_nas_reescritas", say(BETTER, events=fail("todas", kind="reescrita"))),
    Case("falha_no_juiz", say(BETTER, events=fail(*range(1, 9), kind="juiz"))),
    Case("falha_em_parte", say(LUCKY, BETTER, events=fail(*range(3, 400, 7)))),
    Case("muitos_pedidos", lambda c: say(BETTER, events=fail(*range(2, 400, 6), error=rate_limit()))(c)),
    Case("resposta_sem_formato", say(LUCKY, BETTER, events=fail(*range(1, 400, 5), error="sem formato"))),
    Case("modelo_não_responde", say(BETTER, events=fail(*range(4, 400, 9), error=Hang("sem resposta")))),
    Case("nunca_responde", say(BETTER, events=fail(*range(1, 999), error=Hang("sem resposta")))),
    Case("sem_tempo", say(LUCKY, BETTER, cost=19.0), config={"MCTS_TOTAL_TIMEOUT_S": 150}),
    Case("tempo_curto_na_final", say(LUCKY, BETTER, cost=9.0), config=SERIAL | {"MCTS_TOTAL_TIMEOUT_S": 260}),
    Case("iteração_lenta", say(WORSE, WORSE * 2, ALMOST, cost=9.0), config=LONG | {"MCTS_ITERATION_TIMEOUT_S": 100}),
    Case("poucas_chamadas", say(WORSE, WORSE * 2, ALMOST), config=LONG | {"MCTS_ITERATION_LLM_CALL_LIMIT": 10}),
    Case("interrompida", _call(_stop)),
    Case("interrompida_com_resultado", _stop_after_win, config=SERIAL),
    Case("apagada_no_meio", _call(_delete)),
    Case("segunda_otimização", _call(_second_job)),
    Case("sem_modelo", say(BETTER), config={"MODEL_NAME": "", "API_KEY": ""}),
    Case("erro_fatal", say(BETTER), config={"DSPY_NUM_RETRIES": "muitas"}),
    Case("depois_de_pronta", say(BETTER), play=run_app_then_clean),
]


def drawn(seed):
    """Otimização sorteada; a semente par roda no app, a ímpar na linha de comando."""
    rng = random.Random(seed)
    skill = rng.choice([ENGLISH, PORTUGUESE])
    rewards = [rng.choice([0.2, 0.5, 0.7, 0.85]) for _ in range(rng.choice([0, 0, 6, 30]))]
    return Case(
        f"sorteio_{seed}",
        lambda _client: m.drawn(seed),
        skill=skill,
        config=m.drawn_config(seed),
        memory=memory(*rewards, skill=skill),
        body=RULES if seed % 6 == 0 else {},
        command=CHECK if seed % 2 else (),
        answers=("s",),
    )


# ── As rotas da API ──────────────────────────────────────────────────────────


def _job_file(job, status, **fields):
    blank = {"logs": ["a", "b"], "mcts_nodes": [{"id": "root"}], "model_name": "m", "model_prefix": None}
    saved = {"id": job, "status": status, "original_skill": ENGLISH, "result": None} | blank
    return {f"src/outputs/jobs/{job}.json": json.dumps(saved | {"regras_adicionais": ""} | fields)}


def _routes(_case, client):
    def ask(method, path, **options):
        return request(client, method, path, **options)

    for path in ["/api/health", "/api/config", "/api/drift-status", "/api/jobs", "/openapi.json", "/api/nada"]:
        ask("GET", path)
    for query in [{"status": "completed"}, {"limit": 1}, {"skip": 1, "limit": 2}, {"limit": "x"}]:
        ask("GET", "/api/jobs", params=query)
    for job in ["pronto", "órfão", "falhou", "quebrado", "não-existe"]:
        ask("GET", f"/api/jobs/{job}")
        ask("GET", f"/api/stream/{job}")
        ask("GET", f"/api/jobs/{job}")
        ask("POST", f"/api/stop/{job}")
        ask("DELETE", f"/api/jobs/{job}")
    for text in [ENGLISH, PORTUGUESE, TRANSLATED, "", "Seja bom.", ENGLISH + WORSE * 60, "# A\n" * 30]:
        ask("POST", "/api/audit", json={"skillText": text})
    for path in ["/api/audit", "/api/optimize"]:
        ask("POST", path, json={})
        ask("POST", path, content="{")
    full = {"modelName": "m", "modelPrefix": "p", "apiBase": "http://127.0.0.1", "apiKey": "chave"}
    for body in [full, {"modelPrefix": ""}, {"apiKey": ""}, {}, {"modelName": 3}]:
        ask("POST", "/api/config", json=body)
        world.note("arquivo", "env/.env", (world.home / "env" / ".env").read_text(encoding="utf-8"))
        ask("GET", "/api/config")
        ask("GET", "/api/health")


def _limits(_case, client):
    for path, body, times in [("/api/optimize", {"skillOriginal": "x"}, 6), ("/api/audit", {"skillText": "x"}, 21)]:
        for _ in range(times):
            reply = client.post(path, json=body)
            world.join_threads()
            world.note("http", f"POST {path}", reply.status_code, reply.json())


def _compile(*bodies):
    def play(_case, client):
        for body in bodies:
            request(client, "POST", "/api/compile", json=body)
            request(client, "GET", "/api/drift-status")

    return play


def _harsh(_client):
    return Model([ENGLISH], rigor=lambda original, new: (len(new) >= len(original), min(95.0, len(new) / 20), []))


def _mild(_client):
    return Model([ENGLISH], rigor=lambda original, new: (True, 70.0, ["a", "b", "c", "d"]))


JOBS = (
    _job_file("pronto", "completed", result=ENGLISH + BETTER)
    | _job_file("órfão", "running", regras_adicionais="uma regra")
    | _job_file("falhou", "error")
    | {"src/outputs/jobs/quebrado.json": "{"}
)
GOOD = memory(0.9, 0.95, 0.85, 0.4)
HTTP = [
    Case("rotas", say(BETTER), play=_routes, files=JOBS),
    Case("limites", say(BETTER, events=fail(*range(1, 9999))), play=_limits),
    Case("compila_sem_memória", say(BETTER), play=_compile({}, {"optimizerType": "gepa"}, {})),
    Case("compila", _harsh, play=_compile({}, {"optimizerType": "bootstrap_rs"}), memory=GOOD),
    Case("compila_sem_nota", _mild, play=_compile({"minReward": 0.3}, {"optimizerType": "mipro"}), memory=GOOD),
    Case(
        "compila_com_falhas", lambda c: say(BETTER, events=fail(*range(5, 999, 4)))(c), play=_compile({}), memory=GOOD
    ),
    Case(
        "compila_sem_gabarito",
        _harsh,
        play=_compile({}),
        memory=GOOD,
        files={"src/outputs/golden/golden_set.json": '{"version": "v", "probes": []}'},
    ),
]


# ── Acrescentados depois da primeira gravação ────────────────────────────────
# O relógio falso segue de um caso para o outro: um caso novo entra aqui, no fim, para não mudar a hora dos de cima.

COMPOSED = ("composite:compressao_formalizacao+variacao_tom", "composite:preservacao_blocos+reorganizacao_falha+x")
WITH_COGNITIVE = ("composite:mutador_cognitivo+compressao_formalizacao", "reorganizacao_falha", "Foco")
WIDE = {"MCTS_NUM_THREADS": 1, "MCTS_MAX_ITERATIONS": 40, "MCTS_PROGRESSIVE_C": 9, "MCTS_TOTAL_TIMEOUT_S": 99999}


def _undone(_client):
    """A segunda etapa de uma composição desfaz a primeira."""
    return Model(lambda text, _: ENGLISH if text.strip() != ENGLISH.strip() else text + WORSE)


def _approving(every, otherwise="", first=0, stop_at=None, model=Model, **options):
    """Aprova as ``first`` primeiras reescritas e, depois, uma a cada ``every``; as outras levam ``otherwise``.

    ``stop_at``: a chamada ao modelo em que o usuário interrompe."""

    def rewrite(text, n):
        return text + (f"{ALMOST}Point {n}.\n" if n < first or n % every == 0 else otherwise * (n + 1))

    return lambda client: model(rewrite, events={stop_at: lambda: _stop(client)} if stop_at else None, **options)


class _Barren(Model):
    """A estratégia descoberta nunca muda o texto."""

    def _reescrita(self, system, user, number):
        if "Seja focado" not in m.field(user, "estrategia_mutacao"):
            return super()._reescrita(system, user, number)
        return m.answer(system, reasoning="r", critica="c", nova_instrucao=m.field(user, "instrucao_anterior"))


def _meeting(_client):
    """Dois caminhos da árvore chegam ao mesmo texto, pondo as mesmas frases em outra ordem."""
    phrases = [ALMOST, LUCKY, BETTER]

    def rewrite(text, n):
        missing = [phrase for phrase in phrases if phrase not in text]
        if not missing:
            return text + WORSE
        added = missing[n % len(missing)]
        return ENGLISH + "".join(phrase for phrase in phrases if phrase in text or phrase == added)

    return Model(rewrite)


def _read_jobs(case, client):
    """A tela reabre otimizações cujo arquivo foi gravado pela metade ou por outra versão."""
    for job in [Path(path).stem for path in case.files]:
        for path in [f"/api/jobs/{job}", f"/api/stream/{job}", f"/api/jobs/{job}", f"/api/stream/{job}"]:
            request(client, "GET", path)
    request(client, "GET", "/api/jobs")


def _partial_jobs(**jobs):
    return {f"src/outputs/jobs/{job}.json": json.dumps(fields) for job, fields in jobs.items()}


LATER_APP = [
    Case("composta_recusada", say(WORSE), config=SERIAL, memory=memory(0.9, 0.4, strategies=COMPOSED)),
    Case("composta_aprovada", say(BETTER), config=SERIAL, memory=memory(0.9, 0.4, strategies=COMPOSED)),
    Case(
        "composta_em_paralelo",
        say(WORSE, ALMOST, WORSE * 2, BETTER),
        config=LONG,
        memory=memory(0.9, 0.4, 0.8, strategies=COMPOSED),
    ),
    Case(
        "composta_com_cognitivo",
        say(WORSE, LUCKY),
        config=LONG | SERIAL,
        memory=memory(0.9, 0.4, 0.8, strategies=WITH_COGNITIVE),
    ),
    Case(
        "composta_falha",
        lambda c: say(WORSE, BETTER, events=fail(1, 3, 4, kind="reescrita"))(c),
        config=SERIAL,
        memory=memory(0.9, 0.4, strategies=COMPOSED),
    ),
    Case(
        "composta_não_responde",
        say(WORSE, events=fail(1, 2, 5, kind="reescrita", error=Hang("sem resposta"))),
        config=SERIAL | {"MCTS_LLM_TIMEOUT": 20, "MCTS_COMPOSITE_TIMEOUT_S": 30},
        memory=memory(0.9, 0.4, strategies=COMPOSED),
    ),
    Case("composta_repetida", _approving(4), config=WIDE, memory=memory(*[0.95] * 18, strategies=COMPOSED)),
    Case("composição_desfeita", _undone, config=LONG | SERIAL),
    Case("cognitivo_sem_vantagem", say(BETTER), memory=memory(0.2, 0.5, strategies=("mutador_cognitivo",))),
    Case("descoberta_sem_nome", _approving(4, names=("",)), config=WIDE),
    Case(
        "descoberta_rebaixada",
        _approving(4, model=_Barren, names=("Tom de voz",)),
        config=WIDE | {"MCTS_PROGRESSIVE_C": 1},
    ),
    Case(
        "descoberta_lenta",
        _approving(4, WORSE, first=8, cost={"descoberta": 40.0}, names=("Tom de voz",)),
        config=WIDE | {"MCTS_ITERATION_TIMEOUT_S": 100},
    ),
    Case(
        "limite_de_chamadas",
        _approving(5, WORSE, first=10, names=[f"Foco {n}" if n % 3 == 0 else "Foco" for n in range(40)]),
        config=WIDE | {"MCTS_ITERATION_LLM_CALL_LIMIT": 10},
    ),
    Case(
        "caminhos_que_se_juntam",
        _meeting,
        config=WIDE | {"MCTS_PROGRESSIVE_C": 1, "MCTS_MAX_ITERATIONS": 20, "MCTS_EARLY_TERMINATION_THRESHOLD": 1.5},
    ),
    Case("interrompida_antes_da_busca", _approving(1, stop_at=("pedidos", 1)), config=SERIAL),
    Case(
        "limite_de_uso_seguido",
        lambda c: say(BETTER, events=fail("todas", kind="reescrita", error=rate_limit()))(c),
        config=SERIAL | {"MCTS_ITERATION_TIMEOUT_S": 70},
    ),
    Case("pasta_bloqueada", say(BETTER), config=SERIAL, files={"outputs": "não é uma pasta"}),
]
LATER_HTTP = [
    Case(
        "jobs_incompletos",
        say(BETTER),
        play=_read_jobs,
        files=_partial_jobs(
            mínimo={"status": "running"},
            parcial={"id": "outro", "status": "running", "original_skill": ENGLISH, "logs": ["a"], "extra": 1},
            pronto_sem_resto={"status": "completed"},
            sem_status={"original_skill": ENGLISH},
            vazio={},
        ),
    ),
]
COMPOSED_DRAWS = range(60, 100)


def drawn_composed(seed):
    """Otimização sorteada, pelo app, com estratégias compostas no histórico."""
    rng = random.Random(f"composta {seed}")
    case = drawn(seed)
    rewards = [rng.choice([0.2, 0.5, 0.7, 0.85, 0.95]) for _ in range(rng.choice([2, 6, 30]))]
    strategies = rng.sample(COMPOSED + WITH_COGNITIVE, rng.choice([2, 3, 5]))
    return replace(case, memory=memory(*rewards, skill=case.skill, strategies=strategies), command=())


def prepare(case, client):
    Path(SKILL_FILE).write_text(case.skill, encoding="utf-8")
    if case.memory:
        log = Path("src/outputs/experiences/experience_log.jsonl")
        log.parent.mkdir(parents=True)
        log.write_text("\n".join(json.dumps(m, ensure_ascii=False) for m in case.memory), encoding="utf-8")
    for age, (path, text) in enumerate(case.files.items()):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        Path(path).write_text(text, encoding="utf-8")
        os.utime(path, (1_750_000_000 - age,) * 2)
    world.answers = list(case.answers)
    world.lm = case.model(client)


def play(case, client):
    run = case.play or (run_command if case.command or client is None else run_app)
    run(case, client)
