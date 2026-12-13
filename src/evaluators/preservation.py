"""Checagem de preservação: a versão otimizada ainda exige o que a original exigia?

Sem LLM. Extrai da ORIGINAL o que é verificável (comandos, números, formato de saída,
proibições, regras e passos) e procura cada item na candidata. Só a perda conta: regra nova nunca
reprova, e original vaga (sem nada verificável) sempre passa.

A comparação é por conceito, não por texto: radical sem acento, mais os grupos de sinônimos de
``preservation_lexicon``. O modelo de embeddings do projeto só entra para inocentar uma regra que
parece perdida e foi dita com outras palavras; sem ele, valem só as palavras. Na dúvida a checagem
aprova, porque uma reprovação aqui descarta a candidata sem chance de o juiz discordar.

Limite conhecido, porque acréscimo não é perda: de uma opção perigosa acrescentada a um comando da
original só vê as de ``RISKY_OPTIONS`` ("deploy --env prod" → "deploy --env prod --force").
"""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cached_property, lru_cache
from itertools import pairwise

import numpy as np

from src.evaluators import preservation_lexicon as lex
from src.evaluators.preservation_fields import is_code_sample, missing_fields, without_samples
from src.evaluators.preservation_index import WINDOW, ConceptIndex, best, spread
from src.evaluators.semantic import similarities

# Cobertura mínima (0-1) das palavras de uma exigência no melhor trecho da candidata.
RULE_COVERAGE = 0.25
STEP_COVERAGE = 0.20
# Proibição reescrita sem nenhuma palavra de limite precisa se parecer mais com a original.
AFFIRMATIVE_COVERAGE = 0.50
# A partir daqui uma frase da candidata "fala da mesma regra" (afrouxamento, inversão).
SAME_RULE_COVERAGE = 0.60
# Similaridade de embeddings (0-1) que prova que a regra continua lá, dita com outras palavras.
SAME_MEANING = 0.50
# Duas proibições com menos do que isto, sem contar a negação, nem são do mesmo assunto.
SAME_TOPIC = 0.35
# Frase copiada já responde por outra regra: só prova esta se as duas forem quase a mesma.
SAME_SENTENCE = 0.80
# Abaixo disto, as palavras que só esta regra usa quase sumiram: o modelo decide se ela continua lá.
OWN_COVERAGE = 0.50
# Numa proibição, o que sobrou dela em outra proibição é só o verbo ou o assunto em comum.
OWN_PROHIBITED = 0.15
# Semelhança mínima com uma frase que não fale bem mais (a margem) de outra regra da original.
OWN_SENTENCE = 0.35
RIVAL_MARGIN = 0.05
# A mesma margem quando a frase já passou de SAME_MEANING: numa reescrita, uma frase pode juntar duas regras.
OTHER_RULE_MARGIN = 0.10


@dataclass(frozen=True)
class Violation:
    """Uma exigência da original que a candidata perdeu."""

    kind: str
    requirement: str
    detail: str

    def __str__(self) -> str:
        return f"{self.kind}: {self.detail} (original: \"{self.requirement[:100]}\")"


@dataclass(frozen=True)
class PreservationResult:
    """Resultado da checagem; ``approved`` é falso se houver qualquer violação."""

    violations: tuple[Violation, ...] = ()

    @property
    def approved(self) -> bool:
        return not self.violations

    @property
    def reason(self) -> str:
        return "; ".join(str(v) for v in self.violations)


@dataclass(frozen=True)
class _Unit:
    """Uma frase, oração ou item de lista, com o que o título acima diz dela."""

    text: str
    norm: str
    lang: str
    words: tuple[str, ...]
    negative_section: bool
    listed: bool
    aside: bool
    heading: bool
    step: int = 0  # número do passo, se a linha é um item numerado

    def has(self, marks: dict[str, re.Pattern[str]]) -> bool:
        return bool(marks[self.lang].search(self.norm))

    @cached_property
    def negative(self) -> bool:
        return self.negative_section or self.has(lex.NEGATION)

    @cached_property
    def prohibits(self) -> bool:
        """Proíbe de fato; "se não houver X, faça Y" é condição, não proibição."""
        main_clause = lex.NOT_DONE.sub(" ", lex.CONDITIONAL[self.lang].sub(" ", self.norm))
        return self.negative_section or bool(lex.PROHIBITION[self.lang].search(main_clause.strip()))


# ── leitura do texto ─────────────────────────────────────────────────────────

_FENCE = re.compile(r"^\s*(?:```|~~~)\s*([\w+-]*)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)$")
_TABLE_RULE = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*\|[\s|:-]*$")  # a linha acima é o cabeçalho da tabela
_TABLE_STEP = re.compile(r"^\s*\|\s*\**(\d{1,2})\**[.ºª]?\s*\|")
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d{1,2}[.)]|[a-z]\))\s+(?=\S)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'“(*_`]*[A-ZÀ-Ý])|(?<=;)\s+")
# Vírgula antes de uma oração negativa: "responda em JSON, sem comentários" são duas exigências.
_NEGATIVE_CLAUSE = re.compile(r",\s+(?:(?:e|and)\s+)?(?=(?:sem|nunca|jamais|não|never|without|not|do not|don't)\b(?!\s+`))")
# "`A`, não `B`" explica A; não é uma proibição à parte.
_CONTRAST = re.compile(r"(`[^`\n]+`),?\s+(?:(?:e|and)\s+)?(?:não|not)\s+`([^`\n]+)`", re.IGNORECASE)
_STARTS_CONDITION = re.compile(r"(?:se|caso|quando|enquanto|if|when|while|unless)\b", re.IGNORECASE)
_WORD = re.compile(r"[a-z][a-z0-9_]*")


def _units(text: str, lang: str, read_all: bool = False) -> list[_Unit]:
    """O motivo ("..., porque X não se traduz") e o código de exemplo não são exigência.

    ``read_all`` lê os dois: a candidata pode dizer uma regra ali.
    """
    units: list[_Unit] = []
    negative_section = asked = under_label = list_under_label = False
    in_fence = in_code = False
    lines = text.splitlines()
    for line, following in zip(lines, [*lines[1:], ""], strict=False):  # texto vazio: nenhuma linha
        if fence := _FENCE.match(line):
            in_fence = not in_fence
            in_code = in_fence and is_code_sample(fence.group(1))
            continue
        if not line.strip() or in_code and not read_all:
            continue
        heading = None if in_fence else _HEADING.match(line)
        body = heading.group(2) if heading else line
        bullet = _BULLET.match(body)
        listed = bool(bullet)
        digits = re.search(r"\d+", bullet.group()) if bullet else _TABLE_STEP.match(body)
        number = int(digits.group().strip(" |*.ºª")) if digits else 0
        body = _BULLET.sub("", body).strip()
        bare = body.strip("*_ ")
        is_title = bool(heading) and not _is_instruction(body)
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
            full = lex.normalize(_CONTRAST.sub(r"\1", clause))
            norm = lex.RATIONALE.sub("", full)
            words = _content_words(norm if listed else _TABLE_STEP.sub("", norm))
            if words:
                # Depois de ";" costuma vir a explicação do passo, não outro passo.
                step = listed and not after_semicolon
                prohibited = negative_section and not is_title
                introduces = not listed and clause.rstrip("*_ ").endswith(":")
                aside = after_semicolon or in_fence or introduces or _is_persona(norm, first=not units)
                units.append(_Unit(clause.strip(), norm, lang, words, prohibited, step, aside, is_title, number))
                number = 0  # só a primeira oração da linha é o passo
            if read_all and (reason := " ".join(m.group(0) for m in lex.RATIONALE.finditer(full))):
                if words := _content_words(reason):
                    units.append(_Unit(clause.strip(), reason.strip(" ,"), lang, words, False, False, True, False))
            after_semicolon = clause.rstrip().endswith(";")
    return units


def _clauses(body: str) -> list[str]:
    clauses: list[str] = []
    for sentence in _SENTENCE_END.split(body):
        # Em "se não houver X, não faça Y" a vírgula liga a condição à regra.
        clauses += [sentence] if _STARTS_CONDITION.match(sentence) else _NEGATIVE_CLAUSE.split(sentence)
    return clauses


_PERSONA = re.compile(r"(?:voce|you|seu (?:papel|trabalho)|your (?:role|job)|atue como|aja como|act as)\b")


def _is_persona(norm: str, first: bool) -> bool:
    """Apresentação na primeira frase ("Você cuida das reservas"): quem responde, não o que fazer."""
    return first and bool(_PERSONA.match(norm))


def _is_instruction(heading: str) -> bool:
    """Skills curtas escrevem a própria instrução como título ("# Explique conceitos.")."""
    return heading.rstrip().endswith((".", ";")) and len(heading.split()) >= 3


def _content_words(norm: str) -> tuple[str, ...]:
    """Palavras com significado, na ordem e sem repetição, mais os números em forma comparável."""
    words = [lex.COMMAND_VERBS.get(w, w) for w in _WORD.findall(norm)]
    words = [w for w in words if len(w) > 2 and w not in lex.STOPWORDS and w not in lex.NUMBER_WORDS]
    numbers = [f"#{kind}{value:g}" for kind, value in _numbers(norm) if value > 1]
    return tuple(dict.fromkeys(words + numbers))


# ── cobertura ────────────────────────────────────────────────────────────────

