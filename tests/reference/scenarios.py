"""O que o gravador roda: otimizações pelo app e pela linha de comando e todas as rotas da API."""

import json
import os
import random
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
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


def memory(*rewards, skill=ENGLISH):
    """Experiências antigas, no arquivo do formato antigo, que o app importa ao abrir."""
    strategies = ("compressao_formalizacao", "reorganizacao_falha", "Compressão e Formalização")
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
    Case("watch", say(WORSE, BETTER), command=("watch", SKILL_FILE), answers=("y",), play=run_watch()),
    Case("watch_perde_na_prova_final", say(LUCKY), command=("watch", SKILL_FILE), play=run_watch()),
    Case("watch_interrompido", say(WORSE, BETTER), command=("watch", SKILL_FILE), play=run_watch(12)),
    Case("audit", say(BETTER), command=("audit", SKILL_FILE)),
    Case("audit_português", say(BETTER), skill=PORTUGUESE, command=("audit", SKILL_FILE)),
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
        return Model([ENGLISH + LUCKY, ENGLISH + BETTER], events={("juiz", 5): lambda: action(client)})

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


def _stop_at(kind, number, *versions):
    """O usuário interrompe na chamada ``number`` desse tipo."""
    return lambda client: Model([ENGLISH + v for v in versions], events={(kind, number): lambda: _stop(client)})


class _Ladder(Model):
    """Cada frase nova deixa a resposta um pouco melhor: sempre há uma campeã nova."""

    def __init__(self, **options):
        super().__init__(lambda text, n: f"{text}Remember point {n}.\n", **options)

    def _skill(self, skill, request, _number):
        return request + " E então?" * (60 - skill.count("Remember point"))


def _in_sections(text, number):
    return f"## Raciocínio\nPor partes.\n\n## Regras\n{text}{BETTER if number else ''}\n\n## Conclusão\nPronto.\n"


def _few_requests(_client):
    return Model([ENGLISH + BETTER], requests=lambda n, _: [f"Grill me about plan {i}." for i in range(n + 1)])


SERIAL = {"MCTS_NUM_THREADS": 1}
RULES = {"regrasAdicionais": ["Never mention the weather.", "Responda em até 3 frases."]}
OTHER_MODEL = {"modelName": "outro", "modelPrefix": "openai", "apiBase": "http://127.0.0.1:1/v1", "apiKey": "outra"}

APP = [
    Case("aprovada", say(ALMOST, WORSE, BETTER), config=SERIAL),
    Case("aprovada_em_paralelo", say(ALMOST, WORSE, BETTER)),
    Case("recusada", say(WORSE), config=SERIAL),
    Case("recusada_em_paralelo", say(WORSE, WORSE * 2, WORSE * 3)),
    Case("perde_na_prova_final", say(LUCKY)),
    Case("outra_vence_depois", say(WORSE, ALMOST, ALMOST + WORSE, BETTER), config=SERIAL),
    Case("evolui_até_o_tempo_acabar", lambda _: _Ladder(cost=10.0), config=SERIAL),
    Case("evolui_até_o_limite_de_rodadas", lambda _: _Ladder(), config={"MCTS_MAX_ITERATIONS": 3}),
    Case("traduzida", say(TRANSLATED, TRANSLATED + BETTER)),
    Case("grande_demais", say(BETTER + PATIENT * 60, BETTER)),
    Case("idêntica", say("", ALMOST, "\n", "", "", "\n", BETTER), config=SERIAL),
    Case("vazia", say("---", "---"), config=SERIAL),
    Case("português", lambda _: Model(_in_sections), skill=PORTUGUESE),
    Case("regras_extras", say(LUCKY, BETTER), body=RULES),
    Case("outro_modelo", say(WORSE, BETTER), body=OTHER_MODEL | RULES, config=SERIAL),
    Case("poucos_pedidos", _few_requests),
    Case("memória", say(WORSE, ALMOST, BETTER), memory=memory(*[0.9, 0.3, 0.65, 0.5, 0.82] * 5)),
    Case("modelo_falha", say(BETTER, events=fail(*range(1, 999))), config=SERIAL),
    Case("falha_nos_ataques", say(BETTER, events=fail(1, 2, kind="ataques")), config=SERIAL),
    Case("falha_nas_ideias", say(BETTER, events=fail("todas", kind="ideias")), config=SERIAL),
    Case("falha_nas_reescritas", say(BETTER, events=fail("todas", kind="reescrita"))),
    Case("falha_no_juiz", say(BETTER, events=fail(*range(1, 9), kind="juiz"))),
    Case("falha_em_parte", say(LUCKY, BETTER, events=fail(*range(3, 400, 9)))),
    Case("muitos_pedidos", lambda c: say(BETTER, events=fail(*range(2, 400, 7), error=rate_limit()))(c)),
    Case("resposta_sem_formato", say(LUCKY, BETTER, events=fail(*range(1, 400, 5), error="sem formato"))),
    Case("modelo_não_responde", say(BETTER, events=fail(*range(4, 400, 11), error=Hang("sem resposta")))),
    Case("nunca_responde", say(BETTER, events=fail(*range(1, 999), error=Hang("sem resposta")))),
    Case("sem_tempo", say(LUCKY, BETTER, cost=19.0), config={"MCTS_TOTAL_TIMEOUT_S": 150}),
    Case("tempo_curto_na_final", say(BETTER, cost=9.0), config=SERIAL | {"MCTS_TOTAL_TIMEOUT_S": 260}),
    Case("interrompida", _call(_stop)),
    Case("interrompida_antes_da_busca", _stop_at("pedidos", 1, BETTER), config=SERIAL),
    Case("interrompida_com_resultado", _stop_at("juiz", 8, BETTER, WORSE), config=SERIAL),
    Case("interrompida_na_prova_final", _stop_at("juiz", 12, BETTER), config=SERIAL),
    Case("apagada_no_meio", _call(_delete)),
    Case("segunda_otimização", _call(_second_job)),
    Case("sem_modelo", say(BETTER), config={"MODEL_NAME": "", "API_KEY": ""}),
    Case("erro_fatal", say(BETTER), config={"DSPY_NUM_RETRIES": "muitas"}),
    Case("pasta_bloqueada", say(BETTER), config=SERIAL, files={"outputs": "não é uma pasta"}),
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


def _read_jobs(case, client):
    """A tela reabre otimizações cujo arquivo foi gravado pela metade ou por outra versão."""
    for job in [Path(path).stem for path in case.files]:
        for path in [f"/api/jobs/{job}", f"/api/stream/{job}", f"/api/jobs/{job}", f"/api/stream/{job}"]:
            request(client, "GET", path)
    request(client, "GET", "/api/jobs")


def _partial_jobs(**jobs):
    return {f"src/outputs/jobs/{job}.json": json.dumps(fields) for job, fields in jobs.items()}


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
