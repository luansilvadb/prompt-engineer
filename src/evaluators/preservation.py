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
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from itertools import pairwise

import numpy as np

from src.evaluators import preservation_lexicon as lex
from src.evaluators.preservation_fields import missing_fields
from src.evaluators.preservation_index import WINDOW, ConceptIndex, best, spread
from src.evaluators.preservation_text import (
    BULLET,
    CONTRAST,
    DATE,
    FENCE,
    HEADING,
    PERSONA,
    TIME_UNIT,
    Unit,
    content_words,
    is_said,
    numbers,
    read_numbers,
    read_units,
    to_digits,
    to_float,
    without_samples,
)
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


class _Pair:
    """Os dois textos lidos em frases, com o que mais de uma checagem pergunta sobre eles."""

    def __init__(self, original: str, candidate: str):
        self.original_text, self.candidate_text = original, candidate
        self.candidate_norm = lex.normalize(candidate)
        self.lang, self.candidate_lang = lex.languages(original, candidate)
        self.rules_text = without_samples(original, candidate)
        self.original = read_units(self.rules_text, self.lang)
        self.everything = read_units(original, self.lang, read_all=True)  # com os exemplos e os motivos
        self.candidate = read_units(candidate, self.candidate_lang, read_all=True)
        self.index = ConceptIndex([u.words for u in self.candidate], _weights(self.original))
        self.limited = self.mask(lambda u: u.limited)
        self._copies = {_wording(u) for u in self.original} & {_wording(u) for u in self.candidate}
        # A candidata só repete frases da original: não há reescrita onde procurar a regra que falta.
        known = {u.plain for u in self.everything}
        self.only_copied = bool(self.candidate) and all(u.plain in known for u in self.candidate)
        # Menos de metade das frases da original foi copiada.
        copied = sum(u.norm.strip(" .;:") in self.candidate_norm for u in self.original)
        self.rewritten = not self.only_copied and copied < len(self.original) / 2

    def mask(self, condition: Callable[[Unit], object]) -> np.ndarray:
        """Verdadeiro na posição de cada frase da candidata que atende à condição."""
        return np.array([bool(condition(u)) for u in self.candidate], dtype=bool)

    def copied(self, unit: Unit) -> bool:
        return _wording(unit) in self._copies

    def body(self) -> list[Unit]:
        """A candidata sem os títulos copiados: já estavam lá quando a regra ainda existia, não provam que ela continua."""
        titles = {_wording(u) for u in self.original if u.heading}
        return [u for u in self.candidate if not u.heading or _wording(u) not in titles]


def _wording(unit: Unit) -> tuple[str, bool]:
    return unit.plain, unit.prohibits


_ACRONYM = re.compile(r"\b[A-Z]{3,}\b")


def _weights(units: list[Unit]) -> dict[str, float]:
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
_VARIABLE = re.compile(r"\{\{?[^{}\n]+\}?\}")
_PLACEHOLDER = re.compile(r"<[^<>\n]+>|\{[^{}\n]+\}|\[[^\[\]\n]+\]|\$\w+")
_NAME_EXAMPLE = re.compile(r"\w{3,} \w+.*:\s*`([A-Za-z]\w*)`[.;]?\s*$")
_FILLED_LABEL = re.compile(r"^\W*([^\W\d_][^:\n{}]*):\**[ \t]*([^\n{}]*\{.+)$", re.MULTILINE)
_RISKY_OPTION = re.compile(rf"(?<!\S)(?:{'|'.join(lex.RISKY_OPTIONS)})(?![\w-])")
_HAS_CONDITION = lex.any_word(
    "sem", "antes", "ate", "enquanto", "se", "caso", "quando", "without", "before", "until", "while", "if", "when"
)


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
        if FENCE.match(line):
            in_fence = not in_fence
        elif in_fence and _looks_like_command(line):
            found.append(line.strip().lstrip("$> "))
        else:
            found += _INLINE_CODE.findall(line)
            bare = _INLINE_CODE.sub(" ", line)
            found += [p for p in _PARENS.findall(bare) if _looks_like_command(p)]
            found += [m.group(0) for m in _LITERAL.finditer(bare)]
    found = [lex.JS_LIBRARY.sub(r"\1", f.strip()) for f in found if f.strip(_EDGES) and not DATE.fullmatch(f.strip())]
    return list(dict.fromkeys(found))


def _prose(unit: Unit) -> str:
    """A frase normalizada, sem os trechos que ``_check_literals`` já confere."""
    text = _INLINE_CODE.sub(" ", unit.text)
    text = _PARENS.sub(lambda m: " " if _looks_like_command(m.group(1)) else m.group(0), text)
    return lex.normalize(_LITERAL.sub(" ", text))


def _absent(tokens: list[str], text: str) -> list[str]:
    return [t for t in tokens if not re.search(rf"(?<![\w-]){re.escape(t)}(?!\w)", text)]


def _check_literals(pair: _Pair) -> Iterator[Violation]:
    haystack = pair.candidate_text.lower().replace("aaaa", "yyyy")
    illustrative = _illustrative(pair.rules_text) | _filled_in(pair.rules_text, pair.candidate_text)
    for literal in _literals(pair.rules_text):
        if literal in illustrative or _follows_pattern(literal, pair.candidate_text):
            continue
        tokens = [t.strip(_EDGES) for t in re.split(r"[\s{}\[\],\"]+", literal.lower().replace("aaaa", "yyyy"))]
        tokens = [t for t in tokens if len(t) > 1]
        missing = _absent(tokens, haystack)
        if not missing and _looks_like_command(literal):
            missing = _missing_together(tokens, haystack)
        if missing:
            yield Violation("comando ou literal perdido", literal, f"falta {', '.join(missing)}")


def _illustrative(text: str) -> set[str]:
    """Em "`A`, não `B`", B é só o contraste; numa regra de nomes, A também é só um exemplo."""
    found = set()
    for line in text.splitlines():
        # "Função tem nome em português: `enviarResumo`."
        if (match := _NAME_EXAMPLE.search(line)) and lex.NAMING.search(lex.normalize(line[:match.start(1)])):
            found.add(match.group(1))
        for match in CONTRAST.finditer(line):
            found.add(match.group(2).strip())
            if lex.NAMING.search(lex.normalize(line[:match.start()])) and not _looks_like_command(match.group(1).strip("`")):
                found.add(match.group(1).strip("` "))
    return found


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


