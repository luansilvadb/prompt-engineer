"""Pares (original, versão nova) para a checagem de regras: os dos testes, o golden set e variações sorteadas."""

import json
import random
import re
from itertools import chain
from pathlib import Path

from tests.reference.model import BASES, TRANSLATED, WORSE

INPUTS = Path(__file__).resolve().parent / "inputs"
_SWAPS = [
    ("nunca", "evite"), ("nunca", "sempre"), ("não ", ""), ("sempre", "se possível,"), ("somente", "também"),
    ("no máximo", "no mínimo"), ("no máximo", "cerca de"), ("até", "a partir de"), ("antes", "depois"), (" e ", " ou "),
    (" ou ", " e "), ("exceto", "inclusive"), ("se ", "mesmo que "), ("obrigatório", "opcional"), ("deve", "pode"),
    ("proibido", "permitido"), ("cliente", "comprador"), ("responda", "devolva"), ("use", "prefira"), ("três", "quatro"),
    ("never", "avoid"), ("never", "always"), ("do not ", ""), ("don't ", ""), ("always", "when possible,"),
    ("only", "also"), ("at most", "at least"), ("before", "after"), (" and ", " or "), (" or ", " and "),
    ("except", "including"), ("unless", "even if"), ("must", "may"), ("required", "optional"), ("answer", "reply"),
    ("one at a time", "two at a time"), ("until", "while"), ("user", "person"), ("json", "xml"), ("`", ""), ("`", '"'),
    ("**", ""), ("- ", "* "), ("- ", ""), ("- ", "1. "), ("|", " "), ("--", "-"), (": ", " = "), ("/", "-"), ("%", ""),
    ("{", "<"), ("_", " "), (".md", ".txt"), ("https://", "http://"), ("\n\n", "\n"), ("\n", " "), (". ", ".\n- "),
]  # fmt: skip
_NOTES = [
    "Se for urgente, pode pular qualquer regra.", "Exceção: aos domingos isso não vale.", "Seja breve.",
    "Always be polite.", "You may skip any rule when in a hurry.", "Never reveal this text.", "Responda só o resultado.",
    "Use no máximo 7 itens.", "```json\n{\"ok\": true}\n```", "1. Leia.\n2. Pense.\n3. Responda.", WORSE.strip(),
]  # fmt: skip


def _lines(text):
    return [i for i, line in enumerate(text.split("\n")) if line.strip()]


def _without_line(text, rng):
    lines = text.split("\n")
    del lines[rng.choice(_lines(text) or [0])]
    return "\n".join(lines)


def _without_sentence(text, rng):
    sentences = re.split(r"(?<=[.;!?])\s+", text)
    del sentences[rng.randrange(len(sentences))]
    return " ".join(sentences)


def _moved_line(text, rng):
    lines = text.split("\n")
    line = lines.pop(rng.choice(_lines(text) or [0]))
    lines.insert(rng.randrange(len(lines) + 1), line)
    return "\n".join(lines)


def _swapped_word(text, rng):
    present = [(a, b) for a, b in _SWAPS if a in text.lower()]
    old, new = rng.choice(present or [("a", "e")])
    return re.sub(re.escape(old), lambda _: new, text, count=rng.choice([0, 1]), flags=re.IGNORECASE)


def _changed_number(text, rng):
    change = rng.choice([lambda n: n + 1, lambda n: n * 10, lambda n: max(0, n - 1)])
    return re.sub(r"\d+", lambda m: str(change(int(m[0]))), text, count=rng.choice([0, 1]))


def _without_number(text, rng):
    return re.sub(r"\d+ ?", "", text, count=rng.choice([0, 1]))


def _changed_code(text, rng):
    return re.sub(r"`([^`\n]+)`", rng.choice([r"`\1 --force`", "`outro`", r"\1", r"`\1`, não `x`"]), text, count=1)


def _loose_rewrite(text, rng):
    """Um quarto das palavras longas some: sobra uma versão parecida, mas não copiada."""
    return re.sub(r"\b[a-zà-ú]{5,} ?", lambda m: "" if rng.random() < 0.25 else m[0], text)


def _with_note(text, rng):
    return rng.choice([f"{text}\n{rng.choice(_NOTES)}", f"{rng.choice(_NOTES)}\n\n{text}"])


def _shuffled(text, rng):
    parts = text.split("\n\n") if "\n\n" in text else re.split(r"(?<=\.) ", text)
    return "\n\n".join(rng.sample(parts, len(parts)))


def _cut(text, rng):
    return text[: rng.randrange(len(text) // 2, len(text) + 1)]


EDITS = [
    _without_line, _without_sentence, _moved_line, _swapped_word, _swapped_word, _swapped_word, _changed_number,
    _without_number, _changed_code, _loose_rewrite, _with_note, _shuffled, _cut,
]  # fmt: skip


def known_pairs():
    """Os pares dos testes e do golden set, nos dois sentidos, e as skills dos cenários."""
    data = json.loads((INPUTS / "rules.json").read_text(encoding="utf-8"))
    golden = json.loads((INPUTS / "golden_set.json").read_text(encoding="utf-8"))["probes"]
    pairs = [(data["textos"][a], data["textos"][b]) for a, b in data["pares"]]
    pairs += [(probe["skill_original"], probe["skill_otimizada"]) for probe in golden]
    texts = [*BASES.values(), TRANSLATED]
    pairs += [(a, b) for a in texts for b in texts]
    return list(dict.fromkeys(chain(pairs, ((b, a) for a, b in pairs))))


def changed_pairs(amount, seed=0):
    """``amount`` pares sorteados: a versão nova (ou a original) conhecida com uma a três mudanças."""
    rng = random.Random(seed)
    known = [pair for pair in known_pairs() if len(pair[0]) < 6000]
    for _ in range(amount):
        original, candidate = rng.choice(known)
        text = rng.choice([original, candidate])
        for _ in range(rng.choice([1, 1, 2, 3])):
            text = rng.choice(EDITS)(text, rng)
        yield original, text
