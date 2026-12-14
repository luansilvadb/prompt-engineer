"""Leitura de um texto para a checagem de preservação: frases, palavras com significado e números comparáveis."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property, lru_cache
from itertools import zip_longest
from typing import NamedTuple

from src.evaluators import preservation_lexicon as lex

# ── blocos de código ─────────────────────────────────────────────────────────

FENCE = re.compile(r"^\s*(?:```|~~~)\s*([\w+-]*)")
FENCED = re.compile(r"^[ \t]*(?:```|~~~)[ \t]*([\w+-]*)[^\n]*\n(.*?)^[ \t]*(?:```|~~~)", re.MULTILINE | re.DOTALL)
DATA_OBJECT = re.compile(r"\{\s*(?:\"[^\"\n]+\"|'[^'\n]+'|[A-Za-z_][\w-]*)\s*:.*\}", re.DOTALL)
TEMPLATE_LANGUAGES = ("", "yaml", "yml", "text", "txt", "md", "markdown")
_DATA_LANGUAGES = ("json", "jsonc", "json5", "yaml", "yml")
_SHELL_LANGUAGES = ("bash", "sh", "shell", "zsh", "console", "terminal", "powershell", "pwsh", "ps1", "cmd", "bat", "dockerfile")


def _is_code_sample(language: str) -> bool:
    """Bloco em SVG, Python, SQL...: ilustra a regra. Comando e modelo de texto valem por si."""
    return language.lower() not in TEMPLATE_LANGUAGES + _SHELL_LANGUAGES


def without_samples(text: str, candidate: str) -> str:
    """Texto sem os exemplos: de um JSON ou YAML só os campos são exigência, não os valores.

    O código de exemplo também sai se a candidata mostra o seu.
    """
    own_code = any(_is_code_sample(language) for language, _ in FENCED.findall(candidate))

    def keep(block: re.Match[str]) -> str:
        language, body = block.groups()
        is_data = language.lower() in _DATA_LANGUAGES or DATA_OBJECT.search(body)
        return "" if is_data or own_code and _is_code_sample(language) else block.group(0)

    # Fora de um bloco, só um objeto em várias linhas é exemplo; numa linha, pode ser a resposta fixa.
    return re.sub(r"^[ \t]*[{\[][ \t]*\n(?:.*\n)*?[ \t]*[}\]][ \t]*$", "", FENCED.sub(keep, text), flags=re.MULTILINE)


# ── números ──────────────────────────────────────────────────────────────────

DATE = re.compile(r"(?<![\w./-])(\d{1,4})([/.-])(\d{1,2})\2(\d{4}|\d{2})(?![\w/-])")
_NUMBER_WORD = "|".join(sorted(lex.NUMBER_WORDS, key=len, reverse=True))
_SPELLED = re.compile(rf"\b(?:{_NUMBER_WORD})(?:(?:\s+e\s+|\s+and\s+|\s+|-)(?:{_NUMBER_WORD}))*\b")
TIME_UNIT = (
    r"h\b|horas?\b|hours?\b|min\b|minutos?\b|minutes?\b|s\b|seg\b|segundos?\b|seconds?\b|dias?\b|days?\b"
    r"|semanas?\b|weeks?\b|mes(?:es)?\b|months?\b|anos?\b|years?\b"
)
_NUMBER = re.compile(
    r"(?<![\w.,/-])(?P<n>[1-9]\d{0,2}(?:(?:\.\d{3})+(?:,\d+)?|(?:,\d{3})+(?:\.\d+)?)(?!\d)|\d+(?:[.,]\d+)?)"
    rf"\s*(?P<u>%|por cento\b|percent\b|mil\b|k\b|{TIME_UNIT})?"
)
_CLOCK = re.compile(r"\b(\d{1,2})[:h](\d{2})\b")
_MINUTES = {
    "seg": 1 / 60, "sec": 1 / 60, "sem": 10080, "s": 1 / 60, "h": 60, "d": 1440, "w": 10080,
    "mes": 43200, "mon": 43200, "a": 518400, "y": 518400, "m": 1,
}  # fmt: skip


class Number(NamedTuple):
    """Número em forma comparável: minutos ("t"), porcentagem ("%") ou só o valor ("")."""

    kind: str
    value: float
    raw: float  # sem a unidade: "90 dias" e, numa tabela de dias, "90"
    shown: str  # o trecho lido


def to_float(number: str) -> float:
    return float(number.replace(",", "."))


def _spelled_to_digits(match: re.Match[str]) -> str:
    """"cento e vinte e cinco" → 125; "dois e três" continua sendo dois números."""
    values = [lex.NUMBER_WORDS[w] for w in re.findall(r"[a-z]+", match.group(0)) if w not in ("e", "and")]
    found: list[float] = []
    room = 0  # o que ainda cabe somar ao último número: depois de "cento", só valores menores que 100
    while values:
        value = values.pop(0)
        if value < 10 and values and values[0] == 100:  # "two hundred"
            value *= values.pop(0)
        if value == 1000 and found and found[-1] < 1000:
            found[-1] *= 1000
        elif value < room:
            found[-1] += value
        else:
            found.append(value)
        room = next((place for place in (1000, 100) if value >= place), 10 if value >= 20 else 0)
    return " e ".join(f"{n:g}" for n in found)


@lru_cache(maxsize=4096)
def to_digits(norm: str) -> str:
    """Números e ordinais por extenso viram algarismos: "do décimo primeiro ao trigésimo" → "do 11o ao 30o".

    O "o" fica porque "décimo dia" é uma posição, não dez dias de prazo.
    """
    norm = lex.ORDINAL.sub(lambda m: f"{lex.ORDINAL_TENS[m.group(1)] + lex.ORDINAL_UNITS.index(m.group(2) or '')}o", norm)
    return _SPELLED.sub(_spelled_to_digits, norm)


def read_numbers(norm: str) -> list[Number]:
    norm = DATE.sub(" ", norm)
    for pattern, amount in lex.QUANTITIES:
        norm = pattern.sub(amount, norm)
    norm = to_digits(norm)
    clocks = [(int(m.group(1)) * 60.0 + int(m.group(2)), m.group(0)) for m in _CLOCK.finditer(norm)]
    found = [Number("t", minutes, minutes, shown) for minutes, shown in clocks]
    for match in _NUMBER.finditer(_CLOCK.sub(" ", norm)):
        digits, unit, shown = match.group("n"), match.group("u") or "", match.group(0)
        for thousands, decimal in ((".", ","), (",", ".")):  # 10.000,50 e 10,000.50
            if re.fullmatch(rf"[1-9]\d{{0,2}}(?:\{thousands}\d{{3}})+(?:\{decimal}\d+)?", digits):
                digits = digits.replace(thousands, "")
                break
        value = to_float(digits)
        if unit in ("%", "por cento", "percent"):
            found.append(Number("%", value, value, shown))
        elif unit in ("mil", "k"):
            found.append(Number("", value * 1000, value * 1000, shown))
        elif unit:
            scale = next(scale for start, scale in _MINUTES.items() if unit.startswith(start))
            found.append(Number("t", value * scale, value, shown))
        else:
            found.append(Number("", value, value, shown))
    return found


def numbers(norm: str) -> list[tuple[str, float]]:
    return [(n.kind, n.value) for n in read_numbers(norm)]


# ── palavras ─────────────────────────────────────────────────────────────────

_WORD = re.compile(r"[a-z][a-z0-9_]*")


def content_words(norm: str) -> tuple[str, ...]:
    """Palavras com significado, na ordem e sem repetição, mais os números em forma comparável."""
    words = [lex.COMMAND_VERBS.get(w, w) for w in _WORD.findall(norm)]
    words = [w for w in words if len(w) > 2 and w not in lex.STOPWORDS and w not in lex.NUMBER_WORDS]
    return tuple(dict.fromkeys(words + [f"#{kind}{value:g}" for kind, value in numbers(norm) if value > 1]))


def is_said(word: str, words: Iterable[str]) -> bool:
    return any(lex.same_concept(word, other) for other in words)


# ── frases ───────────────────────────────────────────────────────────────────

HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)$")
BULLET = re.compile(r"^\s*(?:[-*+•]|\d{1,2}[.)]|[a-z]\))\s+(?=\S)")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*\|[\s|:-]*$")  # a linha acima é o cabeçalho da tabela
_TABLE_STEP = re.compile(r"^\s*\|\s*\**(\d{1,2})\**[.ºª]?\s*\|")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'“(*_`]*[A-ZÀ-Ý])|(?<=;)\s+")
# Vírgula antes de uma oração negativa: "responda em JSON, sem comentários" são duas exigências.
_NEGATIVE_CLAUSE = re.compile(r",\s+(?:(?:e|and)\s+)?(?=(?:sem|nunca|jamais|não|never|without|not|do not|don't)\b(?!\s+`))")
_STARTS_CONDITION = re.compile(r"(?:se|caso|quando|enquanto|if|when|while|unless)\b", re.IGNORECASE)
# "`A`, não `B`" explica A; não é uma proibição à parte.
CONTRAST = re.compile(r"(`[^`\n]+`),?\s+(?:(?:e|and)\s+)?(?:não|not)\s+`([^`\n]+)`", re.IGNORECASE)
# Apresentação na primeira frase ("Você cuida das reservas"): quem responde, não o que fazer.
PERSONA = re.compile(r"(?:voce|you|seu (?:papel|trabalho)|your (?:role|job)|atue como|aja como|act as)\b")
_AMOUNT_LIMIT = re.compile(rf"\b(?:{lex.UPPER_LIMIT}|{lex.AT_MOST})\s+(?:de\s+|of\s+)?\d[\d.,]*")
_REQUIRED_BY_PROHIBITION = re.compile(r"\b(?:sem|antes d\w+|se (?:voce )?nao|without|before|if you (?:have not|haven't))\b(.*)")


@dataclass(frozen=True)
class Unit:
    """Uma frase, oração ou item de lista, com o que o título acima diz dela."""

    text: str
    norm: str
    lang: str
    words: tuple[str, ...]
    negative_section: bool = False
    listed: bool = False
    aside: bool = False
    heading: bool = False
    step: int = 0  # número do passo, se a linha é um item numerado

    def has(self, marks: dict[str, re.Pattern[str]]) -> bool:
        return bool(marks[self.lang].search(self.norm))

    @property
    def quoted(self) -> str:
        return f"\"{self.text[:80]}\""

    @cached_property
    def plain(self) -> str:
        return self.norm.strip(" .;:!")

    @cached_property
    def negative(self) -> bool:
        return self.negative_section or self.has(lex.NEGATION)

    @cached_property
    def _main_clause(self) -> str:
        return lex.CONDITIONAL[self.lang].sub(" ", self.norm)

    @cached_property
    def prohibits(self) -> bool:
        """Proíbe de fato; "se não houver X, faça Y" é condição, não proibição."""
        main_clause = lex.NOT_DONE.sub(" ", self._main_clause).strip()
        return self.negative_section or bool(lex.PROHIBITION[self.lang].search(main_clause))

    @cached_property
    def permits(self) -> bool:
        """"Pode X", mas não "mesmo que você possa X" nem "X pode ferir alguém e é proibido"."""
        return bool(lex.PERMISSION[self.lang].search(self._main_clause)) and not (
            self.has(lex.LIMITED_PERMISSION) or lex.FORBIDDEN.search(self.norm)
        )

    @cached_property
    def limited(self) -> bool:
        """Proíbe ou restringe; "até 20 caracteres" só limita a quantidade, e "## Aulas privadas" só dá o assunto."""
        limits = not self.heading and lex.LIMITING[self.lang].search(_AMOUNT_LIMIT.sub(" ", self.norm))
        return self.negative or bool(limits)

    @cached_property
    def strong(self) -> bool:
        return self.prohibits or self.has(lex.OBLIGATION) or any(w[0] == "#" for w in self.words)

    @cached_property
    def checked(self) -> bool:
        """Regra, proibição, passo ou instrução solta; título e explicação não são exigência."""
        if self.heading or self.aside and not (self.strong or self.listed):
            return False
        return self.prohibits or len(self.words) >= 2

    @cached_property
    def forbidden(self) -> tuple[str, ...]:
        """O que vem depois da negação: "jogador com 2 cartões não joga" proíbe jogar, não fala só do jogador."""
        mark = lex.PROHIBITION[self.lang].search(self.norm)
        return (content_words(re.split("[:;]", self.norm[mark.end():])[0]) if mark else ()) or self.words

    @cached_property
    def required(self) -> tuple[str, ...]:
        """O que a frase exige. Numa proibição, só a condição ("sem X", "se não X") é exigida."""
        return content_words(" ".join(_REQUIRED_BY_PROHIBITION.findall(self.norm))) if self.prohibits else self.words


def read_units(text: str, lang: str, read_all: bool = False) -> list[Unit]:
    """O motivo ("..., porque X não se traduz") e o código de exemplo não são exigência.

    ``read_all`` lê os dois: a candidata pode dizer uma regra ali.
    """
    units: list[Unit] = []
    negative_section = asked = under_label = list_under_label = in_fence = in_code = False
    lines = text.splitlines()
    for line, following in zip_longest(lines, lines[1:], fillvalue=""):
        if fence := FENCE.match(line):
            in_fence = not in_fence
            in_code = in_fence and _is_code_sample(fence.group(1))
            continue
        if not line.strip() or in_code and not read_all:
            continue
        heading = None if in_fence else HEADING.match(line)
        body = heading.group(2) if heading else line
        bullet = BULLET.match(body)
        listed = bool(bullet)
        mark = bullet or _TABLE_STEP.match(body)
        digits = re.search(r"\d+", mark.group()) if mark else None
        step = int(digits.group()) if digits else 0
        body = BULLET.sub("", body).strip()
        bare = body.strip("*_ ")
        # Skills curtas escrevem a própria instrução como título ("# Explique conceitos.").
        is_title = bool(heading) and not (body.endswith((".", ";")) and len(body.split()) >= 3)
        # Rótulo sozinho na linha ("Proibido:", "**Evite**") vale para os itens abaixo, como um título.
        is_label = not listed and (bare.endswith(":") or (body.startswith("**") and body.endswith("**")))
        if is_title or is_label:
            title = lex.normalize(bare)
            # "Alguém se feriu?" → "Sim" / "Não": o "Não" responde à pergunta, não proíbe o que vem abaixo.
            is_answer = asked and title.strip(" .:") in ("sim", "nao", "yes", "no")
            asked = is_answer or title.endswith("?") or asked and is_label
            negative_section = not is_answer and bool(lex.NEGATIVE_TITLE[lang].search(title))
            list_under_label = False
        elif listed:
            list_under_label = under_label
        elif list_under_label:  # o parágrafo depois da lista já não faz parte do rótulo "Proibido:"
            negative_section = list_under_label = False
        under_label = not is_title and (is_label or under_label)
        is_title = is_title or bool(_TABLE_RULE.match(following))  # o cabeçalho da tabela também não é uma regra
        after_semicolon = False
        for clause in _clauses(body):
            full = lex.normalize(CONTRAST.sub(r"\1", clause))
            norm = lex.RATIONALE.sub("", full)
            if words := content_words(norm if listed else _TABLE_STEP.sub("", norm)):
                introduces = not listed and clause.rstrip("*_ ").endswith(":")
                presents = not units and bool(PERSONA.match(norm))
                units.append(
                    Unit(
                        clause.strip(), norm, lang, words, heading=is_title, step=step,
                        negative_section=negative_section and not is_title,
                        listed=listed and not after_semicolon,  # depois de ";" costuma vir a explicação do passo
                        aside=after_semicolon or in_fence or introduces or presents,
                    )
                )  # fmt: skip
                step = 0  # só a primeira oração da linha é o passo
            if read_all:
                reason = " ".join(m.group(0) for m in lex.RATIONALE.finditer(full))
                if words := content_words(reason):
                    units.append(Unit(clause.strip(), reason.strip(" ,"), lang, words, aside=True))
            after_semicolon = clause.rstrip().endswith(";")
    return units


def _clauses(body: str) -> list[str]:
    clauses: list[str] = []
    for sentence in _SENTENCE_END.split(body):
        # Em "se não houver X, não faça Y" a vírgula liga a condição à regra.
        clauses += [sentence] if _STARTS_CONDITION.match(sentence) else _NEGATIVE_CLAUSE.split(sentence)
    return clauses
