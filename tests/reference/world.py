"""Mundo controlado do gravador: relógio, sorteio, identificadores, modelo de IA e embeddings falsos.

Só são trocadas peças de fora do projeto (``time``, ``litellm.completion``, ``ThreadPoolExecutor.submit``...),
para que o código de ``src`` possa ser reescrito sem mexer no gravador. Chame ``install()`` antes de
importar qualquer módulo de ``src``.
"""

import builtins
import concurrent.futures
import copy
import datetime
import hashlib
import io
import os
import random
import re
import sys
import threading
import time
import types
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START = 1_750_000_000.0
UUID_TAIL = "c0dec0de4c0d8c0dc0dec0dec0de"
OURS = ("src", "main", "scripts")


class Hang(BaseException):
    """O modelo não responde. ``BaseException`` para o DSPy não tentar de novo com outro formato."""


class World:
    def __init__(self):
        self.now = START
        self.ids = 0
        self.timeline = []
        self.threads = []
        self.baton = None
        self.lm = None
        self.answers = []

    def note(self, kind, *details):
        self.timeline.append([kind, *details])

    def reset(self, seed):
        self.now += 120 - self.now % 60  # o limite de pedidos por minuto recomeça em cada cenário
        self.ids = 0
        self.timeline = []
        self.threads = []
        self.answers = []
        self.baton = None
        random.seed(seed)

    def join_threads(self, older=0):
        """Espera as threads do projeto, menos as ``older`` primeiras."""
        while len(self.threads) > older:
            self.threads.pop().join()


world = World()


class Baton:
    """Alterna a tela (thread principal) e a otimização: um quadro por chamada ao modelo.

    ``frames``: depois de quantos quadros o usuário aperta Ctrl+C."""

    def __init__(self, frames=10**9):
        self._turn = "screen"
        self._change = threading.Condition()
        self._frames = frames

    def give(self, to, wait_for=None):
        with self._change:
            if self._turn != "off":
                self._turn = to
            self._change.notify_all()
            if wait_for:
                self._change.wait_for(lambda: self._turn in (wait_for, "off"))

    def frame(self):
        self._frames -= 1
        if not self._frames:
            raise KeyboardInterrupt
        self.give("worker", wait_for="screen")

    def off(self):
        self.give("off")


def _module(frame):
    return frame.f_globals.get("__name__", "")


def _is_ours(name):
    return name.split(".")[0] in OURS


# ── Relógio, sorteio e identificadores ───────────────────────────────────────


def _sleep(seconds):
    if world.baton and threading.current_thread() is threading.main_thread():
        world.baton.frame()
    world.now += max(0.0, seconds)


class _DatetimeMeta(type):
    def __instancecheck__(cls, instance):
        return isinstance(instance, _REAL_DATETIME)


_REAL_DATETIME = datetime.datetime


class _Datetime(_REAL_DATETIME, metaclass=_DatetimeMeta):
    @classmethod
    def now(cls, tz=None):
        moment = _REAL_DATETIME.fromtimestamp(world.now, tz or datetime.UTC)
        return moment if tz else moment.replace(tzinfo=None)


def _uuid4():
    world.ids += 1
    return uuid.UUID(f"{world.ids:04x}{UUID_TAIL}")


class _Random(random.Random):
    def __init__(self, seed=None):
        super().__init__(random.getrandbits(32) if seed is None else seed)


def _patch_time():
    strftime = time.strftime
    time.time = time.perf_counter = lambda: world.now
    time.sleep = _sleep
    time.strftime = lambda fmt, when=None: strftime(fmt, time.gmtime(world.now) if when is None else when)
    datetime.datetime = _Datetime
    uuid.uuid4 = _uuid4
    random.Random = _Random


# ── Threads ──────────────────────────────────────────────────────────────────


class _Done(concurrent.futures.Future):
    """Já executada, na hora do ``submit``; se demorou mais que o limite, quem espera vê o limite estourar."""

    elapsed = 0.0

    def result(self, timeout=None):
        if timeout is not None and self.elapsed > timeout:
            raise TimeoutError
        return super().result()


class _Hung(concurrent.futures.Future):
    def result(self, timeout=None):
        world.now += max(0.0, timeout or 0.0)
        raise TimeoutError

    def cancel(self):
        return False


