"""Grava tudo o que o projeto mostra para fora, com um modelo de IA falso, para comparar antes e depois.

    python -m tests.reference.record PASTA [filtro] [--inteiro]

``tests/reference/data`` é a gravação do código de antes do enxugamento. Não grave por cima dela: o código
novo é que tem de sair igual (``tests/test_reference.py``). Os sorteios guardam só o resumo (sha256) da
gravação; ``--inteiro`` guarda também o conteúdo, para achar a diferença.
"""

import hashlib
import importlib.metadata
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import traceback
from pathlib import Path

from tests.reference import rules, scores
from tests.reference.world import forget, install, world

HERE = Path(__file__).resolve().parent
DRAWS = 60
DRAWN_PAIRS = 3000
PACKAGES = ("dspy", "litellm")
LONG_TEXT = 80
# O que muda a cada execução ou de um computador para outro; quase tudo é do que o DSPy escreve no terminal.
PASSING = re.compile(
    r"\d{4}/\d\d/\d\d \d\d:\d\d:\d\d(?= [A-Z]+ dspy)"  # hora do computador
    r"|(?<=\[)\d\d:\d\d<[^\]]*/s(?=\])"  # velocidade
    r"|<function \S+ at 0x\w+>"  # endereço na memória
    r"|(?<=input_keys=)\{[^}]*\}"  # ordem de um conjunto
    r"|(?:WinError|Errno) \d+\][^:]*(?=:)"  # erro do sistema, no idioma dele
)
# A barra de progresso cobre com espaços o texto anterior, quando ele era mais longo: depende da velocidade.
PADDING = re.compile(r"(?<=/s\]) +")
_ID = re.compile(r"([0-9a-f]{4})c0de(-c0de-4c0d-8c0d-c0dec0dec0de|c0de4c0d8c0dc0dec0dec0de)?")


def _sha(text):
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]