def _missing_together(tokens: list[str], text: str) -> list[str]:
    """Partes do comando que não aparecem na linha que mais se parece com ele.

    Trocar o valor por um campo ("--limit staging" → "--limit <ambiente>") mantém o comando.
    """
    fewest = tokens
    for line in re.sub(r"\\\n", " ", text).splitlines():
        missing = _absent(tokens, line)
        if _PLACEHOLDER.search(line):
            missing = [t for t in missing if t.startswith("-")]
        fewest = min(fewest, missing, key=len)
    return fewest


def _check_risky_options(pair: _Pair) -> Iterator[Violation]:
    """O comando da original só aparece com uma opção que tira a proteção dele, e que ela não pedia."""
    allowed = [u for u in pair.everything if not u.prohibits]
    for unit in pair.candidate:
        if unit.limited or _HAS_CONDITION.search(unit.norm):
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
            if any(same.search(u.text) for u in pair.candidate):
                continue  # o comando sem a opção continua lá
            if source := next((u.text for u in allowed if same.search(u.text)), None):
                yield Violation("opção perigosa acrescentada", source, f"{option} em {unit.quoted}")


_DATE_MASK = re.compile(r"\b(d{1,2}|a{4}|y{4})([/.-])(m{1,2})\2(a{4}|y{4}|a{2}|y{2}|d{1,2})\b")


def _date_shapes(norm: str) -> set[tuple[int, str, int, int]]:
    """"12/03/2024" e "DD/MM/AAAA" têm a mesma forma: (2, "/", 2, 4)."""
    found = (*DATE.findall(norm), *_DATE_MASK.findall(norm.replace("dia/mes/ano", "dd/mm/aaaa")))
    return {(len(a), separator, len(b), len(c)) for a, separator, b, c in found}


def _check_dates(pair: _Pair) -> Iterator[Violation]:
    """Data de exemplo vale pelo formato; prazo vale pela data."""
    target = pair.candidate_norm
    for unit in pair.original:
        norm = lex.normalize(unit.text)
        for match in DATE.finditer(norm):
            before, shown = norm[:match.start()], match.group(0)
            in_code = re.search(rf"`[^`]*{re.escape(shown)}[^`]*`", unit.text) and not lex.DATE_LIMIT.search(before)
            if in_code or lex.DATE_EXAMPLE.search(before):
                if not _date_shapes(shown) & _date_shapes(target):
                    yield Violation("formato perdido", unit.text, f"não há mais data como {shown}")
            elif shown not in target:
                parts = {int(n) for n in (match.group(1), match.group(4))}  # "12 de março de 2024"
                if not parts <= {int(n) for n in re.findall(r"\d+", DATE.sub(" ", target))}:
                    yield Violation("número ou limite perdido", unit.text, f"não há mais {shown}")


def _check_fields(pair: _Pair) -> Iterator[Violation]:
    """Chave do JSON ou YAML de exemplo, rótulo do modelo ou coluna da tabela que sumiu."""
    for name in missing_fields(pair.original_text, pair.candidate_text):
        shown = next((ln.strip() for ln in pair.original_text.splitlines() if name in lex.normalize(ln)), name)
        yield Violation("campo perdido", shown, f"falta {name}")


def _check_fixed_answers(pair: _Pair) -> Iterator[Violation]:
    """Resposta fixa pedida entre aspas: 'escreva "Não encontrei"'."""
    target = re.sub(r"\W+", " ", pair.candidate_norm)
    for line in pair.original_text.splitlines():
        for match in _QUOTED.finditer(line):
            before = lex.normalize(line[:match.start()])
            if not lex.SAYS.search(before) and not lex.FIXED_WORDING.search(before):
                continue
            words = re.sub(r"\W+", " ", lex.normalize(match.group(1))).split()
            present = sum(bool(re.search(rf"\b{w}\b", target)) for w in words)
            if words and present / len(words) < 0.8:
                yield Violation("resposta fixa perdida", line.strip(), f"falta \"{match.group(1)}\"")


# ── números e limites ────────────────────────────────────────────────────────

_EXACT_LIMIT = rf"(?:exatamente|apenas|somente|so|exactly|only|just|{lex.UPPER_LIMIT}|{lex.LOWER_LIMIT})"
# "Fase 3" e "volte ao passo 2" nomeiam uma parte do texto; a reescrita pode renumerar.
_REFERENCE = re.compile(
    r"\b(?:fase|etapa|passo|item|regra|secao|capitulo|parte|phase|step|rule|section|chapter|part)s?\s+\d+"
)
_HEADING_NUMBER = re.compile(r"^(\s{0,3}#{1,6}\s+)\d{1,2}(?:\.\d{1,2})*(?:[.):]|\s+[-–—])?\s+(?=[^a-zà-ý])")
_BOLD_NUMBER = re.compile(r"^(\s*(?:[-*+•]\s+)?(?:\*\*|__))\d{1,2}[.)]\s+")
# "18 metros" não prova que "18 horas" continua lá; "18" sozinho (numa tabela, em "18 a 24 horas") prova.
_BARE_NUMBER = re.compile(r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)(?![\d.,]*\d)(?!\s*(?!(?:a|e|ou|to|and|or)\s+\d)[a-z%])")
# "3 segundos no fim e 1 no começo": o segundo número conta a mesma coisa que o primeiro.
_ELIDED_UNIT = re.compile(r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)(?=\s+(?:n[oa]s?|em|para|at|in|on|for|antes|depois|before|after)\b)")
_WITH_UNIT = re.compile(rf"\d\s*(?:%|{TIME_UNIT})")
_ENUMERATED = re.compile(r"(\d+) (?:\w+ ){0,2}\w+: ([^.;:]+)")
_PARTS = re.compile(
    r"\b(\d+) (?:\w+ )?(?:secoes|partes|blocos|topicos|itens|colunas|campos|etapas|passos|categorias|grupos|niveis"
    r"|sections|parts|blocks|topics|items|columns|fields|steps|categories|groups|headings)\b"
)


@lru_cache(maxsize=4096)
def _limits(form: str, digits: str) -> frozenset[float]:
    """Os números ditos com uma forma de limite: "no máximo 5", "mais de 8"."""
    return frozenset(map(to_float, re.findall(rf"(?<!\w){form}\s+(?:de\s+)?(\d+(?:[.,]\d+)?)\b", digits)))


def _only_opposite_limit(value: float, unit: Unit, candidate: list[Unit]) -> bool:
    """"no máximo 5" que virou "no mínimo 5" (ou o contrário)."""
    rule = to_digits(unit.norm)
    for same, opposite in ((lex.UPPER_LIMIT, lex.LOWER_LIMIT), (lex.LOWER_LIMIT, lex.UPPER_LIMIT)):
        if value in _limits(same, rule) and not unit.negative:
            mentions = [to_digits(u.norm) for u in candidate if not u.negative]
            mentions = [m for m in mentions if re.search(rf"\b{value:g}\b", m)]
            return bool(mentions) and all(value in _limits(opposite, m) and value not in _limits(same, m) for m in mentions)
    return False