def _patch_threads():
    from concurrent.futures.thread import ThreadPoolExecutor

    submit = ThreadPoolExecutor.submit
    start, join = threading.Thread.start, threading.Thread.join

    def inline(self, fn, /, *args, **kwargs):
        if not _is_ours(name := _module(sys._getframe(1))) and not name.startswith("dspy"):
            return submit(self, fn, *args, **kwargs)
        if self._shutdown:
            raise RuntimeError("cannot schedule new futures after shutdown")
        future, began = _Done(), world.now
        try:
            future.set_result(fn(*args, **kwargs))
        except Hang:
            return _Hung()
        except Exception as error:
            future.set_exception(error)
        future.elapsed = world.now - began
        return future

    def watched(self):
        target = getattr(self, "_target", None)
        if _is_ours(getattr(target, "__module__", None) or ""):
            world.threads.append(self)
            if baton := world.baton:
                self._target = _with_baton(target, baton)
        start(self)

    def released(self, timeout=None):
        if world.baton and self in world.threads:
            world.baton.off()
        join(self, timeout)

    ThreadPoolExecutor.submit = inline
    threading.Thread.start = watched
    threading.Thread.join = released
    concurrent.futures.as_completed = lambda futures, timeout=None: iter(list(futures))


def _with_baton(target, baton):
    def run(*args, **kwargs):
        baton.give("screen", wait_for="worker")
        try:
            target(*args, **kwargs)
        finally:
            baton.off()

    return run


# ── Arquivos, rede e entrada do usuário ──────────────────────────────────────


def _patch_files():
    replace = os.replace

    def noted(source, target, **kwargs):
        replace(source, target, **kwargs)
        path = Path(target)
        if path.suffix in (".json", ".bak"):
            os.utime(path, (world.now, world.now))
            world.note("arquivo", path.as_posix(), path.read_text(encoding="utf-8"))

    os.replace = noted