class Packer:
    """Troca identificadores por números em ordem de chegada e textos longos por uma referência a ``texts``."""

    def __init__(self, texts, home):
        self._texts = texts
        self._ids = {}
        self._home = str(home)

    def clean(self, text):
        text = text.replace(self._home, "<pasta>").replace(self._home.replace("\\", "\\\\"), "<pasta>")
        return _ID.sub(self._number, PASSING.sub("<passageiro>", PADDING.sub("", text)))

    def _number(self, found):
        number = self._ids.setdefault(found[1], len(self._ids) + 1)
        return f"id{number}" + ("" if not found[2] else "-inteiro" if found[2][0] == "-" else "-hex")

    def pack(self, value):
        if isinstance(value, str):
            return self._pack_text(self.clean(value))
        if isinstance(value, dict):
            return {self.clean(str(k)): self.pack(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.pack(v) for v in value]
        return value

    def _pack_text(self, text):
        if len(text) <= LONG_TEXT:
            return text
        parts = re.split(r"(?=\[\[ ## )", text)
        refs = [self._ref(part) for part in parts if part]
        return refs[0] if len(refs) == 1 else {"partes": refs}

    def _ref(self, text):
        if len(text) <= LONG_TEXT:
            return text
        key = _sha(text)
        self._texts[key] = text
        return f"@{key}"

    def exact(self, text):
        """O conteúdo legível, quando é JSON, com o resumo do texto exato do lado."""
        try:
            return {"sha": _sha(self.clean(text)), "json": self.pack(json.loads(text))}
        except ValueError:
            return self.pack(text)


def _last_writes(timeline):
    """De várias gravações seguidas do mesmo arquivo, só a última importa."""
    following = [*timeline[1:], [None, None]]
    return [e for e, after in zip(timeline, following, strict=True) if e[0] != "arquivo" or e[:2] != after[:2]]


def _event(entry, packer):
    kind, *details = entry
    if kind == "arquivo" and details[0].startswith("src/outputs/jobs/"):
        return [kind, packer.clean(details[0]), _sha(packer.clean(details[1]))]
    if kind == "arquivo":
        return [kind, packer.clean(details[0]), packer.exact(details[1])]
    return [kind, *packer.pack(details)]


def _database(path):
    with sqlite3.connect(path) as db:
        schema = [row[0] for row in db.execute("SELECT sql FROM sqlite_master ORDER BY name")]
        return {"esquema": schema, "linhas": [list(row) for row in db.execute("SELECT * FROM experiences ORDER BY id")]}


def _contents(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*")) if p.is_file()}


def _files(folder, before, packer):
    """Os arquivos criados ou mudados, e os apagados como ``null``."""
    after = {name: data for name, data in _contents(folder).items() if not name.endswith(("-wal", "-shm"))}
    found = {packer.clean(name): None for name in before if name not in after}
    for name, data in after.items():
        if name.endswith(".db"):
            found[name] = packer.pack(_database(folder / name))
        elif data != before.get(name):
            found[packer.clean(name)] = packer.exact(data.decode("utf-8"))
    return found


class Recorder:
    def __init__(self, target, wanted="", full=False):
        self._target = Path(target).resolve()
        self._wanted = wanted
        self._full = full
        self._texts = {}
        self._home = Path(tempfile.mkdtemp(prefix="referencia-")).resolve()
        world.home = self._home
        self._dspy, self._app = install(self._home)
        self._environment = dict(os.environ)

    def run(self):
        from fastapi.testclient import TestClient

        from tests.reference import scenarios

        for case in scenarios.COMMANDS:
            self._record("cli", case, None)
        draws = [scenarios.drawn(seed) for seed in range(DRAWS)]
        digests = {case.name: self._draw(case, None) for case in draws if case.command and self._wants(case.name)}
        with TestClient(self._app, base_url="http://127.0.0.1", raise_server_exceptions=False) as client:
            for case in scenarios.APP:
                self._record("app", case, client)
            for case in scenarios.HTTP:
                self._record("http", case, client)
            digests |= {c.name: self._draw(c, client) for c in draws if not c.command and self._wants(c.name)}
            for case in scenarios.LATER_APP:
                self._record("app", case, client)
            for case in scenarios.LATER_HTTP:
                self._record("http", case, client)
            later = [scenarios.drawn_composed(seed) for seed in scenarios.COMPOSED_DRAWS]
            digests |= {case.name: self._draw(case, client) for case in later if self._wants(case.name)}
        if self._wants("regras"):
            self._record_rules()
        if self._wants("notas"):
            self._write("notas", scores.current())
        self._write("sorteios", digests)
        self._write("textos", dict(sorted(self._texts.items())))
        self._write("versoes", {name: importlib.metadata.version(name) for name in PACKAGES})

    def _wants(self, name):
        return self._wanted in name

    def _record(self, folder, case, client):
        if self._wants(case.name):
            self._write(f"{folder}/{case.name}", self._play(case, client, self._texts))

    def _draw(self, case, client):
        texts = self._texts if self._full else {}
        record = self._play(case, client, texts)
        if self._full:
            self._write(f"sorteios/{case.name}", record)
        return _sha(json.dumps(record))

    def _play(self, case, client, texts):
        from tests.reference import scenarios

        folder = self._home / case.name
        for name, place in [("golden_set", "golden"), ("discovered_strategies", "strategies")]:
            (folder / "src/outputs" / place).mkdir(parents=True)
            shutil.copy(HERE / "inputs" / f"{name}.json", folder / "src/outputs" / place)
        os.chdir(folder)
        os.environ.clear()
        os.environ.update(self._environment | {k: str(v) for k, v in case.config.items()})
        shutil.rmtree(self._home / "env", ignore_errors=True)
        forget(self._dspy)
        world.reset(case.name)
        scenarios.prepare(case, client)
        before = _contents(folder)
        scenarios.play(case, client)
        world.join_threads()
        world.baton = None
        packer = Packer(texts, folder)
        events = [_event(entry, packer) for entry in _last_writes(world.timeline)]
        return {"acontece": events, "arquivos": _files(folder, before, packer)}

    def _record_rules(self):
        """Veredito e motivo, sem e com o modelo de embeddings; dos pares sorteados, só o resumo."""
        self._write("regras", [list(reasons) for reasons in _reasons(rules.known_pairs())])
        digests = [_sha("\n".join(reasons))[:8] for reasons in _reasons(rules.changed_pairs(DRAWN_PAIRS))]
        self._write("regras_sorteadas", [" ".join(digests[i : i + 20]) for i in range(0, len(digests), 20)])

    def _write(self, name, content):
        path = self._target / f"{name}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(_dump(content), encoding="utf-8", newline="\n")


def _reasons(pairs):
    from src.evaluators import preservation

    pairs = list(pairs)
    with_model = preservation.similarities
    found = []
    for similarities in (lambda texts, passages: None, with_model):
        preservation.check_preservation.cache_clear()
        preservation.similarities = similarities
        found.append([preservation.check_preservation(*pair).reason for pair in pairs])
    return zip(*found, strict=True)


def _dump(content):
    """JSON com um acontecimento, um arquivo ou um texto por linha."""

    def line(value):
        return json.dumps(value, ensure_ascii=False)

    def block(value):
        if isinstance(value, list):
            return "[\n" + ",\n".join(map(line, value)) + "\n]"
        if isinstance(value, dict):
            return "{\n" + ",\n".join(f"{line(k)}: {line(v)}" for k, v in value.items()) + "\n}"
        return line(value)

    if "acontece" in content:
        return "{\n" + ",\n".join(f"{line(k)}: {block(v)}" for k, v in content.items()) + "\n}\n"
    return block(content) + "\n"


def main():
    options = [a for a in sys.argv[1:] if a.startswith("--")]
    target, *wanted = [a for a in sys.argv[1:] if not a.startswith("--")]
    try:
        Recorder(target, *wanted, full="--inteiro" in options).run()
    except BaseException:
        traceback.print_exc(file=sys.__stderr__)
        os._exit(1)
    os._exit(0)  # o banco e as threads do app continuam abertos


if __name__ == "__main__":
    main()