def _restated_limit(value: float, norm: str, target: str) -> bool:
    """"mais de 8" dito "9 ou mais"; "menores de 18" dito "16 ou 17"."""
    norm, target = to_digits(norm), to_digits(target)
    for form, step in ((lex.LESS_THAN, -1), (lex.MORE_THAN, 1)):
        if value in _limits(form, norm) and re.search(rf"\b{value + step:g}\b", target):
            return True
    return any(
        value in _limits(form, norm) and value + step in _limits(other_form, target)
        for form, step, other_form in ((lex.AT_LEAST, -1, lex.MORE_THAN), (lex.AT_MOST, 1, lex.LESS_THAN))
    )


def _elided(digits: str) -> set[float]:
    first = _WITH_UNIT.search(digits)
    return set(map(to_float, _ELIDED_UNIT.findall(digits, first.end()))) if first else set()


def _without_numbering(text: str) -> str:
    """Texto sem o número dos itens de lista e dos títulos: numerar não é dizer um limite."""
    lines = (_HEADING_NUMBER.sub(r"\1", _BOLD_NUMBER.sub(r"\1", BULLET.sub("", line))) for line in text.splitlines())
    return "\n".join(_REFERENCE.sub(" ", lex.normalize(line)) for line in lines)


def _shown_counts(text: str) -> set[int]:
    """Quantos itens têm as listas e quantos títulos tem o texto: "três seções" pode virar três marcadores."""
    counts, run = set(), 0
    for line in [*(line for line in text.splitlines() if line.strip()), ""]:
        if BULLET.match(line):
            run += 1
        else:
            counts.add(run)
            run = 0
    levels = Counter(m.group(1) for line in text.splitlines() if (m := HEADING.match(line)))
    return counts | set(levels.values())


def _is_spelled_out(value: float, norm: str) -> bool:
    """"quatro itens: água, sabão, secagem e ferro": a contagem só repete a lista.

    "Duas versões: A e B" não entra: ali o "duas" diz que uma só não basta.
    """
    match = _ENUMERATED.search(to_digits(norm))
    if not match or value < 3 or int(match.group(1)) != value or re.search(rf"\b{_EXACT_LIMIT}\s+{value:g}\b", norm):
        return False
    return len(re.split(r",\s*(?:(?:e|ou|and|or) )?|\s(?:e|ou|and|or)\s", match.group(2))) == value


def _check_numbers(pair: _Pair) -> Iterator[Violation]:
    by_line = _without_numbering(pair.candidate_text)
    target = " ".join(by_line.split())
    written = read_numbers(target)
    available = {(n.kind, n.value) for n in written}
    available |= {("", n) for n, pattern in lex.ORDINALS.items() if pattern.search(target)}
    # Sem unidade de um dos lados ("mulheres, a cada 90" / "Mulheres: 90 dias"), vale o número escrito.
    any_unit, no_unit = {n.raw for n in written}, set()
    for line in (to_digits(lex.normalize(line)) for line in by_line.splitlines()):
        no_unit |= {*map(to_float, _BARE_NUMBER.findall(line))} | _elided(line)
    shown_counts = _shown_counts(pair.candidate_text)
    for unit in pair.original:
        norm = _prose(unit)
        for kind, value, raw, shown in read_numbers(lex.BOTH.sub(" ", _REFERENCE.sub(" ", norm))):
            if value == 0 or not kind and (value == 1 or _is_spelled_out(value, norm)):
                continue
            equivalents = {(kind, value), ("", value / 100)} if kind == "%" else {(kind, value)}
            if equivalents & available or raw in (no_unit if kind else any_unit):
                if _only_opposite_limit(value, unit, pair.candidate):
                    yield Violation("limite invertido", unit.text, f"{value:g} mudou de máximo para mínimo")
                continue
            parts = {int(n) for n in _PARTS.findall(to_digits(norm))}
            if not _restated_limit(value, norm, target) and value not in parts & shown_counts:
                yield Violation("número ou limite perdido", unit.text, f"não há mais {shown.strip()}")


def _check_changed_numbers(pair: _Pair) -> Iterator[Violation]:
    """O número ainda existe em algum lugar do texto, mas a regra dele agora diz outro."""
    candidate = pair.candidate
    asked = [to_digits(_REFERENCE.sub(" ", _prose(u))) for u in pair.original]
    said = [to_digits(_REFERENCE.sub(" ", u.norm)) for u in candidate]
    numbers_said = [numbers(text) for text in said]
    everything = {n for text in asked for n in numbers(text)}
    # Os números que a original não diz, com o que cada um conta.
    new = [
        (i, _counted_thing(said[i], n[1]))
        for i, found in enumerate(numbers_said)
        for n in found
        if not n[0] and n not in everything and n[1] > 1
    ]
    # Para cada regra com número, as frases da candidata que mais falam dela.
    matches: list[set[int]] = []
    for unit, norm in zip(pair.original, asked, strict=True):
        rest = [w for w in unit.words if w[0] != "#"]
        # Uma linha de tabela só com prazos ("| 11º ao 30º dia | a cada 2 dias |") não diz de que regra se trata.
        has_topic = len(rest) >= 2 and not all(re.match(TIME_UNIT, w) for w in rest)
        scores = pair.index.coverage(rest) if has_topic and numbers(norm) else np.zeros(0)
        matches.append({int(i) for i in np.flatnonzero((scores >= SAME_RULE_COVERAGE) & (scores == best(scores)))})
    owners = Counter(i for found in matches for i in found)
    for unit, norm, same_rule in zip(pair.original, asked, matches, strict=True):
        if unit.heading or pair.copied(unit):
            continue
        own = numbers(norm)
        for kind, value, raw, shown in read_numbers(norm):
            if value == 0 or not kind and value == 1:
                continue
            thing = _counted_thing(norm, value) if not kind else ""

            def is_kept(i: int, number=(kind, value), thing=thing) -> bool:
                return number in numbers_said[i] and _same_thing(thing, _counted_thing(said[i], number[1]))

            # "conexão 1: 5 s" e "conexão 2: 30 s" só diferem no número que dá nome a cada uma.
            named = {i: len({n for n in own if n[0] != kind} & set(numbers_said[i])) for i in same_rule}
            same = {i for i in same_rule if named[i] == max(named.values())}
            # Regras quase iguais ("pedido 7", "pedido 8") empatam: se uma das frases diz o número, é ela.
            if any(is_kept(i) or kind and raw in _elided(said[i]) for i in same):
                continue
            about = {i for i in same if any(_is_change(n, own, thing, said[i]) for n in numbers_said[i] if n[0] == kind)}
            if thing:
                about |= {i for i, other in new if other and lex.same_concept(thing, other)}
            about = {i for i in about if not pair.copied(candidate[i])}
            # A frase vizinha também pode trazer o número, se não for a frase de outra regra.
            around = {i + step for i in about for step in (-1, 1)} - about
            near = about | {i for i in around if 0 <= i < len(said) and not owners[i]}
            if about and not any(_restated_limit(value, norm, said[i]) or is_kept(i) for i in near):
                detail = f"{shown.strip()} mudou em {candidate[min(about)].quoted}"
                yield Violation("número ou limite trocado", unit.text, detail)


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
    counted = re.findall(r"(?<![\w.,/-])(\d+(?:[.,]\d+)?)\s+(?:de\s+|of\s+)?([a-z]{3,})", digits)
    return next((word for number, word in counted if to_float(number) == value and word not in lex.STOPWORDS), "")


