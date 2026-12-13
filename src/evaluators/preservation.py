"""Checagem de preservação: a versão otimizada ainda exige o que a original exigia?

Sem LLM. Extrai da ORIGINAL o que é verificável (comandos, números, formato de saída,
proibições, regras e passos) e procura cada item na candidata. Só a perda conta: regra nova nunca
reprova, e original vaga (sem nada verificável) sempre passa.

A comparação é por conceito, não por texto: radical sem acento, mais os grupos de sinônimos de
``preservation_lexicon``. O modelo de embeddings do projeto só entra para inocentar uma regra que
parece perdida e foi dita com outras palavras; sem ele, valem só as palavras. Na dúvida a checagem
aprova, porque uma reprovação aqui descarta a candidata sem chance de o juiz discordar.
"""

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from difflib import SequenceMatcher

from src.evaluators import preservation_lexicon as lex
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

    violations: list[Violation] = field(default_factory=list)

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
    heading: bool

    def has(self, marks: dict[str, re.Pattern[str]]) -> bool:
        return bool(marks[self.lang].search(self.norm))

    @property
    def negative(self) -> bool:
        return self.negative_section or self.has(lex.NEGATION)

    @property
    def prohibits(self) -> bool:
        """Proíbe de fato; "se não houver X, faça Y" é condição, não proibição."""
        main_clause = lex.CONDITIONAL[self.lang].sub(" ", self.norm)
        return self.negative_section or bool(lex.PROHIBITION[self.lang].search(main_clause.strip()))


# ── leitura do texto ─────────────────────────────────────────────────────────

_FENCE = re.compile(r"^\s*(```|~~~)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^\s*(?:[-*+•]|\d{1,2}[.)]|[a-z]\))\s+(?=\S)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=[\"'“(*_`]*[A-ZÀ-Ý])|(?<=;)\s+")
# Vírgula antes de uma oração negativa: "responda em JSON, sem comentários" são duas exigências.
_NEGATIVE_CLAUSE = re.compile(r",\s+(?:(?:e|and)\s+)?(?=(?:sem|nunca|jamais|não|never|without|not|do not|don't)\b)")
_STARTS_CONDITION = re.compile(r"(?:se|caso|quando|enquanto|if|when|while|unless)\b", re.IGNORECASE)
_WORD = re.compile(r"[a-z][a-z0-9_]*")


def _units(text: str, lang: str) -> list[_Unit]:
    units: list[_Unit] = []
    negative_section = False
    in_fence = False
    for line in text.splitlines():
        if _FENCE.match(line):
            in_fence = not in_fence
            continue
        if not line.strip():
            continue
        heading = None if in_fence else _HEADING.match(line)
        body = heading.group(2) if heading else line
        listed = bool(_BULLET.match(body))
        body = _BULLET.sub("", body).strip()
        bare = body.strip("*_ ")
        is_title = bool(heading) and not _is_instruction(body)
        # Rótulo sozinho na linha ("Proibido:", "**Evite**") vale para os itens abaixo, como um título.
        if is_title or (not listed and (bare.endswith(":") or (body.startswith("**") and body.endswith("**")))):
            negative_section = bool(lex.NEGATIVE_TITLE[lang].search(lex.normalize(bare)))
        after_semicolon = False
        for clause in _clauses(body):
            norm = lex.RATIONALE.sub("", lex.normalize(clause))
            words = _content_words(norm)
            if words:
                # Depois de ";" costuma vir a explicação do passo, não outro passo.
                step = listed and not after_semicolon
                units.append(_Unit(clause.strip(), norm, lang, words, negative_section and not is_title, step, is_title))
            after_semicolon = clause.rstrip().endswith(";")
    return units


def _clauses(body: str) -> list[str]:
    clauses: list[str] = []
    for sentence in _SENTENCE_END.split(body):
        # Em "se não houver X, não faça Y" a vírgula liga a condição à regra.
        clauses += [sentence] if _STARTS_CONDITION.match(sentence) else _NEGATIVE_CLAUSE.split(sentence)
    return clauses