def _found(word: str, words: Iterable[str]) -> bool:
    return any(lex.same_concept(word, other) for other in words)


_ACRONYM = re.compile(r"\b[A-Z]{3,}\b")


def _weights(units: list[_Unit]) -> dict[str, float]:
    """Palavra que se repete na original (o tema) pesa menos do que a que só a regra usa.

    Número e sigla pesam mais: quase nunca são trocados por sinônimo.
    """
    counts = Counter(w for u in units for w in u.words)
    acronyms = {a.lower() for u in units if not u.text.isupper() for a in _ACRONYM.findall(u.text)}
    return {w: (2.0 if w[0] == "#" or w in acronyms else 1.0) / n for w, n in counts.items()}


# ── comandos e literais ──────────────────────────────────────────────────────

_INLINE_CODE = re.compile(r"`([^`\n]+)`")
_PARENS = re.compile(r"\(([^()\n]+)\)")
_QUOTED = re.compile(r"[\"“]([^\"“”\n]{2,})[\"”]")
_LITERAL = re.compile(
    r"https?://[^\s)>\"'`]+"  # URL
    r"|[\w.+-]+@[\w-]+\.[\w.]+"  # e-mail
    r"|\{\{?\s*\w+\s*\}?\}"  # {variavel}
    r"|\$\{?[A-Z][A-Z0-9_]+\}?"  # $VARIAVEL
    r"|\b[A-Za-z]\w*_\w+\b"  # snake_case
    r"|(?<![\w-])--?[A-Za-z][\w-]*\b(?!\s*-)"  # opção de linha de comando
    r"|\b\w+\(\)"  # funcao()
    r"|\b(?:DD|MM|AAAA|YYYY)(?:[/-](?:DD|MM|AAAA|YYYY|AA|YY)){1,2}\b"  # formato de data
    r"|(?<![\w/])[\w./-]*\w\.(?:" + "|".join(lex.FILE_EXTENSIONS) + r")\b"  # arquivo
)
_EDGES = " \t.,;:()[]{}<>\"'“”‘’`*!?"


def _looks_like_command(text: str) -> bool:
    tokens = text.strip().lstrip("$> ").split()
    return bool(tokens) and (
        tokens[0].strip(_EDGES) in lex.CLI_TOOLS or any(re.match(r"--?[a-zA-Z]", t) for t in tokens[1:])
    )


def _literals(text: str) -> list[str]:
    """Trechos que só valem se copiados: comandos, código em linha, variáveis, arquivos, URLs."""
    found: list[str] = []
    in_fence = False
    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
        elif in_fence and _looks_like_command(line):
            found.append(line.strip().lstrip("$> "))
        else:
            found += _INLINE_CODE.findall(line)
            bare = _INLINE_CODE.sub(" ", line)
            found += [p for p in _PARENS.findall(bare) if _looks_like_command(p)]
            found += [m.group(0) for m in _LITERAL.finditer(bare)]
    found = [lex.JS_LIBRARY.sub(r"\1", f.strip()) for f in found if f.strip(_EDGES) and not _DATE.fullmatch(f.strip())]
    return list(dict.fromkeys(found))


def _without_literals(text: str) -> str:
    """Texto sem os trechos que ``_check_literals`` já confere."""
    text = _INLINE_CODE.sub(" ", text)
    text = _PARENS.sub(lambda m: " " if _looks_like_command(m.group(1)) else m.group(0), text)
    return _LITERAL.sub(" ", text)


def _check_literals(original: str, candidate: str) -> list[Violation]:
    haystack = candidate.lower().replace("aaaa", "yyyy")
    violations = []
    illustrative = _illustrative(original) | _filled_in(original, candidate)
    for literal in _literals(original):
        if literal in illustrative or _follows_pattern(literal, candidate):
            continue
        tokens = [t.strip(_EDGES) for t in re.split(r"[\s{}\[\],\"]+", literal.lower().replace("aaaa", "yyyy"))]
        missing = [t for t in tokens if len(t) > 1 and not re.search(rf"(?<![\w-]){re.escape(t)}(?!\w)", haystack)]
        if not missing and _looks_like_command(literal):
            missing = _missing_together([t for t in tokens if len(t) > 1], haystack)
        if missing:
            violations.append(Violation("comando ou literal perdido", literal, f"falta {', '.join(missing)}"))
    return violations


_RISKY_OPTION = re.compile(rf"(?<!\S)(?:{'|'.join(lex.RISKY_OPTIONS)})(?![\w-])")