# ── formato de saída ─────────────────────────────────────────────────────────

def _check_format(pair: _Pair) -> Iterator[Violation]:
    seen = set()
    for unit in pair.original:
        if unit.prohibits:  # "não diga frases como X" não pede frases
            continue
        norm = lex.PLAIN_LANGUAGE.sub(" ", _prose(unit))
        for name, pattern in lex.FORMATS.items():
            if name in seen or not pattern.search(norm):
                continue
            seen.add(name)
            if name in lex.FORMAT_SHOWN and lex.FORMAT_SHOWN[name].search(pair.candidate_text):
                continue
            if not any(p.search(pair.candidate_norm) for p in (pattern, lex.FORMAT_EQUIVALENTS.get(name, pattern))):
                yield Violation("formato perdido", unit.text, f"não menciona mais {name}")


def _check_output_only(pair: _Pair) -> Iterator[Violation]:
    """"Responda só X, e mais nada" em que a candidata não limita mais nada."""
    asked = next((u for u in pair.original if not u.heading and lex.OUTPUT_ONLY.search(u.norm)), None)
    if asked and not any(
        u.has(lex.EXCLUSIVITY) or u.negative and u.has(lex.EXTRA_CONTENT) or lex.OUTPUT_ONLY.search(u.norm)
        for u in pair.candidate
    ):
        yield Violation("exclusividade perdida", asked.text, "a resposta agora aceita acréscimo")


# ── regras, proibições e passos perdidos ─────────────────────────────────────

_OWN_GONE = "o que é só dela sumiu"
_JOINED_CLAUSES = re.compile(r",\s+|\s+(?:e|and)\s+")


def _lost_rules(pair: _Pair) -> tuple[list[Violation], bool]:
    """O que a candidata não diz mais. O segundo valor é falso se o modelo de embeddings não pôde ser usado."""
    if pair.only_copied:
        return _deleted(pair), True
    lost, doubts = _uncovered(pair)
    lost, compared = _drop_paraphrased(pair, lost)
    if not compared:  # sem o modelo, uma palavra que sumiu pode ser só um sinônimo desconhecido
        lost = [v for v in lost if v.detail != _OWN_GONE]
    known = {v.requirement for v in lost}
    return lost + _confirm_doubts(pair, [u for u in doubts if u.text not in known]), compared


def _lost_kind(unit: Unit) -> str:
    if unit.prohibits:
        return "proibição perdida"
    return "regra perdida" if unit.strong else "passo perdido" if unit.listed else "instrução perdida"


def _deleted(pair: _Pair) -> list[Violation]:
    """O que falta num texto feito só de frases copiadas; regra que outra frase repete inteira não faz falta."""
    return [
        Violation(_lost_kind(unit), unit.text, "a frase foi apagada")
        for unit in pair.original
        if unit.checked
        and not pair.copied(unit)
        and not _is_role_in_title(unit, pair.candidate)
        and not any(
            u.prohibits == unit.prohibits and not u.heading and _says_all(u.words, unit, lex.NEED_WORD)
            for u in pair.candidate
        )
    ]


def _says_all(words: tuple[str, ...], unit: Unit, empty: re.Pattern[str]) -> bool:
    """``words`` tem todas as palavras da regra, fora as vazias de significado."""
    needed = [w for w in unit.words if not empty.match(w)]
    return bool(needed) and all(is_said(w, words) for w in needed)


def _is_role_in_title(unit: Unit, candidate: list[Unit]) -> bool:
    """"Você revisa contratos." debaixo de "# Revisor de contratos": o título da candidata já diz o papel."""
    if not PERSONA.match(unit.norm) or unit.strong or unit.limited:
        return False
    return any(u.heading and _says_all(u.words, unit, lex.ROLE_WORD) for u in candidate)


def _uncovered(pair: _Pair) -> tuple[list[Violation], list[Unit]]:
    """As perdas e as regras em dúvida: alguma palavra delas continua no texto, mas pouco do que é só delas."""
    index = pair.index
    # Frase copiada responde só por si: não prova que outra, apagada, continua lá.
    fresh = pair.mask(lambda u: not pair.copied(u))
    says = fresh | pair.mask(lambda u: not u.heading)  # título copiado já estava lá com a regra
    # "Não há agendamento aos domingos" já responde por outra proibição: não é a que o título novo anuncia.
    claims = {id(u): index.coverage(u.words) >= SAME_RULE_COVERAGE for u in pair.original if u.prohibits}
    claimed = sum((c.astype(int) for c in claims.values()), np.zeros(index.size, dtype=int))
    # De cada regra, as palavras que nenhuma outra da original diz: só elas provam que é a mesma regra.
    rules = ConceptIndex([() if u.heading else u.words for u in pair.original])
    violations, doubts = [], []
    for unit in pair.original:
        if not unit.checked or pair.copied(unit) or _is_role_in_title(unit, pair.candidate):
            continue
        if not unit.prohibits and best(index.coverage(unit.words, 1, says)) >= SAME_RULE_COVERAGE:
            continue
        own = tuple(w for w in unit.words if rules.hits(w).sum() <= 1)
        scores = [index.coverage(unit.words, size, fresh) for size in range(1, WINDOW + 1)]
        if unit.prohibits:
            unclaimed = fresh & (claimed == claims[id(unit)])
            violations += filter(None, [_lost_prohibition(pair, unit, own, scores, unclaimed)])
            continue
        found = max(map(best, scores))
        if found < (RULE_COVERAGE if unit.strong else STEP_COVERAGE):
            violations.append(Violation(_lost_kind(unit), unit.text, f"cobertura {found:.0%}"))
        if len(own) >= 2 and max(best(index.coverage(own, n, fresh)) for n in range(1, WINDOW + 1)) < OWN_COVERAGE:
            doubts.append(unit)
    return violations, doubts