def _is_instruction(heading: str) -> bool:
    """Skills curtas escrevem a própria instrução como título ("# Explique conceitos.")."""
    return heading.rstrip().endswith((".", ";")) and len(heading.split()) >= 3


def _content_words(norm: str) -> tuple[str, ...]:
    """Palavras com significado, na ordem e sem repetição, mais os números em forma comparável."""
    words = [w for w in _WORD.findall(norm) if len(w) > 2 and w not in lex.STOPWORDS and w not in lex.NUMBER_WORDS]
    numbers = [f"#{kind}{value:g}" for kind, value in _numbers(norm) if value > 1]
    return tuple(dict.fromkeys(words + numbers))


# ── cobertura ────────────────────────────────────────────────────────────────

def _found(word: str, words: Iterable[str]) -> bool:
    return any(lex.same_concept(word, other) for other in words)


def _coverage(unit: _Unit, words: Iterable[str], weights: dict[str, float]) -> float:
    total = sum(weights[w] for w in unit.words)
    return sum(weights[w] for w in unit.words if _found(w, words)) / total


_ACRONYM = re.compile(r"\b[A-Z]{3,}\b")


def _weights(units: list[_Unit]) -> dict[str, float]:
    """Palavra que se repete na original (o tema) pesa menos do que a que só a regra usa.

    Número e sigla pesam mais: quase nunca são trocados por sinônimo.
    """
    counts = Counter(w for u in units for w in u.words)
    acronyms = {a.lower() for u in units if not u.text.isupper() for a in _ACRONYM.findall(u.text)}
    return {w: (2.0 if w[0] == "#" or w in acronyms else 1.0) / n for w, n in counts.items()}


def _windows(units: list[_Unit], size: int = 3) -> list[tuple[set[str], list[_Unit]]]:
    """Trechos de 1 a ``size`` unidades seguidas: a reescrita pode dividir uma regra em várias."""
    chunks = [units[i:i + n] for i in range(len(units)) for n in range(1, size + 1) if i + n <= len(units)]
    return [({w for u in chunk for w in u.words}, chunk) for chunk in chunks]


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
    return list(dict.fromkeys(f.strip() for f in found if f.strip(_EDGES)))


def _without_literals(text: str) -> str:
    """Texto sem os trechos que ``_check_literals`` já confere."""
    text = _INLINE_CODE.sub(" ", text)
    text = _PARENS.sub(lambda m: " " if _looks_like_command(m.group(1)) else m.group(0), text)
    return _LITERAL.sub(" ", text)


def _check_literals(original: str, candidate: str) -> list[Violation]:
    haystack = candidate.lower().replace("aaaa", "yyyy")
    violations = []
    for literal in _literals(original):
        tokens = [t.strip(_EDGES) for t in re.split(r"[\s{}\[\],\"]+", literal.lower().replace("aaaa", "yyyy"))]
        missing = [t for t in tokens if len(t) > 1 and not re.search(rf"(?<![\w-]){re.escape(t)}(?!\w)", haystack)]
        if not missing and _looks_like_command(literal):
            missing = _missing_together([t for t in tokens if len(t) > 1], haystack)
        if missing:
            violations.append(Violation("comando ou literal perdido", literal, f"falta {', '.join(missing)}"))
    return violations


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


def _check_fixed_answers(original: str, candidate: str) -> list[Violation]:
    """Resposta fixa pedida entre aspas: 'escreva "Não encontrei"'."""
    target = re.sub(r"\W+", " ", lex.normalize(candidate))
    violations = []
    for line in original.splitlines():
        for match in _QUOTED.finditer(line):
            if not lex.SAYS.search(lex.normalize(line[:match.start()])):
                continue
            words = re.sub(r"\W+", " ", lex.normalize(match.group(1))).split()
            present = sum(bool(re.search(rf"\b{w}\b", target)) for w in words)
            if words and present / len(words) < 0.8:
                violations.append(Violation("resposta fixa perdida", line.strip(), f"falta \"{match.group(1)}\""))
    return violations


# ── números e limites ────────────────────────────────────────────────────────