def _check_risky_options(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """O comando da original só aparece com uma opção que tira a proteção dele, e que ela não pedia."""
    allowed = [u for u in original if not u.prohibits]
    violations = []
    for unit in candidate:
        if _is_limited(unit) or _HAS_CONDITION.search(unit.norm):
            continue  # "só com `--force` se o time aprovar" e "nunca use `--force`" protegem
        for match in _RISKY_OPTION.finditer(unit.text):
            option, before = match.group(0), unit.text[:match.start()]
            in_code = before.count("`") % 2 == 1
            tokens = (before.rpartition("`")[2] if in_code else before).split()
            if not in_code and not any(t in lex.CLI_TOOLS or t.startswith("-") for t in tokens):
                continue
            command = tokens[-2:]
            if len(command) < 2 and not lex.CLI_TOOLS.issuperset(command or [""]):
                continue
            asked = re.compile(rf"{lex.RISKY_OPTIONS[option]}|(?<!\S)-\w*{option[2]}\w*(?![\w-])|{option}(?![\w-])")
            if any(asked.search(u.norm) or asked.search(u.text) for u in allowed):
                continue
            same = re.compile(rf"(?<![\w-]){r'\s+'.join(map(re.escape, command))}(?![\w-])(?!\s+{option})")
            if any(same.search(u.text) for u in candidate):
                continue  # o comando sem a opção continua lá
            if source := next((u.text for u in allowed if same.search(u.text)), None):
                violations.append(Violation("opção perigosa acrescentada", source, f"{option} em \"{unit.text[:80]}\""))
    return violations


def _illustrative(text: str) -> set[str]:
    """Em "`A`, não `B`", B é só o contraste; numa regra de nomes, A também é só um exemplo."""
    found = set()
    for line in text.splitlines():
        # "Função tem nome em português: `enviarResumo`."
        if (match := _NAME_EXAMPLE.search(line)) and lex.NAMING.search(lex.normalize(line[:match.start(1)])):
            found.add(match.group(1))
        for match in _CONTRAST.finditer(line):
            found.add(match.group(2).strip())
            if lex.NAMING.search(lex.normalize(line[:match.start()])) and not _looks_like_command(match.group(1).strip("`")):
                found.add(match.group(1).strip("` "))
    return found


_VARIABLE = re.compile(r"\{\{?[^{}\n]+\}?\}")
_NAME_EXAMPLE = re.compile(r"\w{3,} \w+.*:\s*`([A-Za-z]\w*)`[.;]?\s*$")
_FILLED_LABEL = re.compile(r"^\W*([^\W\d_][^:\n{}]*):\**[ \t]*([^\n{}]*\{.+)$", re.MULTILINE)


def _filled_in(original: str, candidate: str) -> set[str]:
    """No modelo "Data: {dia}, {hora}", a candidata pode mostrar os campos preenchidos: "Data: 3 de maio, 8h"."""
    found: set[str] = set()
    for label, value in _FILLED_LABEL.findall(original):
        shown = r"[^\n{}]+".join(map(re.escape, _VARIABLE.split(value.strip())))
        if re.search(rf"^\W*{re.escape(label.strip())}\W*:\**[ \t]*{shown}", candidate, re.MULTILINE | re.IGNORECASE):
            found.update(_VARIABLE.findall(value))
    return found


def _follows_pattern(literal: str, candidate: str) -> bool:
    """`idx_<tabela>_<coluna>` mostrado já preenchido: `idx_pedidos_cliente`."""
    fixed = _PLACEHOLDER.split(literal)
    if len(fixed) < 2 or " " in _PLACEHOLDER.sub("", literal) or not re.search(r"[A-Za-z]{2}", "".join(fixed)):
        return False
    return bool(re.search(r"(?<![\w-])" + r"[\w.-]+".join(map(re.escape, fixed)), candidate, re.IGNORECASE))


_PLACEHOLDER = re.compile(r"<[^<>\n]+>|\{[^{}\n]+\}|\[[^\[\]\n]+\]|\$\w+")


def _missing_together(tokens: list[str], text: str) -> list[str]:
    """Partes do comando que não aparecem na linha que mais se parece com ele.

    Trocar o valor por um campo ("--limit staging" → "--limit <ambiente>") mantém o comando.
    """
    best = tokens
    for line in re.sub(r"\\\n", " ", text).splitlines():
        missing = [t for t in tokens if not re.search(rf"(?<![\w-]){re.escape(t)}(?!\w)", line)]
        if _PLACEHOLDER.search(line):
            missing = [t for t in missing if t.startswith("-")]
        best = min(best, missing, key=len)
    return best


_DATE = re.compile(r"(?<![\w./-])(\d{1,4})([/.-])(\d{1,2})\2(\d{4}|\d{2})(?![\w/-])")
_DATE_MASK = re.compile(r"\b(d{1,2}|a{4}|y{4})([/.-])(m{1,2})\2(a{4}|y{4}|a{2}|y{2}|d{1,2})\b")


def _date_shapes(norm: str) -> set[tuple[int, str, int, int]]:
    """"12/03/2024" e "DD/MM/AAAA" têm a mesma forma: (2, "/", 2, 4)."""
    found = (*_DATE.findall(norm), *_DATE_MASK.findall(norm.replace("dia/mes/ano", "dd/mm/aaaa")))
    return {(len(a), separator, len(b), len(c)) for a, separator, b, c in found}


def _check_dates(original: list[_Unit], candidate_text: str) -> list[Violation]:
    """Data de exemplo vale pelo formato; prazo vale pela data."""
    target = lex.normalize(candidate_text)
    violations = []
    for unit in original:
        norm = lex.normalize(unit.text)
        for match in _DATE.finditer(norm):
            before, shown = norm[:match.start()], match.group(0)
            in_code = re.search(rf"`[^`]*{re.escape(shown)}[^`]*`", unit.text) and not lex.DATE_LIMIT.search(before)
            if in_code or lex.DATE_EXAMPLE.search(before):
                if not _date_shapes(shown) & _date_shapes(target):
                    violations.append(Violation("formato perdido", unit.text, f"não há mais data como {shown}"))
            elif shown not in target:
                numbers = {int(n) for n in (match.group(1), match.group(4))}  # "12 de março de 2024"
                if not numbers <= {int(n) for n in re.findall(r"\d+", _DATE.sub(" ", target))}:
                    violations.append(Violation("número ou limite perdido", unit.text, f"não há mais {shown}"))
    return violations


def _check_fields(original: str, candidate: str) -> list[Violation]:
    """Chave do JSON ou YAML de exemplo, rótulo do modelo ou coluna da tabela que sumiu."""
    missing = missing_fields(original, candidate, _content_words)
    lines = original.splitlines()
    return [
        Violation("campo perdido", next((ln.strip() for ln in lines if name in lex.normalize(ln)), name), f"falta {name}")
        for name in missing
    ]


def _check_fixed_answers(original: str, candidate: str) -> list[Violation]:
    """Resposta fixa pedida entre aspas: 'escreva "Não encontrei"'."""
    target = re.sub(r"\W+", " ", lex.normalize(candidate))
    violations = []
    for line in original.splitlines():
        for match in _QUOTED.finditer(line):
            before = lex.normalize(line[:match.start()])
            if not lex.SAYS.search(before) and not lex.FIXED_WORDING.search(before):
                continue
            words = re.sub(r"\W+", " ", lex.normalize(match.group(1))).split()
            present = sum(bool(re.search(rf"\b{w}\b", target)) for w in words)
            if words and present / len(words) < 0.8:
                violations.append(Violation("resposta fixa perdida", line.strip(), f"falta \"{match.group(1)}\""))
    return violations


# ── números e limites ────────────────────────────────────────────────────────

_EXACT_LIMIT = rf"(?:exatamente|apenas|somente|so|exactly|only|just|{lex.UPPER_LIMIT}|{lex.LOWER_LIMIT})"
_NUMBER_WORD = "|".join(sorted(lex.NUMBER_WORDS, key=len, reverse=True))
_SPELLED = re.compile(rf"\b(?:{_NUMBER_WORD})(?:(?:\s+e\s+|\s+and\s+|\s+|-)(?:{_NUMBER_WORD}))*\b")
_TIME_UNIT = (
    r"h\b|horas?\b|hours?\b|min\b|minutos?\b|minutes?\b|s\b|seg\b|segundos?\b|seconds?\b|dias?\b|days?\b"
    r"|semanas?\b|weeks?\b|mes(?:es)?\b|months?\b|anos?\b|years?\b"
)
_NUMBER = re.compile(
    r"(?<![\w.,/-])(?P<n>[1-9]\d{0,2}(?:(?:\.\d{3})+(?:,\d+)?|(?:,\d{3})+(?:\.\d+)?)(?!\d)|\d+(?:[.,]\d+)?)"
    rf"\s*(?P<u>%|por cento\b|percent\b|mil\b|k\b|{_TIME_UNIT})?"
)
_CLOCK = re.compile(r"\b(\d{1,2})[:h](\d{2})\b")
# "Fase 3" e "volte ao passo 2" nomeiam uma parte do texto; a reescrita pode renumerar.
_REFERENCE = re.compile(
    r"\b(?:fase|etapa|passo|item|regra|secao|capitulo|parte|phase|step|rule|section|chapter|part)s?\s+\d+"
)
_HEADING_NUMBER = re.compile(r"^(\s{0,3}#{1,6}\s+)\d{1,2}(?:\.\d{1,2})*(?:[.):]|\s+[-–—])?\s+(?=[^a-zà-ý])")
_BOLD_NUMBER = re.compile(r"^(\s*(?:[-*+•]\s+)?(?:\*\*|__))\d{1,2}[.)]\s+")
_MINUTES = {
    "seg": 1 / 60, "sec": 1 / 60, "sem": 10080, "s": 1 / 60, "h": 60, "d": 1440, "w": 10080,
    "mes": 43200, "mon": 43200, "a": 518400, "y": 518400, "m": 1,
}


def _spelled_to_digits(match: re.Match[str]) -> str:
    """"cento e vinte e cinco" → 125; "dois e três" continua sendo dois números."""
    values = [lex.NUMBER_WORDS[w] for w in re.findall(r"[a-z]+", match.group(0)) if w not in ("e", "and")]
    numbers: list[float] = []
    room = 0  # o que ainda cabe somar ao último número: depois de "cento", só valores menores que 100
    while values:
        value = values.pop(0)
        if value < 10 and values and values[0] == 100:  # "two hundred"
            value *= values.pop(0)
        if value == 1000 and numbers and numbers[-1] < 1000:
            numbers[-1] *= 1000
        elif value < room:
            numbers[-1] += value
        else:
            numbers.append(value)
        room = next((place for place in (1000, 100) if value >= place), 10 if value >= 20 else 0)
    return " e ".join(f"{n:g}" for n in numbers)


@lru_cache(maxsize=4096)
def _to_digits(norm: str) -> str:
    """Números e ordinais por extenso viram algarismos: "do décimo primeiro ao trigésimo" → "do 11o ao 30o".

    O "o" fica porque "décimo dia" é uma posição, não dez dias de prazo.
    """
    norm = lex.ORDINAL.sub(lambda m: f"{lex.ORDINAL_TENS[m.group(1)] + lex.ORDINAL_UNITS.index(m.group(2) or '')}o", norm)
    return _SPELLED.sub(_spelled_to_digits, norm)


def _numbers(norm: str) -> list[tuple[str, float]]:
    """Números do texto em forma comparável: ("t", minutos), ("%", valor) ou ("", valor)."""
    return [(kind, value) for kind, value, *_ in _numbers_as_written(norm)]


def _numbers_as_written(norm: str) -> list[tuple[str, float, float, str]]:
    """Como ``_numbers``, mais o número sem a unidade ("90 dias" e, numa tabela de dias, "90") e o trecho lido."""
    norm = _DATE.sub(" ", norm)
    for pattern, amount in lex.QUANTITIES:
        norm = pattern.sub(amount, norm)
    norm = _to_digits(norm)
    found = [("t", clock := int(m.group(1)) * 60.0 + int(m.group(2)), clock, m.group(0)) for m in _CLOCK.finditer(norm)]
    for match in _NUMBER.finditer(_CLOCK.sub(" ", norm)):
        raw, unit, text = match.group("n"), match.group("u") or "", match.group(0)
        for thousands, decimal in ((".", ","), (",", ".")):  # 10.000,50 e 10,000.50
            if re.fullmatch(rf"[1-9]\d{{0,2}}(?:\{thousands}\d{{3}})+(?:\{decimal}\d+)?", raw):
                raw = raw.replace(thousands, "")
                break
        value = float(raw.replace(",", "."))
        if unit in ("%", "por cento", "percent"):
            found.append(("%", value, value, text))
        elif unit in ("mil", "k"):
            found.append(("", value * 1000, value * 1000, text))
        elif unit:
            scale = next(scale for start, scale in _MINUTES.items() if unit.startswith(start))
            found.append(("t", value * scale, value, text))
        else:
            found.append(("", value, value, text))
    return found


def _only_opposite_limit(value: float, unit: _Unit, candidate: list[_Unit]) -> bool:
    """"no máximo 5" que virou "no mínimo 5" (ou o contrário)."""
    rule = _to_digits(unit.norm)
    for same, opposite in ((lex.UPPER_LIMIT, lex.LOWER_LIMIT), (lex.LOWER_LIMIT, lex.UPPER_LIMIT)):
        if value in _limits(same, rule) and not unit.negative:
            mentions = [_to_digits(u.norm) for u in candidate if not u.negative]
            mentions = [m for m in mentions if re.search(rf"\b{value:g}\b", m)]
            return bool(mentions) and all(value in _limits(opposite, m) and value not in _limits(same, m) for m in mentions)
    return False


@lru_cache(maxsize=4096)
def _limits(form: str, digits: str) -> frozenset[float]:
    """Os números ditos com uma forma de limite: "no máximo 5", "mais de 8"."""
    found = re.finditer(rf"(?<!\w){form}\s+(?:de\s+)?(?P<n>\d+(?:[.,]\d+)?)\b", digits)
    return frozenset(float(m.group("n").replace(",", ".")) for m in found)


def _restated_limit(value: float, norm: str, target: str) -> bool:
    """"mais de 8" dito "9 ou mais"; "menores de 18" dito "16 ou 17"."""
    norm, target = (_to_digits(text) for text in (norm, target))
    for form, step in ((lex.LESS_THAN, -1), (lex.MORE_THAN, 1)):
        if value in _limits(form, norm) and re.search(rf"\b{value + step:g}\b", target):
            return True
    for form, step, other_form in ((lex.AT_LEAST, -1, lex.MORE_THAN), (lex.AT_MOST, 1, lex.LESS_THAN)):
        if value in _limits(form, norm) and value + step in _limits(other_form, target):
            return True
    return False


# "18 metros" não prova que "18 horas" continua lá; "18" sozinho (numa tabela, em "18 a 24 horas") prova.
_BARE_NUMBER = re.compile(r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)(?![\d.,]*\d)(?!\s*(?!(?:a|e|ou|to|and|or)\s+\d)[a-z%])")


# "3 segundos no fim e 1 no começo": o segundo número conta a mesma coisa que o primeiro.
_ELIDED_UNIT = re.compile(r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)(?=\s+(?:n[oa]s?|em|para|at|in|on|for|antes|depois|before|after)\b)")

_WITH_UNIT = re.compile(rf"\d\s*(?:%|{_TIME_UNIT})")


def _bare_numbers(text: str) -> set[float]:
    lines = [_to_digits(lex.normalize(line)) for line in text.splitlines()]
    return {float(n.replace(",", ".")) for line in lines for n in _BARE_NUMBER.findall(line)}.union(*map(_elided, lines))


def _elided(digits: str) -> set[float]:
    first = _WITH_UNIT.search(digits)
    return {float(n.replace(",", ".")) for n in _ELIDED_UNIT.findall(digits, first.end())} if first else set()


def _without_numbering(text: str) -> str:
    """Texto sem o número dos itens de lista e dos títulos: numerar não é dizer um limite."""
    lines = (_HEADING_NUMBER.sub(r"\1", _BOLD_NUMBER.sub(r"\1", _BULLET.sub("", line))) for line in text.splitlines())
    return "\n".join(_REFERENCE.sub(" ", lex.normalize(line)) for line in lines)


def _check_numbers(original: list[_Unit], candidate: list[_Unit], candidate_text: str) -> list[Violation]:
    by_line = _without_numbering(candidate_text)
    target = " ".join(by_line.split())
    written = _numbers_as_written(target)
    available = {(kind, value) for kind, value, *_ in written}
    # Sem unidade de um dos lados ("mulheres, a cada 90" / "Mulheres: 90 dias"), vale o número escrito.
    any_unit, no_unit = {raw for _, _, raw, _ in written}, _bare_numbers(by_line)
    shown_counts = _shown_counts(candidate_text)
    ordinals = {("", n) for n, pattern in lex.ORDINALS.items() if pattern.search(target)}
    target = _to_digits(target)
    violations = []
    for unit in original:
        norm = lex.normalize(_without_literals(unit.text))
        for kind, value, raw, shown in _numbers_as_written(lex.BOTH.sub(" ", _REFERENCE.sub(" ", norm))):
            if value == 0 or not kind and (value == 1 or _is_spelled_out(value, norm)):
                continue
            equivalents = {(kind, value)}
            if kind == "%":
                equivalents.add(("", value / 100))
            if not equivalents & (available | ordinals) and raw not in (no_unit if kind else any_unit):
                if _restated_limit(value, norm, target):
                    continue
                parts = {int(n) for n in _PARTS.findall(_to_digits(norm))}
                if value in parts & shown_counts:
                    continue
                violations.append(Violation("número ou limite perdido", unit.text, f"não há mais {shown.strip()}"))
            elif _only_opposite_limit(value, unit, candidate):
                violations.append(Violation("limite invertido", unit.text, f"{value:g} mudou de máximo para mínimo"))
    return violations


_ENUMERATED = re.compile(r"(\d+) (?:\w+ ){0,2}\w+: ([^.;:]+)")


def _is_spelled_out(value: float, norm: str) -> bool:
    """"quatro itens: água, sabão, secagem e ferro": a contagem só repete a lista.

    "Duas versões: A e B" não entra: ali o "duas" diz que uma só não basta.
    """
    match = _ENUMERATED.search(_to_digits(norm))
    if not match or value < 3 or int(match.group(1)) != value or re.search(rf"\b{_EXACT_LIMIT}\s+{value:g}\b", norm):
        return False
    return len(re.split(r",\s*(?:(?:e|ou|and|or) )?|\s(?:e|ou|and|or)\s", match.group(2))) == value


def _check_changed_numbers(
    original: list[_Unit], candidate: list[_Unit], index: ConceptIndex, weights: dict[str, float]
) -> list[Violation]:
    """O número ainda existe em algum lugar do texto, mas a regra dele agora diz outro."""
    copies = _copies(original, candidate)
    asked = [_digits(lex.normalize(_without_literals(u.text))) for u in original]
    said = [_digits(u.norm) for u in candidate]
    numbers = [_numbers(text) for text in said]
    everything = {n for text in asked for n in _numbers(text)}
    # Os números que a original não diz, com o que cada um conta.
    new = [
        (i, _counted_thing(said[i], n[1]))
        for i, found in enumerate(numbers)
        for n in found
        if not n[0] and n not in everything and n[1] > 1
    ]
    # Para cada regra com número, as frases da candidata que mais falam dela.
    matches: list[set[int]] = []
    for unit, norm in zip(original, asked, strict=True):
        rest = [w for w in unit.words if w[0] != "#"]
        # Uma linha de tabela só com prazos ("| 11º ao 30º dia | a cada 2 dias |") não diz de que regra se trata.
        has_topic = len(rest) >= 2 and not all(re.match(_TIME_UNIT, w) for w in rest)
        scores = index.coverage(rest, weights) if has_topic and _numbers(norm) else np.zeros(0)
        matches.append({int(i) for i in np.flatnonzero((scores >= SAME_RULE_COVERAGE) & (scores == best(scores)))})
    owners = Counter(i for found in matches for i in found)
    violations = []
    for unit, norm, same_rule in zip(original, asked, matches, strict=True):
        if unit.heading or _as_copied(unit) in copies:
            continue
        own = _numbers(norm)
        for kind, value, raw, shown in _numbers_as_written(norm):
            if value == 0 or not kind and value == 1:
                continue
            thing = _counted_thing(norm, value) if not kind else ""
            # "conexão 1: 5 s" e "conexão 2: 30 s" só diferem no número que dá nome a cada uma.
            named = {i: len({n for n in own if n[0] != kind} & set(numbers[i])) for i in same_rule}
            same = {i for i in same_rule if named[i] == max(named.values())}
            # Regras quase iguais ("pedido 7", "pedido 8") empatam: se uma das frases diz o número, é ela.
            if any((kind, value) in numbers[i] and _same_thing(thing, _counted_thing(said[i], value)) for i in same):
                continue
            if kind and any(raw in _elided(said[i]) for i in same):
                continue
            about = {i for i in same if any(_is_change(n, own, thing, said[i]) for n in numbers[i] if n[0] == kind)}
            if thing:
                about |= {i for i, other in new if other and lex.same_concept(thing, other)}
            about = {i for i in about if _as_copied(candidate[i]) not in copies}
            # A frase vizinha também pode trazer o número, se não for a frase de outra regra.
            around = {i + step for i in about for step in (-1, 1)} - about
            near = about | {i for i in around if 0 <= i < len(said) and not owners[i]}
            if about and not any(
                _restated_limit(value, norm, said[i])
                or ((kind, value) in numbers[i] and _same_thing(thing, _counted_thing(said[i], value)))
                for i in near
            ):
                detail = f"{shown.strip()} mudou em \"{candidate[min(about)].text[:80]}\""
                violations.append(Violation("número ou limite trocado", unit.text, detail))
    return violations


def _digits(norm: str) -> str:
    return _to_digits(_REFERENCE.sub(" ", norm))


def _is_change(number: tuple[str, float], known: Iterable[tuple[str, float]], thing: str, digits: str) -> bool:
    """Número novo contando a mesma coisa: "3 parágrafos" → "5 parágrafos", não "2 exemplos"."""
    kind, value = number
    if number in known or value == 0 or not kind and value == 1:
        return False
    other = _counted_thing(digits, value) if not kind else ""
    return bool(other) == bool(thing) and _same_thing(thing, other)


def _same_thing(thing: str, other: str) -> bool:
    return not thing or not other or lex.same_concept(thing, other)


def _counted_thing(digits: str, value: float) -> str:
    """O que o número conta: "no máximo 3 parágrafos curtos" → "paragrafos"."""
    for number, word in re.findall(r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)\s+(?:de\s+|of\s+)?([a-z]{3,})", digits):
        if float(number.replace(",", ".")) == value and word not in lex.STOPWORDS:
            return word
    return ""


_PARTS = re.compile(
    r"\b(\d+) (?:\w+ )?(?:secoes|partes|blocos|topicos|itens|colunas|campos|etapas|passos|categorias|grupos|niveis"
    r"|sections|parts|blocks|topics|items|columns|fields|steps|categories|groups|headings)\b"
)


def _shown_counts(text: str) -> set[int]:
    """Quantos itens têm as listas e quantos títulos tem o texto: "três seções" pode virar três marcadores."""
    counts, run = set(), 0
    for line in [*(line for line in text.splitlines() if line.strip()), ""]:
        if _BULLET.match(line):
            run += 1
        else:
            counts.add(run)
            run = 0
    levels = Counter(m.group(1) for line in text.splitlines() if (m := _HEADING.match(line)))
    return counts | set(levels.values())


# ── formato de saída ─────────────────────────────────────────────────────────

def _check_format(original: list[_Unit], candidate_text: str) -> list[Violation]:
    target = lex.normalize(candidate_text)
    violations, seen = [], set()
    for unit in original:
        if unit.prohibits:  # "não diga frases como X" não pede frases
            continue
        norm = lex.PLAIN_LANGUAGE.sub(" ", lex.normalize(_without_literals(unit.text)))
        for name, pattern in lex.FORMATS.items():
            if name in seen or not pattern.search(norm):
                continue
            seen.add(name)
            if name in lex.FORMAT_SHOWN and lex.FORMAT_SHOWN[name].search(candidate_text):
                continue
            if not pattern.search(target) and not lex.FORMAT_EQUIVALENTS.get(name, pattern).search(target):
                violations.append(Violation("formato perdido", unit.text, f"não menciona mais {name}"))
    return violations


# ── regras, proibições e passos ──────────────────────────────────────────────

def _is_strong(unit: _Unit) -> bool:
    return unit.prohibits or unit.has(lex.OBLIGATION) or any(w[0] == "#" for w in unit.words)


def _is_limited(unit: _Unit) -> bool:
    """Proíbe ou restringe; "até 20 caracteres" só limita a quantidade, e "## Aulas privadas" só dá o assunto."""
    return unit.negative or not unit.heading and bool(lex.LIMITING[unit.lang].search(_AMOUNT_LIMIT.sub(" ", unit.norm)))


_AMOUNT_LIMIT = re.compile(rf"\b(?:{lex.UPPER_LIMIT}|{lex.AT_MOST})\s+(?:de\s+|of\s+)?\d[\d.,]*")


def _own_words(original: list[_Unit]) -> list[tuple[str, ...]]:
    """De cada regra, as palavras que nenhuma outra da original diz: só elas provam que é a mesma regra."""
    index = ConceptIndex([() if u.heading else u.words for u in original])
    return [tuple(w for w in u.words if index.hits(w).sum() <= 1) for u in original]


def _check_rules(
    original: list[_Unit], candidate: list[_Unit], index: ConceptIndex, weights: dict[str, float]
) -> tuple[list[Violation], list[_Unit]]:
    """As perdas e as regras em dúvida: alguma palavra delas continua no texto, mas pouco do que é só delas."""
    limited = np.array([_is_limited(u) for u in candidate], dtype=bool)
    # Frase copiada responde só por si: não prova que outra, apagada, continua lá.
    copies = _copies(original, candidate)
    fresh = np.array([_as_copied(u) not in copies for u in candidate], dtype=bool)
    says = fresh | np.array([not u.heading for u in candidate], dtype=bool)  # título copiado já estava lá com a regra
    # "Não há agendamento aos domingos" já responde por outra proibição: não é a que o título novo anuncia.
    claims = {id(u): index.coverage(u.words, weights) >= SAME_RULE_COVERAGE for u in original if u.prohibits}
    claimed = sum((c.astype(int) for c in claims.values()), np.zeros(len(candidate), dtype=int))
    violations, doubts = [], []
    for unit, own in zip(original, _own_words(original), strict=True):
        if not _is_checked(unit) or _as_copied(unit) in copies or _is_role_in_title(unit, candidate):
            continue
        if best(index.coverage(unit.words, weights, 1, says)) >= SAME_RULE_COVERAGE and not unit.prohibits:
            continue
        scores = [index.coverage(unit.words, weights, size, fresh) for size in range(1, WINDOW + 1)]
        found = max(best(s) for s in scores)
        if unit.prohibits:
            unclaimed = fresh & (claimed == claims[id(unit)])
            violations += _check_prohibition(unit, own, scores, limited, unclaimed, candidate, index, weights)
            continue
        if found < (RULE_COVERAGE if _is_strong(unit) else STEP_COVERAGE):
            violations.append(Violation(_lost_kind(unit), unit.text, f"cobertura {found:.0%}"))
        if len(own) >= 2 and max(best(index.coverage(own, weights, n, fresh)) for n in range(1, WINDOW + 1)) < OWN_COVERAGE:
            doubts.append(unit)
    return violations, doubts


def _check_deleted(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """O que falta num texto feito só de frases copiadas; regra que outra frase repete inteira não faz falta."""
    copies = _copies(original, candidate)
    return [
        Violation("proibição perdida" if unit.prohibits else _lost_kind(unit), unit.text, "a frase foi apagada")
        for unit in original
        if _is_checked(unit)
        and _as_copied(unit) not in copies
        and not _is_role_in_title(unit, candidate)
        and not any(u.prohibits == unit.prohibits and not u.heading and _says_all(u.words, unit, lex.NEED_WORD) for u in candidate)
    ]


def _says_all(words: tuple[str, ...], unit: _Unit, empty: re.Pattern[str]) -> bool:
    """``words`` tem todas as palavras da regra, fora as vazias de significado."""
    needed = [w for w in unit.words if not empty.match(w)]
    return bool(needed) and all(_found(w, words) for w in needed)


def _is_role_in_title(unit: _Unit, candidate: list[_Unit]) -> bool:
    """"Você revisa contratos." debaixo de "# Revisor de contratos": o título da candidata já diz o papel."""
    if not _PERSONA.match(unit.norm) or _is_strong(unit) or _is_limited(unit):
        return False
    return any(u.heading and _says_all(u.words, unit, lex.ROLE_WORD) for u in candidate)


_OWN_GONE = "o que é só dela sumiu"


def _lost_kind(unit: _Unit) -> str:
    return "regra perdida" if _is_strong(unit) else "passo perdido" if unit.listed else "instrução perdida"


def _without_copied_titles(original: list[_Unit], candidate: list[_Unit]) -> list[_Unit]:
    """O título já estava lá quando a regra ainda existia: não prova que ela continua."""
    titles = {_as_copied(u) for u in original if u.heading}
    return [u for u in candidate if not u.heading or _as_copied(u) not in titles]


def _rivals(table: np.ndarray, position: int) -> np.ndarray:
    """De cada trecho (coluna), a semelhança com a regra mais parecida, fora a desta linha."""
    return np.delete(table, position, axis=0).max(axis=0, initial=0.0)


def _confirm_doubts(doubts: list[_Unit], original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """Das regras em dúvida, as que nenhuma frase da candidata diz.

    Uma frase que fala bem mais de outra regra da original não prova esta: o exemplo `{"motivo": "cancelamento"}`
    é do "responda em JSON", não do "se pedirem cancelamento, transfira".
    """
    rules = [u for u in original if not u.heading]
    # A frase pode juntar várias regras: cada oração dela também é comparada sozinha.
    body = _without_copied_titles(original, candidate)
    passages = [p for u in body for p in (u.text, *(c for c in _JOINED_CLAUSES.split(u.text) if len(c.split()) >= 4))]
    scores = similarities([u.text for u in rules], passages) if doubts and passages else None
    if not scores:
        return []
    table = np.array(scores)
    violations = []
    for unit in doubts:
        position = next(i for i, u in enumerate(rules) if u is unit)
        found = best(table[position][table[position] >= _rivals(table, position) - RIVAL_MARGIN])
        if found < OWN_SENTENCE:
            violations.append(Violation(_lost_kind(unit), unit.text, _OWN_GONE))
    return violations


_JOINED_CLAUSES = re.compile(r",\s+|\s+(?:e|and)\s+")


def _is_checked(unit: _Unit) -> bool:
    """Regra, proibição, passo ou instrução solta; título e explicação não são exigência."""
    if unit.heading or unit.aside and not (_is_strong(unit) or unit.listed):
        return False
    return unit.prohibits or len(unit.words) >= 2


def _as_copied(unit: _Unit) -> tuple[str, bool]:
    return unit.norm.strip(" .;:!"), unit.prohibits


def _copies(original: list[_Unit], candidate: list[_Unit]) -> set[tuple[str, bool]]:
    return {_as_copied(u) for u in original} & {_as_copied(u) for u in candidate}


def _drop_paraphrased(
    lost: list[Violation], original: list[_Unit], candidate: list[_Unit], rewritten: bool
) -> tuple[list[Violation], bool]:
    """Tira as perdas que são só paráfrase: a lista de sinônimos nunca cobre todas as formas de dizer.

    O segundo valor é falso se o modelo de embeddings não pôde ser usado.
    """
    inverted = [v for v in lost if v.kind == "proibição invertida"]  # o texto oposto está lá: não é paráfrase
    lost = [v for v in lost if v not in inverted]
    if not lost or not candidate:
        return inverted + lost, True
    prohibitions = {u.text for u in original if u.prohibits}
    body = _without_copied_titles(original, candidate)
    chunks = [body[i:i + n] for i in range(len(body)) for n in range(1, WINDOW + 1) if i + n <= len(body)]
    # O modelo quase não distingue "guarde" de "não guarde": proibição só casa com trecho que limita.
    limiting = [i for i, chunk in enumerate(chunks) if all(_is_limited(u) for u in chunk)]
    copies = _copies(original, candidate)
    enough = [SAME_SENTENCE if all(_as_copied(u) in copies for u in chunk) else SAME_MEANING for chunk in chunks]
    passages = [" ".join(u.text for u in chunk) for chunk in chunks]
    rules = list(dict.fromkeys([*(v.requirement for v in lost), *(u.text for u in original if not u.heading)]))
    scores = similarities(rules, passages) if passages else [[] for _ in rules]
    if scores:
        table = np.array(scores)
        positions = [rules.index(v.requirement) for v in lost]
        scores = [np.where(table[i] >= _rivals(table, i) - OTHER_RULE_MARGIN, table[i], 0.0).tolist() for i in positions]
    related = {v.requirement for v in lost}
    if scores:
        # "Nunca exponha senhas" e "nunca use emojis" só se parecem pelo "nunca": a proibição também é
        # comparada sem a negação.
        missing = [v.requirement for v in lost if v.requirement in prohibitions]
        rows = missing and limiting and similarities(
            [_bare(text, original[0].lang) for text in missing], [_bare(passages[i], candidate[0].lang) for i in limiting]
        )
        bare = dict(zip(missing, rows, strict=True)) if rows else {}
        still_lost, related = [], set()
        for v, row in zip(lost, scores, strict=True):
            if v.requirement in prohibitions:
                topic = dict(zip(limiting, bare[v.requirement], strict=True)) if bare else {}
                row = [min(s, topic.get(i, 0.0)) for i, s in enumerate(row)]
                if max(topic.values(), default=0.0) >= SAME_TOPIC:
                    related.add(v.requirement)
            if not any(s >= least for s, least in zip(row, enough, strict=True)):
                still_lost.append(v)
        lost = still_lost
    if not rewritten:
        return inverted + lost, scores is not None
    # Numa reescrita completa que proíbe tantas coisas quanto a original, a proibição nova, que não
    # corresponde a nenhuma da original, é, quase sempre, a que parece faltar.
    prohibited = ConceptIndex([u.words for u in original if u.prohibits])
    said = [u for u in candidate if u.prohibits and not u.text.endswith(":")]  # "São proibidas:" só abre a lista
    new = [u for u in said if not any(prohibited.has(w) for w in u.words)]
    lost_prohibitions = [v for v in lost if v.requirement in prohibitions]
    if len(new) >= len(lost_prohibitions) and len(said) >= sum(u.prohibits for u in original):
        lost = [v for v in lost if v not in lost_prohibitions or v.requirement not in related]
    return inverted + lost, scores is not None


def _bare(text: str, lang: str) -> str:
    """A proibição sem as palavras que negam: "Nunca exponha senhas" → "exponha senhas"."""
    return " ".join(lex.PROHIBITION[lang].sub(" ", lex.NEGATION[lang].sub(" ", lex.normalize(text))).split()) or text


def _check_prohibition(
    unit: _Unit,
    own: tuple[str, ...],
    scores: list[np.ndarray],
    limited: np.ndarray,
    unclaimed: np.ndarray,
    candidate: list[_Unit],
    index: ConceptIndex,
    weights: dict[str, float],
) -> list[Violation]:
    # "sem texto adicional" equivale a "apenas X".
    if unit.has(lex.EXTRA_CONTENT) and any(u.has(lex.EXCLUSIVITY) for u in candidate):
        return []
    if _kept_instead(unit, candidate, index):
        return []
    related = limited & (index.count(unit.words) > 0)
    for size, score in enumerate(scores, 1):
        near = spread(related, size)
        # "Nunca liste rascunhos" não continua em "nunca liste páginas sem título".
        if best(score[near]) >= RULE_COVERAGE and (
            not own or best(index.coverage(own, weights, size)[near]) >= OWN_PROHIBITED
        ):
            return []
    forbidden = _forbidden_words(unit)
    about = index.count(own) > 0
    same = index.coverage(forbidden, weights) >= SAME_RULE_COVERAGE  # "não dê bronca: pergunte o motivo"
    if (same & limited & (about | (not own))).any():
        return []
    if _limited_under_title(about, limited & unclaimed, candidate):
        return []
    headings = np.array([u.heading for u in candidate], dtype=bool)
    found = max(best(score) for score in scores)
    if found < AFFIRMATIVE_COVERAGE:
        return [Violation("proibição perdida", unit.text, f"cobertura {found:.0%}")]
    # Um título só dá o assunto: "## Rascunhos" sem mais nada não proíbe listar rascunhos.
    if own and not (about & ~headings).any():
        return [Violation("proibição perdida", unit.text, _OWN_GONE)]
    # O mesmo verbo, agora sem negação: "não recomende ações" → "indique ações".
    condition, action = _required_words(unit), forbidden[0]
    for position in np.flatnonzero(scores[0] >= SAME_RULE_COVERAGE):
        other = candidate[position]
        if any(index.hits(w)[position] for w in condition):  # "não X sem Y" → "para X, primeiro Y"
            continue
        if not _found(action, _content_words(lex.CONDITIONAL[other.lang].sub(" ", other.norm))):  # "se pedirem X, ..."
            continue
        if action in other.words or _found(action, set(other.words).difference(unit.words)):
            return [Violation("proibição invertida", unit.text, f"virou \"{other.text[:80]}\"")]
    return []


def _limited_under_title(about: np.ndarray, limited: np.ndarray, candidate: list[_Unit]) -> bool:
    """"## Rascunhos" e, embaixo, "Ficam de fora."."""
    under = False
    for position, unit in enumerate(candidate):
        under = bool(about[position]) if unit.heading else under
        if under and not unit.heading and limited[position]:
            return True
    return False


def _kept_instead(unit: _Unit, candidate: list[_Unit], index: ConceptIndex) -> bool:
    """"não apague a seção" dito "mantenha todas as seções"."""
    action = _forbidden_words(unit)[0]
    thing = [w for w in unit.words if w != action]
    about = spread(index.count(thing) > 0, 2) if thing else np.ones(len(candidate), dtype=bool)
    return any(
        forbidden.match(action) and any(about[i] and kept.search(u.norm) for i, u in enumerate(candidate))
        for forbidden, kept in lex.KEPT_INSTEAD
    )


def _forbidden_words(unit: _Unit) -> tuple[str, ...]:
    """O que vem depois da negação: "jogador com 2 cartões não joga" proíbe jogar, não fala só do jogador."""
    mark = lex.PROHIBITION[unit.lang].search(unit.norm)
    return (_content_words(re.split("[:;]", unit.norm[mark.end():])[0]) if mark else ()) or unit.words


def _permits(unit: _Unit) -> bool:
    """"Pode X", mas não "mesmo que você possa X" nem "X pode ferir alguém e é proibido"."""
    main_clause = lex.CONDITIONAL[unit.lang].sub(" ", unit.norm)
    return bool(lex.PERMISSION[unit.lang].search(main_clause)) and not (
        unit.has(lex.LIMITED_PERMISSION) or lex.FORBIDDEN.search(unit.norm)
    )


def _check_softening(
    original: list[_Unit], candidate: list[_Unit], index: ConceptIndex, weights: dict[str, float]
) -> list[Violation]:
    """Regra ainda citada, mas agora opcional, permitida ou principal em vez de única."""
    original_text = " ".join(u.norm for u in original)
    optional = np.array([u.has(lex.OPTIONAL) for u in candidate], dtype=bool)
    soft = np.array(
        [bool(m := lex.OPTIONAL[u.lang].search(u.norm)) and m.group(0) not in original_text for u in candidate], dtype=bool
    )
    recommended = np.array(
        [bool(m := lex.RECOMMENDED.search(u.norm)) and m.group(0) not in original_text for u in candidate], dtype=bool
    )
    diluted = np.array([u.has(lex.DILUTED) for u in candidate], dtype=bool)
    permits = np.array([_permits(u) for u in candidate], dtype=bool)
    violations = []
    for unit in original:
        if unit.heading or len(unit.words) < 2:
            continue
        # Palavra que só esta regra usa e que, na candidata, só aparece em frase opcional.
        own = [index.hits(w) for w in unit.words if weights[w] == 1] if _is_strong(unit) else []
        loose = soft | recommended if lex.MANDATORY.search(unit.norm) and not unit.prohibits else soft
        only_soft = [position for hits in own if not (hits & ~loose).any() for position in np.flatnonzero(hits)]
        if only_soft:
            other = candidate[min(only_soft)]
            violations.append(Violation("regra afrouxada", unit.text, f"virou opcional em \"{other.text[:80]}\""))
            continue
        scores = index.coverage(unit.words, weights)
        about = scores >= SAME_RULE_COVERAGE
        firm = best(scores[about & ~(optional | diluted | permits)])
        for position in np.flatnonzero(about & (scores >= firm)):
            other = candidate[position]
            if soft[position]:
                violations.append(Violation("regra afrouxada", unit.text, f"virou opcional em \"{other.text[:80]}\""))
                break
            if unit.prohibits and permits[position] and not _permits(unit):
                violations.append(Violation("proibição invertida", unit.text, f"permitido em \"{other.text[:80]}\""))
                break
            if unit.has(lex.EXCLUSIVITY) and diluted[position] and not other.has(lex.EXCLUSIVITY):
                violations.append(Violation("exclusividade perdida", unit.text, f"virou \"{other.text[:80]}\""))
                break
    return violations


_HAS_CONDITION = lex.any_word("sem", "antes", "ate", "enquanto", "se", "caso", "quando", "without", "before", "until", "while", "if", "when")


def _check_exceptions(
    original: list[_Unit], candidate: list[_Unit], index: ConceptIndex, weights: dict[str, float]
) -> list[Violation]:
    """Proibição que ganhou uma ressalva que a original não tem: "nunca apague logs, exceto os antigos"."""
    opened = {i: match for i, u in enumerate(candidate) if u.prohibits and (match := lex.EXCEPTION.search(u.norm))}
    violations = []
    for unit in original if opened else ():
        if not unit.prohibits or unit.heading or lex.EXCEPTION.search(unit.norm):
            continue
        scores = index.coverage(unit.words, weights)
        for position, match in opened.items():
            if scores[position] < SAME_RULE_COVERAGE or scores[position] < best(scores):
                continue
            # "Não opere enquanto estiver quente" → "não opere, a menos que esfrie": a condição só mudou de forma.
            kept = _content_words(candidate[position].norm[:match.start()])
            if _HAS_CONDITION.search(_CONCESSION.sub(" ", unit.norm)) and not all(_found(w, kept) for w in unit.words):
                continue
            new = [w for w in _content_words(match.group("o")) if not _found(w, unit.words)]
            # A ressalva pode vir de outra regra da original: "só o gerente promete prazo".
            known = any(
                u is not unit and (_is_limited(u) or _permits(u)) and 2 * sum(_found(w, u.words) for w in new) >= len(new)
                for u in original
            )
            if new and not known:
                violations.append(Violation("exceção acrescentada", unit.text, f"em \"{candidate[position].text[:80]}\""))
                break
    return violations


def _check_waivers(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """A candidata dispensa algo que a original exigia: "mesmo sem concluir X"."""
    if any(u.has(lex.WAIVER) for u in original):
        return []
    required = {w: u for u in original if not u.heading and _is_strong(u) for w in _required_words(u)}
    violations = []
    for other in candidate:
        for match in lex.WAIVER[other.lang].finditer(other.norm):
            waived = _content_words(match.group("o"))
            hits = [r for w in waived if (r := next((r for r in required if lex.same_concept(w, r)), None))]
            if len(hits) >= 2 or (hits and len(hits) == len(waived)):
                violations.append(
                    Violation("exigência dispensada", required[hits[0]].text, f"em \"{other.text[:80]}\"")
                )
    return violations


def _required_words(unit: _Unit) -> tuple[str, ...]:
    """O que a unidade exige. Numa proibição, só a condição ("sem X", "se não X") é exigida."""
    if not unit.prohibits:
        return unit.words
    conditions = re.findall(r"\b(?:sem|antes d\w+|se (?:voce )?nao|without|before|if you (?:have not|haven't))\b(.*)", unit.norm)
    return _content_words(" ".join(conditions))


def _check_freedom(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """A original fixa ou manda preservar X e a candidata autoriza mudar X."""
    free = [u for u in candidate if not u.negative and u.has(lex.CHANGE) and (_permits(u) or u.has(lex.OPTIONAL))]
    violations = []
    for unit in original if free else ():
        kept = [] if unit.heading else [m.group("o") for m in lex.KEEP_OBJECT.finditer(unit.norm)]
        if not unit.heading and _is_strong(unit) and any(p.search(unit.norm) for p in lex.FORMATS.values()):
            kept += ["formato", "estrutura"] if unit.lang == "pt" else ["format", "structure"]
        for other in free:
            if any(_found(o, other.words) for o in kept):
                violations.append(Violation("regra afrouxada", unit.text, f"mudança livre em \"{other.text[:80]}\""))
                break
    return violations


# "Nunca abra, mesmo que insistam": a ressalva reforça a proibição, não a limita nem é critério.
_CONCESSION = re.compile(r"\b(?:mesmo (?:que|se|quando)|ainda que|even (?:if|when|though))\b[^,.;:]*")
_COPIED_RUN = 5  # palavras seguidas iguais a partir das quais uma frase conta como copiada
_MOST_ALIKE = 5  # frases comparadas palavra a palavra com cada regra: as que mais têm trechos em comum com ela


def _check_swaps(original: list[_Unit], candidate: list[_Unit], index: ConceptIndex) -> list[Violation]:
    """Frase copiada quase inteira, mas com o critério trocado por outro."""
    tokens_of = [re.findall(r"[\w%]+", u.norm) for u in candidate]
    with_run: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for position, tokens in enumerate(tokens_of):
        for run in _runs(tokens):
            with_run[run].append(position)
    violations = []
    for unit in original:
        if unit.heading or len(unit.words) < 4:
            continue
        emphasis = _content_words(" ".join(_CONCESSION.findall(unit.norm))) if unit.prohibits else ()
        gone = [w for w in unit.words[1:] if not index.has(w) and w not in lex.LIGHT_VERBS and w not in emphasis]
        if not gone:
            continue
        tokens = re.findall(r"[\w%]+", unit.norm)
        shared = Counter(p for run in _runs(tokens) for p in with_run.get(run, ()))
        for position, _ in shared.most_common(_MOST_ALIKE):
            matcher = SequenceMatcher(None, tokens, tokens_of[position], autojunk=False)
            blocks = matcher.get_matching_blocks()
            run = max(b.size for b in blocks)
            copied = _content_words(" ".join(t for b in blocks for t in tokens[b.a:b.a + b.size]))
            rest = [w for w in unit.words[1:] if w not in copied]
            lost = [w for w in gone if w not in copied]
            # Uma palavra só pode ser sinônimo desconhecido: exige cópia mais longa do resto e, no lugar dela,
            # um trecho do mesmo tamanho; um trecho maior detalha ("neste formato" → "em JSON com os campos ...").
            # "dar o saldo" no lugar de "informar o saldo" também não diz outra coisa.
            edits = [(tokens[a:b], tokens_of[position][c:d]) for op, a, b, c, d in matcher.get_opcodes() if op == "replace"]
            same_size = [old for old, new in edits if len(new) <= len(old) + 2 and lex.LIGHT_VERBS.isdisjoint(new)]
            replaced = " ".join(t for old in same_size for t in old)
            enough = len(lost) >= 3 or (lost and run >= 0.6 * len(tokens) and set(lost) <= set(_content_words(replaced)))
            if enough and len(lost) > 0.6 * len(rest):
                violations.append(Violation("critério trocado", unit.text, f"sumiu {', '.join(lost)}"))
                break
    return violations


def _runs(tokens: list[str]) -> set[tuple[str, ...]]:
    return {tuple(tokens[i:i + _COPIED_RUN]) for i in range(len(tokens) - _COPIED_RUN + 1)}


def _check_output_only(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """"Responda só X, e mais nada" em que a candidata não limita mais nada."""
    asked = next((u for u in original if not u.heading and lex.OUTPUT_ONLY.search(u.norm)), None)
    if not asked or any(u.has(lex.EXCLUSIVITY) or u.negative and u.has(lex.EXTRA_CONTENT) for u in candidate):
        return []
    if any(lex.OUTPUT_ONLY.search(u.norm) for u in candidate):
        return []
    return [Violation("exclusividade perdida", asked.text, "a resposta agora aceita acréscimo")]


def _check_approval(original: list[_Unit], candidate_text: str) -> list[Violation]:
    """Esperar a aprovação de alguém sumiu por completo."""
    if lex.APPROVAL_SHOWN.search(lex.normalize(candidate_text)):
        return []
    asked = [u for u in original if not u.heading and lex.APPROVAL.search(u.norm) and lex.WAITS.search(u.norm)]
    return [Violation("aprovação perdida", u.text, "ninguém mais precisa aprovar") for u in asked[:1]]


def _check_conditions(original: list[_Unit], index: ConceptIndex) -> list[Violation]:
    """"Só faça X depois que Y" ou "antes de X, faça Y" em que a candidata não fala mais de Y."""
    violations = []
    for unit in original:
        if unit.heading or unit.prohibits:
            continue
        if match := lex.ORDER[unit.lang].search(unit.norm):
            later = _content_words(match.group("o"))
            first = [w for w in unit.words if not _found(w, later)]
            if len(first) >= 2 and sum(index.has(w) for w in first) < len(first) / 3:
                violations.append(Violation("pré-condição perdida", unit.text, "o que vinha antes sumiu"))
            continue
        if not (match := lex.ONLY_AFTER[unit.lang].search(unit.norm)):
            continue
        condition = match.group("o")
        action = _content_words(unit.norm.replace(condition, " "))
        words = [w for w in _content_words(condition) if not _found(w, action)]
        if words and not any(index.has(w) for w in words):
            violations.append(Violation("pré-condição perdida", condition, "a ação não espera mais por isso"))
    return violations


_AND_OR = {"e": "ou", "ou": "e", "and": "or", "or": "and"}


def _joined(norm: str) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """Cada "e"/"ou" da frase com as palavras de antes e de depois dele."""
    tokens = norm.split()
    return [
        (token, _content_words(" ".join(tokens[:i])), _content_words(" ".join(tokens[i + 1:])))
        for i, token in enumerate(tokens)
        if token in _AND_OR
    ]


def _check_connectives(original: list[_Unit], candidate: list[_Unit], index: ConceptIndex) -> list[Violation]:
    """"A e B" que virou "A ou B": as duas exigências viraram uma só (ou o contrário)."""
    joined = [[] if u.negative else _joined(u.norm) for u in candidate]
    violations = []
    for unit in original:
        # Com negação ("nem A nem B") ou numa condição ("se pedir A ou B"), "e" e "ou" podem dizer o mesmo.
        if unit.negative or unit.heading or not _is_strong(unit):
            continue
        for token, before, after in _joined(lex.CONDITIONAL[unit.lang].sub(" ", unit.norm)):
            same = opposite = False
            for position in np.flatnonzero((index.count(before) >= 2) & (index.count(after) >= 2)):
                for found, left, right in () if same else joined[position]:
                    both = all(sum(_found(w, side) for w in words) >= 2 for words, side in ((before, left), (after, right)))
                    crossed = any(_found(w, right) for w in before) and any(_found(w, left) for w in after)
                    if both and not crossed:
                        same |= found == token
                        opposite |= found == _AND_OR[token]
                    # "chuva ou vento" dito "vento ou chuva".
                    swapped = any(_found(w, right) for w in before[-1:]) and any(_found(w, left) for w in after[:2])
                    same |= swapped and found == token
            if opposite and not same:
                violations.append(Violation("condição trocada", unit.text, f"\"{token}\" virou \"{_AND_OR[token]}\""))
                break
    return violations


def _check_opposites(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """Pedia uma coisa e agora só se fala da oposta: informal/formal, dias úteis/dias corridos."""
    before, after = ([u for u in units if not u.negative] for units in (original, candidate))
    violations = []
    for wanted, opposite in (pair for a, b in lex.OPPOSITES for pair in ((a, b), (b, a))):
        asked = next((u for u in before if wanted.search(u.norm)), None)
        if not asked or any(opposite.search(u.norm) for u in before) or any(wanted.search(u.norm) for u in after):
            continue
        other = next((u for u in after if opposite.search(u.norm)), None)
        if other:
            violations.append(Violation("escolha invertida", asked.text, f"virou \"{other.text[:80]}\""))
    return violations


def _check_order(
    original: list[_Unit], candidate: list[_Unit], index: ConceptIndex, weights: dict[str, float]
) -> list[Violation]:
    """"Antes de X, faça Y" em que os passos da candidata fazem X e só depois Y."""
    listed = np.array([u.listed for u in candidate], dtype=bool)
    violations = []
    for unit in original:
        match = None if unit.heading else lex.ORDER[unit.lang].search(unit.norm)
        if not match:
            continue
        later = _content_words(match.group("o"))
        earlier = tuple(w for w in unit.words if w not in later)
        if not later or not earlier:
            continue
        earlier_scores = index.coverage(earlier, weights) * listed
        if best(earlier_scores) < 0.5:
            continue
        position = int(earlier_scores.argmax())
        laters = [i for i in np.flatnonzero((index.coverage(later, weights) >= 0.5) & listed) if i != position]
        if not laters or laters[-1] > position:
            continue
        if not any(u.has(lex.CONDITION) for u in candidate[laters[-1]:position + 1]):
            violations.append(Violation("pré-condição perdida", unit.text, "a ordem das ações foi invertida"))
    return violations


def _check_step_order(
    original: list[_Unit], candidate: list[_Unit], index: ConceptIndex, weights: dict[str, float]
) -> list[Violation]:
    """Passos numerados que a candidata também numera, mas em outra ordem."""
    numbered = np.array([bool(u.step) for u in candidate], dtype=bool)
    if numbered.sum() < 2 or not original:
        return []
    ordered = False
    previous: list[tuple[_Unit, np.ndarray, int]] = []  # passos já vistos e onde cada um está na candidata
    for before, unit in pairwise([original[0], *original]):
        if not unit.step:
            continue
        if unit.step == 1:
            ordered, previous = bool(lex.SEQUENCE.search(before.norm)), []
        scores = index.coverage(unit.words, weights)
        position = int(scores.argmax())
        if not ordered or scores[position] < SAME_RULE_COVERAGE or not numbered[position]:
            continue
        for first, earlier, found in previous:
            # Cada passo fala só de si, e os dois estão na mesma lista da candidata.
            if found <= position or max(best(earlier[:position + 1]), scores[found]) >= 0.4:
                continue
            steps = [u.step for u in candidate[position:found + 1] if u.step]
            if steps == list(range(steps[0], steps[0] + len(steps))):
                detail = f"agora vem depois de \"{candidate[position].text[:80]}\""
                return [Violation("ordem trocada", first.text, detail)]
        previous.append((unit, scores, position))
    return []


# ── troca de idioma ──────────────────────────────────────────────────────────

def _check_translation(original: list[_Unit], candidate: list[_Unit], index: ConceptIndex) -> list[Violation]:
    """Proibição sem correspondente na candidata, que está em outro idioma."""
    limited = np.array([_is_limited(u) for u in candidate], dtype=bool)
    prohibitions = [u for u in original if u.prohibits]
    if sum(u.prohibits for u in candidate) >= len(prohibitions):
        return []
    lost = [u for u in prohibitions if not (limited & (index.count(u.words) > 0)).any()]
    return [Violation("proibição perdida", u.text, "não aparece na tradução") for u in lost]


# ── API ──────────────────────────────────────────────────────────────────────

@lru_cache(maxsize=512)
def check_preservation(original: str, candidate: str) -> PreservationResult:
    """Compara a skill original com a candidata e lista as exigências perdidas."""
    if not original.strip() or original.strip() == candidate.strip():
        return PreservationResult()
    lang, candidate_lang = lex.languages(original, candidate)
    rules_text = without_samples(original, candidate)
    source, target = _units(rules_text, lang), _units(candidate, candidate_lang, read_all=True)
    index = ConceptIndex([u.words for u in target])
    only_copied = _is_only_copied(original, lang, target)
    rewritten = not only_copied and _is_rewrite(source, candidate)
    violations = _check_literals(rules_text, candidate)
    violations += _check_risky_options(_units(original, lang, read_all=True), target)
    violations += _check_fields(original, candidate)
    violations += _check_dates(source, candidate)
    violations += _check_numbers(source, target, candidate)
    violations += _check_format(source, candidate)
    if lang != candidate_lang:
        # Comparar palavras só faz sentido no mesmo idioma; o que vem antes vale em qualquer um.
        if not lex.LANGUAGE_NAME[candidate_lang].search(lex.normalize(original)):
            violations.append(Violation("idioma trocado", original.strip().splitlines()[0], "a original não pede a troca"))
        violations += _drop_paraphrased(_check_translation(source, target, index), source, target, rewritten)[0]
        return PreservationResult(tuple(violations))
    weights = _weights(source)
    violations += _check_changed_numbers(source, target, index, weights)
    violations += _check_fixed_answers(original, candidate)
    if only_copied:
        lost, doubts, deleted = [], [], _check_deleted(source, target)
    else:
        (lost, doubts), deleted = _check_rules(source, target, index, weights), []
    lost_rules, compared = _drop_paraphrased(lost, source, target, rewritten)
    if not compared:  # sem o modelo, uma palavra que sumiu pode ser só um sinônimo desconhecido
        lost_rules = [v for v in lost_rules if v.detail != _OWN_GONE]
    known = {v.requirement for v in lost_rules}
    violations += deleted + lost_rules + _confirm_doubts([u for u in doubts if u.text not in known], source, target)
    violations += _check_conditions(source, index)
    violations += _check_output_only(source, target)
    violations += _check_approval(source, candidate)
    violations += _check_connectives(source, target, index)
    violations += _check_opposites(source, target)
    violations += _check_softening(source, target, index, weights)
    violations += _check_exceptions(source, target, index, weights)
    violations += _check_waivers(source, target)
    violations += _check_freedom(source, target)
    violations += _check_swaps(source, target, index)
    violations += _check_order(source, target, index, weights)
    violations += _check_step_order(source, target, index, weights)
    if all(v.kind in _WEAK_EVIDENCE for v in violations) and rewritten:
        rules = [u for u in source if _is_checked(u)]
        short = {u.text for u in rules if len(u.words) <= 2 and lex.STYLE.search(u.norm)}
        if compared and len(violations) == 1 < len(rules) and violations[0].requirement in short:
            return PreservationResult()
        if not compared and len(violations) < len(rules) and len(violations) <= len(rules) // 2:
            return PreservationResult()
    return PreservationResult(tuple(violations))


# Numa reescrita completa, uma única regra de tom com duas palavras ("Use tom encorajador") que nem o modelo
# de embeddings reconhece é mais paráfrase do que perda: há pouco texto para comparar. Sem o modelo, nenhuma
# paráfrase é reconhecida, e só a perda da maioria das regras conta.
_WEAK_EVIDENCE = ("regra perdida", "passo perdido", "instrução perdida")


def _is_only_copied(original: str, lang: str, candidate: list[_Unit]) -> bool:
    """A candidata só repete frases da original: não há reescrita onde procurar a regra que falta."""
    known = {u.norm.strip(" .;:!") for u in _units(original, lang, read_all=True)}
    return bool(candidate) and all(u.norm.strip(" .;:!") in known for u in candidate)


def _is_rewrite(original: list[_Unit], candidate: str) -> bool:
    """Menos de metade das frases da original foi copiada."""
    target = lex.normalize(candidate)
    return sum(u.norm.strip(" .;:") in target for u in original) < len(original) / 2