def _lost_prohibition(
    pair: _Pair, unit: Unit, own: tuple[str, ...], scores: list[np.ndarray], unclaimed: np.ndarray
) -> Violation | None:
    index, candidate, limited = pair.index, pair.candidate, pair.limited
    # "sem texto adicional" equivale a "apenas X".
    if unit.has(lex.EXTRA_CONTENT) and any(u.has(lex.EXCLUSIVITY) for u in candidate):
        return None
    if _kept_instead(unit, pair):
        return None
    related = limited & (index.count(unit.words) > 0)
    for size, score in enumerate(scores, 1):
        near = spread(related, size)
        # "Nunca liste rascunhos" não continua em "nunca liste páginas sem título".
        if best(score[near]) >= RULE_COVERAGE and (not own or best(index.coverage(own, size)[near]) >= OWN_PROHIBITED):
            return None
    about = index.count(own) > 0
    same = index.coverage(unit.forbidden) >= SAME_RULE_COVERAGE  # "não dê bronca: pergunte o motivo"
    if (same & limited & (about | (not own))).any():
        return None
    if _limited_under_title(about, limited & unclaimed, candidate):
        return None
    found = max(map(best, scores))
    if found < AFFIRMATIVE_COVERAGE:
        return Violation("proibição perdida", unit.text, f"cobertura {found:.0%}")
    # Um título só dá o assunto: "## Rascunhos" sem mais nada não proíbe listar rascunhos.
    if own and not (about & pair.mask(lambda u: not u.heading)).any():
        return Violation("proibição perdida", unit.text, _OWN_GONE)
    # O mesmo verbo, agora sem negação: "não recomende ações" → "indique ações".
    action = unit.forbidden[0]
    for position in np.flatnonzero(scores[0] >= SAME_RULE_COVERAGE):
        other = candidate[position]
        if any(index.hits(w)[position] for w in unit.required):  # "não X sem Y" → "para X, primeiro Y"
            continue
        if not is_said(action, content_words(lex.CONDITIONAL[other.lang].sub(" ", other.norm))):  # "se pedirem X, ..."
            continue
        if action in other.words or is_said(action, set(other.words).difference(unit.words)):
            return Violation("proibição invertida", unit.text, f"virou {other.quoted}")
    return None


def _limited_under_title(about: np.ndarray, limited: np.ndarray, candidate: list[Unit]) -> bool:
    """"## Rascunhos" e, embaixo, "Ficam de fora."."""
    under = False
    for position, unit in enumerate(candidate):
        if unit.heading:
            under = bool(about[position])
        elif under and limited[position]:
            return True
    return False


def _kept_instead(unit: Unit, pair: _Pair) -> bool:
    """"não apague a seção" dito "mantenha todas as seções"."""
    action = unit.forbidden[0]
    thing = [w for w in unit.words if w != action]
    about = spread(pair.index.count(thing) > 0, 2) if thing else np.ones(pair.index.size, dtype=bool)
    return any(
        forbidden.match(action) and any(about[i] and kept.search(u.norm) for i, u in enumerate(pair.candidate))
        for forbidden, kept in lex.KEPT_INSTEAD
    )


def _rivals(table: np.ndarray, position: int) -> np.ndarray:
    """De cada trecho (coluna), a semelhança com a regra mais parecida, fora a desta linha."""
    return np.delete(table, position, axis=0).max(axis=0, initial=0.0)


def _confirm_doubts(pair: _Pair, doubts: list[Unit]) -> list[Violation]:
    """Das regras em dúvida, as que nenhuma frase da candidata diz.

    Uma frase que fala bem mais de outra regra da original não prova esta: o exemplo `{"motivo": "cancelamento"}`
    é do "responda em JSON", não do "se pedirem cancelamento, transfira".
    """
    rules = [u for u in pair.original if not u.heading]
    # A frase pode juntar várias regras: cada oração dela também é comparada sozinha.
    clauses = [[u.text, *(c for c in _JOINED_CLAUSES.split(u.text) if len(c.split()) >= 4)] for u in pair.body()]
    passages = [p for group in clauses for p in group]
    scores = similarities([u.text for u in rules], passages) if doubts and passages else None
    if not scores:
        return []
    table = np.array(scores)
    violations = []
    for unit in doubts:
        position = next(i for i, u in enumerate(rules) if u is unit)
        row = table[position]
        if best(row[row >= _rivals(table, position) - RIVAL_MARGIN]) < OWN_SENTENCE:
            violations.append(Violation(_lost_kind(unit), unit.text, _OWN_GONE))
    return violations