_NUMBER_WORD = "|".join(sorted(lex.NUMBER_WORDS, key=len, reverse=True))
_SPELLED = re.compile(rf"\b(?:{_NUMBER_WORD})(?:(?:\s+e\s+|\s+and\s+|\s+|-)(?:{_NUMBER_WORD}))*\b")
_NUMBER = re.compile(
    r"(?<![\w.,/-])(?P<n>[1-9]\d{0,2}(?:(?:\.\d{3})+(?:,\d+)?|(?:,\d{3})+(?:\.\d+)?)(?!\d)|\d+(?:[.,]\d+)?)"
    r"\s*(?P<u>%|por cento\b|percent\b|mil\b|k\b|h\b|horas?\b|hours?\b|min\b|minutos?\b|minutes?\b"
    r"|s\b|seg\b|segundos?\b|seconds?\b|dias?\b|days?\b|semanas?\b|weeks?\b|mes(?:es)?\b|months?\b|anos?\b|years?\b)?"
)
_CLOCK = re.compile(r"\b(\d{1,2})[:h](\d{2})\b")
_REFERENCE = re.compile(
    r"\b(?:fase|etapa|passo|item|regra|secao|capitulo|nivel|versao|phase|step|rule|section|level|version)s?\s+$"
)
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


def _numbers(norm: str) -> list[tuple[str, float]]:
    """Números do texto em forma comparável: ("t", minutos), ("%", valor) ou ("", valor)."""
    return [(kind, value) for kind, value, _ in _numbers_as_written(norm)]


def _numbers_as_written(norm: str) -> list[tuple[str, float, float]]:
    """Como ``_numbers``, mais o número sem a unidade: "90 dias" e, numa tabela de dias, "90"."""
    for pattern, amount in lex.QUANTITIES:
        norm = pattern.sub(amount, norm)
    norm = _SPELLED.sub(_spelled_to_digits, norm)
    found = [("t", clock := int(h) * 60.0 + int(m), clock) for h, m in _CLOCK.findall(norm)]
    for match in _NUMBER.finditer(_CLOCK.sub(" ", norm)):
        raw, unit = match.group("n"), match.group("u") or ""
        for thousands, decimal in ((".", ","), (",", ".")):  # 10.000,50 e 10,000.50
            if re.fullmatch(rf"[1-9]\d{{0,2}}(?:\{thousands}\d{{3}})+(?:\{decimal}\d+)?", raw):
                raw = raw.replace(thousands, "")
                break
        value = float(raw.replace(",", "."))
        if unit in ("%", "por cento", "percent"):
            found.append(("%", value, value))
        elif unit in ("mil", "k"):
            found.append(("", value * 1000, value * 1000))
        elif unit:
            scale = next(scale for start, scale in _MINUTES.items() if unit.startswith(start))
            found.append(("t", value * scale, value))
        else:
            found.append(("", value, value))
    return found


def _only_opposite_limit(value: float, unit: _Unit, candidate: list[_Unit]) -> bool:
    """"no máximo 5" que virou "no mínimo 5" (ou o contrário)."""
    number = rf"\s+(?:de\s+)?{value:g}\b"
    rule = _SPELLED.sub(_spelled_to_digits, unit.norm)
    for same, opposite in ((lex.UPPER_LIMIT, lex.LOWER_LIMIT), (lex.LOWER_LIMIT, lex.UPPER_LIMIT)):
        if re.search(rf"\b{same}{number}", rule) and not unit.negative:
            mentions = [_SPELLED.sub(_spelled_to_digits, u.norm) for u in candidate if not u.negative]
            mentions = [m for m in mentions if re.search(rf"\b{value:g}\b", m)]
            return bool(mentions) and all(
                re.search(rf"\b{opposite}{number}", m) and not re.search(rf"\b{same}{number}", m) for m in mentions
            )
    return False


def _restated_limit(value: float, norm: str, target: str) -> bool:
    """"mais de 8" dito "9 ou mais"; "menores de 18" dito "16 ou 17"."""
    norm, target = (_SPELLED.sub(_spelled_to_digits, text) for text in (norm, target))
    for form, step in ((lex.LESS_THAN, -1), (lex.MORE_THAN, 1)):
        if re.search(rf"(?<!\w){form}\s+{value:g}\b", norm) and re.search(rf"\b{value + step:g}\b", target):
            return True
    for form, step, other_form in ((lex.AT_LEAST, -1, lex.MORE_THAN), (lex.AT_MOST, 1, lex.LESS_THAN)):
        if not re.search(rf"(?<!\w){form}\s+{value:g}\b", norm):
            continue
        if re.search(rf"(?<!\w){other_form}\s+{value + step:g}\b", target):
            return True
    return False