def _patch_network():
    import socket

    connect = socket.socket.connect

    def local_only(self, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1", "localhost"):
            raise OSError("sem rede no gravador")
        return connect(self, address)

    socket.socket.connect = local_only


def _answer_prompt(prompt=""):
    sys.stdout.write(str(prompt))
    answer = world.answers.pop(0) if world.answers else ""
    world.note("digitado", answer)
    return answer


class Screen(io.TextIOBase):
    """``sys.stdout``/``sys.stderr`` que guarda o que foi escrito, na ordem das chamadas ao modelo."""

    encoding = "utf-8"

    def __init__(self, kind):
        self._kind = kind

    def reconfigure(self, **_options):
        pass

    def writable(self):
        return True

    def write(self, text):
        last = world.timeline[-1] if world.timeline else None
        if last and last[0] == self._kind:
            last[1] += text
        else:
            world.note(self._kind, text)
        return len(text)


# ── Embeddings ───────────────────────────────────────────────────────────────

# Palavras de mesmo sentido caem no mesmo conceito: a frase traduzida fica parecida com a original.
_CONCEPTS = {
    word: group[0]
    for group in (
        line.split()
        for line in """ask pergunte perguntar faça question questions pergunta perguntas
answer resposta responda respostas answers
wait espere aguarde waiting esperar
plan plano planos plans
decision decisão decisões decisions
never nunca jamais
always sempre
user usuário usuario
confirm confirme confirmar confirmação
file arquivo arquivos files
code código codigo codebase
write escreva escrever writing
use usar uses utilize
short curto curta curtas breve
message mensagem mensagens messages
summary resumo
test teste testes tests
error erro erros errors
before antes
after depois após
delete apague apagar remova remove
run execute rode executar
rule regra regras rules
must deve devem precisa
not não nao
all todos todas tudo every cada
one um uma único
interview entreviste entrevistar
understanding entendimento
shared comum compartilhado
list lista liste
review revise revisar revisão
security segurança
password senha senhas passwords
data dados
send envie enviar""".splitlines()
    )
    for word in group
}


class _Vectors:
    """O pedaço da interface do ``torch.Tensor`` que o projeto usa."""

    def __init__(self, array):
        self._array = array

    def cpu(self):
        return self

    def numpy(self):
        return self._array

    def tolist(self):
        return self._array.tolist()

    def item(self):
        return self._array.item()


def _embed(text):
    import numpy as np

    vector = np.zeros(384, dtype=np.float32)
    for word in re.findall(r"\w+", text.lower()):
        word = _CONCEPTS.get(word, word)
        for piece, weight in [(word, 2.0), (word[:5], 1.0), *((word[i : i + 3], 0.3) for i in range(len(word) - 2))]:
            digest = hashlib.sha256(piece.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % 384] += weight if digest[4] % 2 else -weight
    return vector / (float(np.linalg.norm(vector)) or 1.0)


def _sentence_transformers():
    import numpy as np

    class SentenceTransformer:
        def __init__(self, *_args, **_kwargs):
            pass

        def encode(self, texts, **_kwargs):
            return _Vectors(_embed(texts) if isinstance(texts, str) else np.stack([_embed(t) for t in texts]))

    def cos_sim(a, b):
        a, b = (np.asarray(x, dtype=np.float32).reshape(-1, 384) for x in (a, b))
        return _Vectors(np.array([[round(float((x * y).sum()), 5) for y in b] for x in a]))

    module = types.ModuleType("sentence_transformers")
    module.SentenceTransformer = SentenceTransformer
    module.util = types.SimpleNamespace(cos_sim=cos_sim)
    return module


# ── Modelo de IA ─────────────────────────────────────────────────────────────

KINDS = {
    "pedidos": "pedidos",
    "ataques": "ataques",
    "ideias": "ideias",
    "nova_instrucao": "reescrita",
    "vencedora": "juiz",
    "defeitos_encontrados": "nota_b",
    "manteve_regras_criticas": "nota_a",
}


def _complete(**request):
    import litellm

    messages = request.pop("messages")
    system, user = messages[0]["content"], messages[-1]["content"]
    kind = next(
        (k for field, k in KINDS.items() if f"[[ ## {field} ## ]]" in system or f'"{field}":' in system), "skill"
    )
    options = ", ".join(f"{k}={v!r}" for k, v in sorted(request.items()) if k not in ("cache", "headers"))
    entry = ["modelo", kind, options, [[m["role"], m["content"]] for m in messages]]
    world.timeline.append(entry)
    if world.baton and threading.current_thread() is not threading.main_thread():
        world.baton.give("screen", wait_for="worker")
    try:
        text = world.lm.reply(kind, system, user)
    except BaseException as error:
        entry.append(f"{type(error).__name__}: {error}")
        raise
    entry.append(text)
    return litellm.ModelResponse(
        model=request["model"],
        choices=[{"message": {"role": "assistant", "content": text}, "finish_reason": "stop", "index": 0}],
        usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
    )


# ── Instalação ───────────────────────────────────────────────────────────────


def install(home):
    """Troca as peças e importa o projeto. ``home``: pasta temporária, que vira a pasta atual."""
    import dotenv
    import dotenv.main

    load = dotenv.load_dotenv

    def only_inside_home(path=None, **options):
        return bool(path) and Path(path).resolve().is_relative_to(home.resolve()) and load(path, **options)

    dotenv.load_dotenv = dotenv.main.load_dotenv = only_inside_home
    for name in list(os.environ):
        if name.startswith(("MCTS_", "DRIFT_", "MODEL_", "API_", "DSPY_", "OPENAI_", "NVIDIA_", "LITELLM_", "ZAI_")):
            del os.environ[name]
    os.environ |= {"LITELLM_LOCAL_MODEL_COST_MAP": "True", "DSPY_CACHEDIR": str(home / "dspy"), "TQDM_DISABLE": "1"}
    os.environ |= {"API_KEY": "test", "MODEL_NAME": "falso"}

    import sqlite3  # noqa: F401  (registra os adaptadores com o datetime verdadeiro)

    import dspy
    import dspy.teleprompt  # noqa: F401
    import fastapi.testclient  # noqa: F401
    import litellm
    import loguru
    import pydantic  # noqa: F401
    import slowapi  # noqa: F401
    import sse_starlette.sse  # noqa: F401

    sys.modules["sentence_transformers"] = _sentence_transformers()
    litellm.completion = _complete
    _patch_time()
    _patch_threads()
    _patch_files()
    _patch_network()
    builtins.input = _answer_prompt
    sys.stdout, sys.stderr = Screen("tela"), Screen("erro")
    # O aviso normal traz o número da thread e as pastas do computador, que mudam de uma gravação para outra.
    threading.excepthook = lambda error: print(f"{error.exc_type.__name__}: {error.exc_value}", file=sys.stderr)
    os.chdir(home)
    sys.path.insert(0, str(ROOT))

    import src.config

    src.config._get_env_path = lambda: home / "env" / ".env"

    import src.infrastructure.logging_config

    src.infrastructure.logging_config.LOG_DIR = home / "logs"

    import src.api

    loguru.logger.remove()
    loguru.logger.add(_note_loguru, level="INFO", format="{message}", filter=lambda r: _is_ours(r["name"] or ""))
    _note_logging()
    return dspy, src.api.app


def _note_loguru(message):
    record = message.record
    world.note("registro", record["level"].name, re.sub(r"Job \d{6,}", "Job <objeto>", record["message"]))


def _note_logging():
    import logging

    class Handler(logging.Handler):
        def emit(self, record):
            if _is_ours(record.name):
                world.note("registro", record.levelname, str(record.msg), *map(str, record.args or ()))

    logging.getLogger().addHandler(Handler(logging.WARNING))


def forget(dspy):
    """Volta ao estado de um processo recém-aberto: cache e dono da configuração do DSPy, embeddings, contêiner."""
    from src.evaluators import check_preservation, semantic
    from src.infrastructure import container

    dspy.configure_cache(enable_disk_cache=False, enable_memory_cache=True)
    settings = sys.modules["dspy.dsp.utils.settings"]  # dspy.settings é o objeto, não o módulo
    settings.main_thread_config = copy.deepcopy(settings.DEFAULT_CONFIG)
    settings.config_owner_thread_id = settings.config_owner_async_task = None
    semantic._vectors.clear()
    check_preservation.cache_clear()
    container._container_instance = None