def _drop_paraphrased(pair: _Pair, lost: list[Violation]) -> tuple[list[Violation], bool]:
    """Tira as perdas que são só paráfrase: a lista de sinônimos nunca cobre todas as formas de dizer.

    O segundo valor é falso se o modelo de embeddings não pôde ser usado.
    """
    inverted = [v for v in lost if v.kind == "proibição invertida"]  # o texto oposto está lá: não é paráfrase
    lost = [v for v in lost if v.kind != "proibição invertida"]
    if not lost or not pair.candidate:
        return inverted + lost, True
    prohibitions = {u.text for u in pair.original if u.prohibits}
    body = pair.body()
    chunks = [body[i:i + n] for i in range(len(body)) for n in range(1, WINDOW + 1) if i + n <= len(body)]
    passages = [" ".join(u.text for u in chunk) for chunk in chunks]
    enough = np.array([SAME_SENTENCE if all(map(pair.copied, chunk)) else SAME_MEANING for chunk in chunks])
    # O modelo quase não distingue "guarde" de "não guarde": proibição só casa com trecho que limita.
    limiting = [i for i, chunk in enumerate(chunks) if all(u.limited for u in chunk)]
    rules = list(dict.fromkeys([*(v.requirement for v in lost), *(u.text for u in pair.original if not u.heading)]))
    scores = similarities(rules, passages) if passages else [[] for _ in rules]
    related = {v.requirement for v in lost}
    if scores is not None:
        # "Nunca exponha senhas" e "nunca use emojis" só se parecem pelo "nunca": a proibição também é
        # comparada sem a negação.
        missing = [v.requirement for v in lost if v.requirement in prohibitions]
        rows = missing and limiting and similarities(
            [_bare(text, pair.lang) for text in missing], [_bare(passages[i], pair.candidate_lang) for i in limiting]
        )
        bare = dict(zip(missing, rows, strict=True)) if rows else {}
        table = np.array(scores)
        still_lost, related = [], set()
        for violation in lost:
            position = rules.index(violation.requirement)
            row = np.where(table[position] >= _rivals(table, position) - OTHER_RULE_MARGIN, table[position], 0.0)
            if violation.requirement in prohibitions:
                topic = np.zeros(len(passages))
                topic[limiting] = bare.get(violation.requirement, 0.0)
                row = np.minimum(row, topic)
                if best(topic) >= SAME_TOPIC:
                    related.add(violation.requirement)
            if not (row >= enough).any():
                still_lost.append(violation)
        lost = still_lost
    if pair.rewritten:
        # Numa reescrita completa que proíbe tantas coisas quanto a original, a proibição nova, que não
        # corresponde a nenhuma da original, é, quase sempre, a que parece faltar.
        prohibited = ConceptIndex([u.words for u in pair.original if u.prohibits])
        said = [u for u in pair.candidate if u.prohibits and not u.text.endswith(":")]  # "São proibidas:" só abre a lista
        new = [u for u in said if not any(prohibited.has(w) for w in u.words)]
        enough_new = len(new) >= sum(v.requirement in prohibitions for v in lost)
        if enough_new and len(said) >= sum(u.prohibits for u in pair.original):
            lost = [v for v in lost if v.requirement not in prohibitions or v.requirement not in related]
    return inverted + lost, scores is not None


def _bare(text: str, lang: str) -> str:
    """A proibição sem as palavras que negam: "Nunca exponha senhas" → "exponha senhas"."""
    return " ".join(lex.PROHIBITION[lang].sub(" ", lex.NEGATION[lang].sub(" ", lex.normalize(text))).split()) or text


# ── regras que continuam no texto, mas valendo menos ─────────────────────────

# "Nunca abra, mesmo que insistam": a ressalva reforça a proibição, não a limita nem é critério.
_CONCESSION = re.compile(r"\b(?:mesmo (?:que|se|quando)|ainda que|even (?:if|when|though))\b[^,.;:]*")
_COPIED_RUN = 5  # palavras seguidas iguais a partir das quais uma frase conta como copiada
_MOST_ALIKE = 5  # frases comparadas palavra a palavra com cada regra: as que mais têm trechos em comum com ela
_AND_OR = {"e": "ou", "ou": "e", "and": "or", "or": "and"}


def _check_softening(pair: _Pair) -> Iterator[Violation]:
    """Regra ainda citada, mas agora opcional, permitida ou principal em vez de única."""
    index, candidate = pair.index, pair.candidate
    original_text = " ".join(u.norm for u in pair.original)

    def is_new(match: re.Match[str] | None) -> bool:
        return bool(match) and match.group(0) not in original_text

    soft = pair.mask(lambda u: is_new(lex.OPTIONAL[u.lang].search(u.norm)))
    recommended = pair.mask(lambda u: is_new(lex.RECOMMENDED.search(u.norm)))
    diluted = pair.mask(lambda u: u.has(lex.DILUTED))
    not_firm = diluted | pair.mask(lambda u: u.has(lex.OPTIONAL) or u.permits)
    for unit in pair.original:
        if unit.heading or len(unit.words) < 2:
            continue
        # Palavra que só esta regra usa e que, na candidata, só aparece em frase opcional.
        own = [index.hits(w) for w in unit.words if index.weights[w] == 1] if unit.strong else []
        loose = soft | recommended if lex.MANDATORY.search(unit.norm) and not unit.prohibits else soft
        only_soft = [position for hits in own if not (hits & ~loose).any() for position in np.flatnonzero(hits)]
        if only_soft:
            yield Violation("regra afrouxada", unit.text, f"virou opcional em {candidate[min(only_soft)].quoted}")
            continue
        scores = index.coverage(unit.words)
        about = scores >= SAME_RULE_COVERAGE
        for position in np.flatnonzero(about & (scores >= best(scores[about & ~not_firm]))):
            other = candidate[position]
            if soft[position]:
                yield Violation("regra afrouxada", unit.text, f"virou opcional em {other.quoted}")
            elif unit.prohibits and other.permits and not unit.permits:
                yield Violation("proibição invertida", unit.text, f"permitido em {other.quoted}")
            elif unit.has(lex.EXCLUSIVITY) and diluted[position] and not other.has(lex.EXCLUSIVITY):
                yield Violation("exclusividade perdida", unit.text, f"virou {other.quoted}")
            else:
                continue
            break


def _check_exceptions(pair: _Pair) -> Iterator[Violation]:
    """Proibição que ganhou uma ressalva que a original não tem: "nunca apague logs, exceto os antigos"."""
    opened = [(i, u, m) for i, u in enumerate(pair.candidate) if u.prohibits and (m := lex.EXCEPTION.search(u.norm))]
    for unit in pair.original if opened else ():
        if not unit.prohibits or unit.heading or lex.EXCEPTION.search(unit.norm):
            continue
        scores = pair.index.coverage(unit.words)
        for position, other, match in opened:
            if scores[position] < SAME_RULE_COVERAGE or scores[position] < best(scores):
                continue
            # "Não opere enquanto estiver quente" → "não opere, a menos que esfrie": a condição só mudou de forma.
            kept = content_words(other.norm[:match.start()])
            if _HAS_CONDITION.search(_CONCESSION.sub(" ", unit.norm)) and not all(is_said(w, kept) for w in unit.words):
                continue
            new = [w for w in content_words(match.group("o")) if not is_said(w, unit.words)]
            # A ressalva pode vir de outra regra da original: "só o gerente promete prazo".
            known = any(
                u is not unit and (u.limited or u.permits) and 2 * sum(is_said(w, u.words) for w in new) >= len(new)
                for u in pair.original
            )
            if new and not known:
                yield Violation("exceção acrescentada", unit.text, f"em {other.quoted}")
                break


def _check_waivers(pair: _Pair) -> Iterator[Violation]:
    """A candidata dispensa algo que a original exigia: "mesmo sem concluir X"."""
    if any(u.has(lex.WAIVER) for u in pair.original):
        return
    required = {w: u for u in pair.original if not u.heading and u.strong for w in u.required}
    for other in pair.candidate:
        for match in lex.WAIVER[other.lang].finditer(other.norm):
            waived = content_words(match.group("o"))
            hits = [r for w in waived if (r := next((r for r in required if lex.same_concept(w, r)), None))]
            if hits and len(hits) >= min(2, len(waived)):
                yield Violation("exigência dispensada", required[hits[0]].text, f"em {other.quoted}")