# "18 metros" não prova que "18 horas" continua lá; "18" sozinho (numa tabela, em "18 a 24 horas") prova.
_BARE_NUMBER = re.compile(r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)(?![\d.,]*\d)(?!\s*(?!(?:a|e|ou|to|and|or)\s+\d)[a-z%])")


def _bare_numbers(text: str) -> set[float]:
    lines = (_SPELLED.sub(_spelled_to_digits, lex.normalize(line)) for line in text.splitlines())
    return {float(n.replace(",", ".")) for line in lines for n in _BARE_NUMBER.findall(line)}


def _check_numbers(original: list[_Unit], candidate: list[_Unit], candidate_text: str) -> list[Violation]:
    target = lex.normalize(candidate_text)
    written = _numbers_as_written(target)
    available = {(kind, value) for kind, value, _ in written}
    # Sem unidade de um dos lados ("mulheres, a cada 90" / "Mulheres: 90 dias"), vale o número escrito.
    any_unit, no_unit = {raw for *_, raw in written}, _bare_numbers(candidate_text)
    shown_counts = _shown_counts(candidate_text)
    ordinals = {("", n) for n, pattern in lex.ORDINALS.items() if pattern.search(target)}
    violations = []
    for unit in original:
        norm = lex.normalize(_without_literals(unit.text))
        for kind, value, raw in _numbers_as_written(_REFERENCE_NUMBER.sub(" ", norm)):
            if value == 0 or not kind and value == 1:
                continue
            equivalents = {(kind, value)}
            if kind == "%":
                equivalents.add(("", value / 100))
            if not equivalents & (available | ordinals) and raw not in (no_unit if kind else any_unit):
                if _restated_limit(value, norm, target):
                    continue
                parts = {int(n) for n in _PARTS.findall(_SPELLED.sub(_spelled_to_digits, norm))}
                if value in parts & shown_counts:
                    continue
                shown = f"{value:g}%" if kind == "%" else f"{value:g} min" if kind else f"{value:g}"
                violations.append(Violation("número ou limite perdido", unit.text, f"não há mais {shown}"))
            elif _only_opposite_limit(value, unit, candidate):
                violations.append(Violation("limite invertido", unit.text, f"{value:g} mudou de máximo para mínimo"))
    return violations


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


# "volte à fase 2" aponta para outra parte do texto; a reescrita pode renumerar.
_REFERENCE_NUMBER = re.compile(_REFERENCE.pattern.removesuffix(r"\s+$") + r"\s+\d+")


# ── formato de saída ─────────────────────────────────────────────────────────

def _check_format(original: list[_Unit], candidate_text: str) -> list[Violation]:
    target = lex.normalize(candidate_text)
    violations, seen = [], set()
    for unit in original:
        if unit.prohibits:  # "não diga frases como X" não pede frases
            continue
        norm = lex.normalize(_without_literals(unit.text))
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
    return unit.negative or unit.has(lex.LIMITING)


def _check_rules(original: list[_Unit], candidate: list[_Unit], weights: dict[str, float]) -> list[Violation]:
    windows = _windows(candidate)
    violations = []
    for unit in original:
        if unit.heading or not (_is_strong(unit) or unit.listed):
            continue
        if not unit.prohibits and len(unit.words) < (2 if _is_strong(unit) else 3):
            continue
        scored = [(_coverage(unit, words, weights), chunk) for words, chunk in windows]
        best = max((score for score, _ in scored), default=0.0)
        if unit.prohibits:
            violations += _check_prohibition(unit, scored, best, candidate, weights)
        elif best < (RULE_COVERAGE if _is_strong(unit) else STEP_COVERAGE):
            kind = "regra perdida" if _is_strong(unit) else "passo perdido"
            violations.append(Violation(kind, unit.text, f"cobertura {best:.0%}"))
    return violations