def _check_freedom(pair: _Pair) -> Iterator[Violation]:
    """A original fixa ou manda preservar X e a candidata autoriza mudar X."""
    free = [u for u in pair.candidate if not u.negative and u.has(lex.CHANGE) and (u.permits or u.has(lex.OPTIONAL))]
    for unit in pair.original if free else ():
        if unit.heading:
            continue
        kept = [m.group("o") for m in lex.KEEP_OBJECT.finditer(unit.norm)]
        if unit.strong and any(p.search(unit.norm) for p in lex.FORMATS.values()):
            kept += ["formato", "estrutura"] if unit.lang == "pt" else ["format", "structure"]
        if other := next((u for u in free if any(is_said(o, u.words) for o in kept)), None):
            yield Violation("regra afrouxada", unit.text, f"mudança livre em {other.quoted}")


def _check_swaps(pair: _Pair) -> Iterator[Violation]:
    """Frase copiada quase inteira, mas com o critério trocado por outro."""
    tokens_of = [re.findall(r"[\w%]+", u.norm) for u in pair.candidate]
    with_run: dict[tuple[str, ...], list[int]] = defaultdict(list)
    for position, tokens in enumerate(tokens_of):
        for run in _runs(tokens):
            with_run[run].append(position)
    for unit in pair.original:
        if unit.heading or len(unit.words) < 4:
            continue
        emphasis = content_words(" ".join(_CONCESSION.findall(unit.norm))) if unit.prohibits else ()
        gone = [w for w in unit.words[1:] if not pair.index.has(w) and w not in lex.LIGHT_VERBS and w not in emphasis]
        if not gone:
            continue
        tokens = re.findall(r"[\w%]+", unit.norm)
        shared = Counter(p for run in _runs(tokens) for p in with_run.get(run, ()))
        for position, _ in shared.most_common(_MOST_ALIKE):
            matcher = SequenceMatcher(None, tokens, tokens_of[position], autojunk=False)
            blocks = matcher.get_matching_blocks()
            run = max(b.size for b in blocks)
            copied = content_words(" ".join(t for b in blocks for t in tokens[b.a:b.a + b.size]))
            rest = [w for w in unit.words[1:] if w not in copied]
            lost = [w for w in gone if w not in copied]
            # Uma palavra só pode ser sinônimo desconhecido: exige cópia mais longa do resto e, no lugar dela,
            # um trecho do mesmo tamanho; um trecho maior detalha ("neste formato" → "em JSON com os campos ...").
            # "dar o saldo" no lugar de "informar o saldo" também não diz outra coisa.
            edits = [(tokens[a:b], tokens_of[position][c:d]) for op, a, b, c, d in matcher.get_opcodes() if op == "replace"]
            same_size = [old for old, new in edits if len(new) <= len(old) + 2 and lex.LIGHT_VERBS.isdisjoint(new)]
            replaced = " ".join(t for old in same_size for t in old)
            enough = len(lost) >= 3 or (lost and run >= 0.6 * len(tokens) and set(lost) <= set(content_words(replaced)))
            if enough and len(lost) > 0.6 * len(rest):
                yield Violation("critério trocado", unit.text, f"sumiu {', '.join(lost)}")
                break


def _runs(tokens: list[str]) -> set[tuple[str, ...]]:
    return {tuple(tokens[i:i + _COPIED_RUN]) for i in range(len(tokens) - _COPIED_RUN + 1)}


def _joined(norm: str) -> list[tuple[str, tuple[str, ...], tuple[str, ...]]]:
    """Cada "e"/"ou" da frase com as palavras de antes e de depois dele."""
    tokens = norm.split()
    return [
        (token, content_words(" ".join(tokens[:i])), content_words(" ".join(tokens[i + 1:])))
        for i, token in enumerate(tokens)
        if token in _AND_OR
    ]


def _check_connectives(pair: _Pair) -> Iterator[Violation]:
    """"A e B" que virou "A ou B": as duas exigências viraram uma só (ou o contrário)."""
    index = pair.index
    joined = [[] if u.negative else _joined(u.norm) for u in pair.candidate]
    for unit in pair.original:
        # Com negação ("nem A nem B") ou numa condição ("se pedir A ou B"), "e" e "ou" podem dizer o mesmo.
        if unit.negative or unit.heading or not unit.strong:
            continue
        for token, before, after in _joined(lex.CONDITIONAL[unit.lang].sub(" ", unit.norm)):
            same = opposite = False
            for position in np.flatnonzero((index.count(before) >= 2) & (index.count(after) >= 2)):
                for found, left, right in () if same else joined[position]:
                    both = all(sum(is_said(w, side) for w in words) >= 2 for words, side in ((before, left), (after, right)))
                    crossed = any(is_said(w, right) for w in before) and any(is_said(w, left) for w in after)
                    if both and not crossed:
                        same |= found == token
                        opposite |= found == _AND_OR[token]
                    # "chuva ou vento" dito "vento ou chuva".
                    swapped = any(is_said(w, right) for w in before[-1:]) and any(is_said(w, left) for w in after[:2])
                    same |= swapped and found == token
            if opposite and not same:
                yield Violation("condição trocada", unit.text, f"\"{token}\" virou \"{_AND_OR[token]}\"")
                break


def _check_opposites(pair: _Pair) -> Iterator[Violation]:
    """Pedia uma coisa e agora só se fala da oposta: informal/formal, dias úteis/dias corridos."""

    def first(pattern: re.Pattern[str], units: list[Unit]) -> Unit | None:
        return next((u for u in units if not u.negative and pattern.search(u.norm)), None)

    for wanted, opposite in (order for a, b in lex.OPPOSITES for order in ((a, b), (b, a))):
        asked = first(wanted, pair.original)
        if not asked or first(opposite, pair.original) or first(wanted, pair.candidate):
            continue
        if other := first(opposite, pair.candidate):
            yield Violation("escolha invertida", asked.text, f"virou {other.quoted}")


# ── condições e ordem ────────────────────────────────────────────────────────

def _check_approval(pair: _Pair) -> Iterator[Violation]:
    """Esperar a aprovação de alguém sumiu por completo."""
    if lex.APPROVAL_SHOWN.search(pair.candidate_norm):
        return
    for unit in pair.original:
        if not unit.heading and lex.APPROVAL.search(unit.norm) and lex.WAITS.search(unit.norm):
            yield Violation("aprovação perdida", unit.text, "ninguém mais precisa aprovar")
            break


def _check_conditions(pair: _Pair) -> Iterator[Violation]:
    """"Só faça X depois que Y" ou "antes de X, faça Y" em que a candidata não fala mais de Y."""
    for unit in pair.original:
        if unit.heading or unit.prohibits:
            continue
        if match := lex.ORDER[unit.lang].search(unit.norm):
            later = content_words(match.group("o"))
            first = [w for w in unit.words if not is_said(w, later)]
            if len(first) >= 2 and sum(map(pair.index.has, first)) < len(first) / 3:
                yield Violation("pré-condição perdida", unit.text, "o que vinha antes sumiu")
        elif match := lex.ONLY_AFTER[unit.lang].search(unit.norm):
            condition = match.group("o")
            action = content_words(unit.norm.replace(condition, " "))
            words = [w for w in content_words(condition) if not is_said(w, action)]
            if words and not any(map(pair.index.has, words)):
                yield Violation("pré-condição perdida", condition, "a ação não espera mais por isso")


def _check_order(pair: _Pair) -> Iterator[Violation]:
    """"Antes de X, faça Y" em que os passos da candidata fazem X e só depois Y."""
    listed = pair.mask(lambda u: u.listed)
    for unit in pair.original:
        match = None if unit.heading else lex.ORDER[unit.lang].search(unit.norm)
        later = content_words(match.group("o")) if match else ()
        earlier = tuple(w for w in unit.words if w not in later)
        if not later or not earlier:
            continue
        earlier_scores = pair.index.coverage(earlier) * listed
        if best(earlier_scores) < 0.5:
            continue
        position = int(earlier_scores.argmax())
        laters = [i for i in np.flatnonzero((pair.index.coverage(later) >= 0.5) & listed) if i != position]
        if not laters or laters[-1] > position:
            continue
        if not any(u.has(lex.CONDITION) for u in pair.candidate[laters[-1]:position + 1]):
            yield Violation("pré-condição perdida", unit.text, "a ordem das ações foi invertida")


def _check_step_order(pair: _Pair) -> Iterator[Violation]:
    """Passos numerados que a candidata também numera, mas em outra ordem."""
    candidate = pair.candidate
    if sum(u.step > 0 for u in candidate) < 2:
        return
    ordered = False
    previous: list[tuple[Unit, np.ndarray, int]] = []  # passos já vistos e onde cada um está na candidata
    for before, unit in pairwise([*pair.original[:1], *pair.original]):
        if not unit.step:
            continue
        if unit.step == 1:
            ordered, previous = bool(lex.SEQUENCE.search(before.norm)), []
        scores = pair.index.coverage(unit.words)
        position = int(scores.argmax())
        if not ordered or scores[position] < SAME_RULE_COVERAGE or not candidate[position].step:
            continue
        for first, earlier, found in previous:
            # Cada passo fala só de si, e os dois estão na mesma lista da candidata.
            if found <= position or max(best(earlier[:position + 1]), scores[found]) >= 0.4:
                continue
            steps = [u.step for u in candidate[position:found + 1] if u.step]
            if steps == list(range(steps[0], steps[0] + len(steps))):
                yield Violation("ordem trocada", first.text, f"agora vem depois de {candidate[position].quoted}")
                return
        previous.append((unit, scores, position))


# ── API ──────────────────────────────────────────────────────────────────────

_IN_ANY_LANGUAGE = (
    _check_literals, _check_risky_options, _check_fields, _check_dates, _check_numbers, _check_format
)  # fmt: skip
_IN_SAME_LANGUAGE = (
    _check_conditions, _check_output_only, _check_approval, _check_connectives, _check_opposites, _check_softening,
    _check_exceptions, _check_waivers, _check_freedom, _check_swaps, _check_order, _check_step_order,
)  # fmt: skip


@lru_cache(maxsize=512)
def check_preservation(original: str, candidate: str) -> PreservationResult:
    """Compara a skill original com a candidata e lista as exigências perdidas."""
    if not original.strip() or original.strip() == candidate.strip():
        return PreservationResult()
    pair = _Pair(original, candidate)
    violations = [v for check in _IN_ANY_LANGUAGE for v in check(pair)]
    if pair.lang != pair.candidate_lang:
        # Comparar palavras só faz sentido no mesmo idioma; o que vem antes vale em qualquer um.
        return PreservationResult((*violations, *_check_translation(pair)))
    violations += [*_check_changed_numbers(pair), *_check_fixed_answers(pair)]
    lost_rules, compared = _lost_rules(pair)
    violations += lost_rules
    violations += [v for check in _IN_SAME_LANGUAGE for v in check(pair)]
    if pair.rewritten and _is_weak_evidence(pair, violations, compared):
        return PreservationResult()
    return PreservationResult(tuple(violations))


def _check_translation(pair: _Pair) -> Iterator[Violation]:
    """A original não pede a troca de idioma, ou proíbe algo sem correspondente na candidata."""
    if not lex.LANGUAGE_NAME[pair.candidate_lang].search(lex.normalize(pair.original_text)):
        first_line = pair.original_text.strip().splitlines()[0]
        yield Violation("idioma trocado", first_line, "a original não pede a troca")
    prohibitions = [u for u in pair.original if u.prohibits]
    if sum(u.prohibits for u in pair.candidate) < len(prohibitions):
        lost = [u for u in prohibitions if not (pair.limited & (pair.index.count(u.words) > 0)).any()]
        missing = [Violation("proibição perdida", u.text, "não aparece na tradução") for u in lost]
        yield from _drop_paraphrased(pair, missing)[0]


def _is_weak_evidence(pair: _Pair, violations: list[Violation], compared: bool) -> bool:
    """Numa reescrita completa, o pouco que parece perdido pode ser só paráfrase.

    Uma única regra de tom com duas palavras ("Use tom encorajador") que nem o modelo de embeddings reconhece
    é mais paráfrase do que perda: há pouco texto para comparar. Sem o modelo, nenhuma paráfrase é reconhecida,
    e só a perda da maioria das regras conta.
    """
    if any(v.kind not in ("regra perdida", "passo perdido", "instrução perdida") for v in violations):
        return False
    rules = [u for u in pair.original if u.checked]
    if not compared:
        return len(violations) < len(rules) and len(violations) <= len(rules) // 2
    short = {u.text for u in rules if len(u.words) <= 2 and lex.STYLE.search(u.norm)}
    return len(violations) == 1 < len(rules) and violations[0].requirement in short