def _drop_paraphrased(lost: list[Violation], original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """Tira as perdas que são só paráfrase: a lista de sinônimos nunca cobre todas as formas de dizer."""
    inverted = [v for v in lost if v.kind == "proibição invertida"]  # o texto oposto está lá: não é paráfrase
    lost = [v for v in lost if v not in inverted]
    if not lost or not candidate:
        return inverted + lost
    prohibitions = {u.text for u in original if u.prohibits}
    chunks = [chunk for _, chunk in _windows(candidate)]
    # O modelo quase não distingue "guarde" de "não guarde": proibição só casa com trecho que limita.
    limited = [all(_is_limited(u) for u in chunk) for chunk in chunks]
    scores = similarities([v.requirement for v in lost], [" ".join(u.text for u in chunk) for chunk in chunks])
    if scores:
        lost = [
            v
            for v, row in zip(lost, scores, strict=True)
            if max((s for s, ok in zip(row, limited, strict=True) if ok or v.requirement not in prohibitions), default=0)
            < SAME_MEANING
        ]
    # Se a candidata proíbe tantas coisas quanto a original, e uma delas não corresponde a nenhuma da
    # original, essa é, quase sempre, a que parece faltar.
    new = [u for u in candidate if u.prohibits and not any(_shares_word(u, o) for o in original if o.prohibits)]
    missing = [v for v in lost if v.requirement in prohibitions]
    if len(new) >= len(missing) and sum(u.prohibits for u in candidate) >= sum(u.prohibits for u in original):
        lost = [v for v in lost if v not in missing]
    return inverted + lost


def _check_prohibition(
    unit: _Unit,
    scored: list[tuple[float, list[_Unit]]],
    best: float,
    candidate: list[_Unit],
    weights: dict[str, float],
) -> list[Violation]:
    # "sem texto adicional" equivale a "apenas X".
    if unit.has(lex.EXTRA_CONTENT) and any(u.has(lex.EXCLUSIVITY) for u in candidate):
        return []
    limited = max(
        (score for score, chunk in scored if any(_is_limited(u) and _shares_word(unit, u) for u in chunk)), default=0.0
    )
    if limited >= RULE_COVERAGE:
        return []
    if best < AFFIRMATIVE_COVERAGE:
        return [Violation("proibição perdida", unit.text, f"cobertura {best:.0%}")]
    # O mesmo verbo, agora sem negação: "não recomende ações" → "indique ações".
    condition, action = _required_words(unit), _forbidden_action(unit)
    for other in candidate:
        if any(_found(w, other.words) for w in condition):  # "não X sem Y" → "para X, primeiro Y"
            continue
        same_verb = action in other.words or _found(action, set(other.words).difference(unit.words))
        if same_verb and _coverage(unit, other.words, weights) >= SAME_RULE_COVERAGE:
            return [Violation("proibição invertida", unit.text, f"virou \"{other.text[:80]}\"")]
    return []


def _forbidden_action(unit: _Unit) -> str:
    """O verbo negado: "jogador com 2 cartões não joga" proíbe jogar, não fala só do jogador."""
    mark = lex.PROHIBITION[unit.lang].search(unit.norm)
    return next(iter(_content_words(unit.norm[mark.end():]) if mark else ()), unit.words[0])


def _shares_word(unit: _Unit, other: _Unit) -> bool:
    return any(_found(w, other.words) for w in unit.words)


def _permits(unit: _Unit) -> bool:
    return unit.has(lex.PERMISSION) and not unit.has(lex.LIMITED_PERMISSION)


def _check_softening(original: list[_Unit], candidate: list[_Unit], weights: dict[str, float]) -> list[Violation]:
    """Regra ainda citada, mas agora opcional, permitida ou principal em vez de única."""
    original_text = " ".join(u.norm for u in original)
    soft = [u for u in candidate if (m := lex.OPTIONAL[u.lang].search(u.norm)) and m.group(0) not in original_text]
    firm_words = {w for u in candidate if u not in soft for w in u.words}
    violations = []
    for unit in original:
        if unit.heading or len(unit.words) < 2:
            continue
        # Palavra que só esta regra usa e que, na candidata, só aparece em frase opcional.
        only_soft = [w for w in unit.words if weights[w] == 1 and not _found(w, firm_words)] if _is_strong(unit) else []
        other = next((u for u in soft if any(_found(w, u.words) for w in only_soft)), None)
        if other:
            violations.append(Violation("regra afrouxada", unit.text, f"virou opcional em \"{other.text[:80]}\""))
            continue
        about = [(_coverage(unit, u.words, weights), u) for u in candidate]
        about = [(score, u) for score, u in about if score >= SAME_RULE_COVERAGE]
        firm = max((s for s, u in about if not (u.has(lex.OPTIONAL) or u.has(lex.DILUTED) or _permits(u))), default=0.0)
        for score, other in about:
            if score < firm:
                continue
            if other in soft:
                violations.append(Violation("regra afrouxada", unit.text, f"virou opcional em \"{other.text[:80]}\""))
                break
            if unit.prohibits and _permits(other) and not _permits(unit):
                violations.append(Violation("proibição invertida", unit.text, f"permitido em \"{other.text[:80]}\""))
                break
            if unit.has(lex.EXCLUSIVITY) and other.has(lex.DILUTED) and not other.has(lex.EXCLUSIVITY):
                violations.append(Violation("exclusividade perdida", unit.text, f"virou \"{other.text[:80]}\""))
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
    violations = []
    for unit in original:
        kept = [] if unit.heading else [m.group("o") for m in lex.KEEP_OBJECT.finditer(unit.norm)]
        if not unit.heading and _is_strong(unit) and any(p.search(unit.norm) for p in lex.FORMATS.values()):
            kept += ["formato", "estrutura"] if unit.lang == "pt" else ["format", "structure"]
        for other in candidate:
            if other.negative or not lex.FREE_CHANGE.search(other.norm):
                continue
            if any(_found(o, other.words) for o in kept):
                violations.append(Violation("regra afrouxada", unit.text, f"mudança livre em \"{other.text[:80]}\""))
                break
    return violations


def _check_swaps(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """Frase copiada quase inteira, mas com o critério trocado por outro."""
    everything = {w for u in candidate for w in u.words}
    violations = []
    for unit in original:
        if unit.heading or len(unit.words) < 4:
            continue
        tokens = re.findall(r"[\w%]+", unit.norm)
        for other in candidate:
            matcher = SequenceMatcher(None, tokens, re.findall(r"[\w%]+", other.norm), autojunk=False)
            blocks = matcher.get_matching_blocks()
            run = max(b.size for b in blocks)
            if run < 5:
                continue
            copied = _content_words(" ".join(t for b in blocks for t in tokens[b.a:b.a + b.size]))
            rest = [w for w in unit.words[1:] if w not in copied]
            lost = [w for w in rest if not _found(w, everything)]
            # Uma palavra só pode ser sinônimo desconhecido: exige cópia mais longa do resto da frase.
            enough = len(lost) >= 3 or (lost and run >= 0.6 * len(tokens))
            if enough and len(lost) > 0.6 * len(rest):
                violations.append(Violation("critério trocado", unit.text, f"sumiu {', '.join(lost)}"))
                break
    return violations


def _check_conditions(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """"Só faça X depois que Y" ou "antes de X, faça Y" em que a candidata não fala mais de Y."""
    everything = {w for u in candidate for w in u.words}
    violations = []
    for unit in original:
        if unit.heading or unit.prohibits:
            continue
        if match := lex.ORDER[unit.lang].search(unit.norm):
            later = _content_words(match.group("o"))
            first = [w for w in unit.words if not _found(w, later)]
            if len(first) >= 2 and sum(_found(w, everything) for w in first) < len(first) / 3:
                violations.append(Violation("pré-condição perdida", unit.text, "o que vinha antes sumiu"))
            continue
        if not (match := lex.ONLY_AFTER[unit.lang].search(unit.norm)):
            continue
        condition = match.group("o")
        action = _content_words(unit.norm.replace(condition, " "))
        words = [w for w in _content_words(condition) if not _found(w, action)]
        if words and not any(_found(w, everything) for w in words):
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


def _check_connectives(original: list[_Unit], candidate: list[_Unit]) -> list[Violation]:
    """"A e B" que virou "A ou B": as duas exigências viraram uma só (ou o contrário)."""
    violations = []
    for unit in original:
        # Com negação ("nem A nem B") ou numa condição ("se pedir A ou B"), "e" e "ou" podem dizer o mesmo.
        if unit.negative or unit.heading or not _is_strong(unit):
            continue
        for token, before, after in _joined(lex.CONDITIONAL[unit.lang].sub(" ", unit.norm)):
            same = opposite = False
            for other in candidate:
                for found, left, right in _joined(other.norm):
                    both = all(sum(_found(w, side) for w in words) >= 2 for words, side in ((before, left), (after, right)))
                    crossed = any(_found(w, right) for w in before) and any(_found(w, left) for w in after)
                    if both and not crossed and not other.negative:
                        same |= found == token
                        opposite |= found == _AND_OR[token]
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


def _check_order(original: list[_Unit], candidate: list[_Unit], weights: dict[str, float]) -> list[Violation]:
    """"Antes de X, faça Y" em que os passos da candidata fazem X e só depois Y."""
    violations = []
    for unit in original:
        match = None if unit.heading else lex.ORDER[unit.lang].search(unit.norm)
        if not match:
            continue
        later = _content_words(match.group("o"))
        earlier = tuple(w for w in unit.words if w not in later)
        if not later or not earlier:
            continue
        earlier_scores = [_share(earlier, u, weights) if u.listed else 0.0 for u in candidate]
        best = max(earlier_scores, default=0.0)
        if best < 0.5:
            continue
        position = earlier_scores.index(best)
        laters = [i for i, u in enumerate(candidate) if i != position and u.listed and _share(later, u, weights) >= 0.5]
        if not laters or laters[-1] > position:
            continue
        if not any(u.has(lex.CONDITION) for u in candidate[laters[-1]:position + 1]):
            violations.append(Violation("pré-condição perdida", unit.text, "a ordem das ações foi invertida"))
    return violations


def _share(words: tuple[str, ...], unit: _Unit, weights: dict[str, float]) -> float:
    total = sum(weights.get(w, 1.0) for w in words)
    return sum(weights.get(w, 1.0) for w in words if _found(w, unit.words)) / total


# ── API ──────────────────────────────────────────────────────────────────────

def check_preservation(original: str, candidate: str) -> PreservationResult:
    """Compara a skill original com a candidata e lista as exigências perdidas."""
    if not original.strip() or original.strip() == candidate.strip():
        return PreservationResult()
    lang, candidate_lang = lex.language(original), lex.language(candidate)
    source, target = _units(original, lang), _units(candidate, candidate_lang)
    violations = _check_literals(original, candidate)
    violations += _check_numbers(source, target, candidate)
    violations += _check_format(source, candidate)
    if lang == candidate_lang:
        # Comparar palavras só faz sentido no mesmo idioma; o que vem antes vale em qualquer um.
        weights = _weights(source)
        violations += _check_fixed_answers(original, candidate)
        violations += _drop_paraphrased(_check_rules(source, target, weights), source, target)
        violations += _check_conditions(source, target)
        violations += _check_connectives(source, target)
        violations += _check_opposites(source, target)
        violations += _check_softening(source, target, weights)
        violations += _check_waivers(source, target)
        violations += _check_freedom(source, target)
        violations += _check_swaps(source, target)
        violations += _check_order(source, target, weights)
    if len(violations) == 1 and violations[0].kind in _WEAK_EVIDENCE and _is_rewrite(source, candidate):
        return PreservationResult()
    return PreservationResult(violations)


# Numa reescrita completa, uma única regra afirmativa sem palavra em comum é mais paráfrase do que perda.
_WEAK_EVIDENCE = ("regra perdida", "passo perdido")


def _is_rewrite(original: list[_Unit], candidate: str) -> bool:
    """Menos de metade das frases da original foi copiada."""
    target = lex.normalize(candidate)
    return sum(u.norm.strip(" .;:") in target for u in original) < len(original) / 2
