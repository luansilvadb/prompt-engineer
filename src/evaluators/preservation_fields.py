"""Campos do formato de saída: chaves de um JSON ou YAML de exemplo, rótulos de um modelo e colunas de tabela."""

import re
from dataclasses import dataclass

from src.evaluators import preservation_lexicon as lex
from src.evaluators.preservation_text import DATA_OBJECT, FENCED, TEMPLATE_LANGUAGES, content_words, is_said

_STRING_VALUE = re.compile(r":\s*(\"[^\"\n]*\"|'[^'\n]*')")
_OBJECT_KEY = re.compile(r"(?:^|[{,\[])\s*(?:\"([^\"\n]+)\"|'([^'\n]+)'|([A-Za-z_][\w-]*))\s*:(?!//)", re.MULTILINE)
_LABEL = re.compile(r"^\s*(?:[-*+]\s+)?(?:\*\*)?([A-Za-zÀ-ÿ_][^:\n\"'{}()<>=]{0,40}?)(?:\*\*)?:(?:\*\*)?(?:\s|$)", re.MULTILINE)
_BARE_LABELS = re.compile(r"(?:^[ \t]*(?:[-*+][ \t]+)?[A-Za-zÀ-ÿ][^:\n]{0,40}:[ \t]*(?:\n|\Z)){3,}", re.MULTILINE)
# A linha "|---|" pode faltar; "+---+" em volta é um desenho, não uma tabela.
_TABLE = re.compile(
    r"^(?<!\+\n)[ \t]*\|(?P<head>.+)\|[ \t]*(?:\n[ \t]*\|(?:[ \t]*:?-+:?[ \t]*\|)+[ \t]*)?$(?P<body>(?:\n[ \t]*\|.*)*)(?!\n[ \t]*\+)",
    re.MULTILINE,
)
_PLACEHOLDER_CELL = re.compile(r"[\s.…_-]*|<.*>|\{.*\}|\[.*\]")
# Onde um campo continua pedido sem aparecer no exemplo: código em linha, aspas ou "com a coluna X".
_NAMED = re.compile(r"`[^`\n]+`|\"[^\"\n]+\"|“[^”\n]+”")
_FIELD_LINE = lex.any_word("campos?", "chaves?", "colunas?", "fields?", "keys?", "columns?", "propriedades?", "properties")


@dataclass(frozen=True)
class Fields:
    """O que o texto mostra: chaves (valem letra por letra), rótulos e colunas (valem por conceito)."""

    keys: tuple[str, ...]
    labels: tuple[str, ...]
    columns: tuple[str, ...]
    sample_table: bool  # a tabela é um modelo de resposta, sem dados nas linhas


def _read_fields(text: str) -> Fields:
    keys: list[str] = []
    labels: list[str] = []
    if found := DATA_OBJECT.search(text):
        bare = _STRING_VALUE.sub(': ""', found.group(0))
        keys = [next(filter(None, m.groups())) for m in _OBJECT_KEY.finditer(bare)]
    for language, body in FENCED.findall(text):
        if language.lower() in TEMPLATE_LANGUAGES and not DATA_OBJECT.search(body):
            (keys if language.lower() in ("yaml", "yml") else labels).extend(_LABEL.findall(body))
    for block in _BARE_LABELS.findall(text):  # modelo fora de um bloco: "Posto:", "Vigilante:", "Ocorrência:"
        labels += _LABEL.findall(block)
    tables = list(_TABLE.finditer(text))
    columns = [cell.strip() for t in tables for cell in t.group("head").split("|")]
    cells = [c for t in tables for c in t.group("body").replace("\n", "|").split("|")]
    return Fields(
        *(tuple(dict.fromkeys(n for name in names if (n := lex.normalize(name)))) for names in (keys, labels, columns)),
        sample_table=all(_PLACEHOLDER_CELL.fullmatch(c.strip()) for c in cells),
    )


def missing_fields(original: str, candidate: str) -> list[str]:
    """Campos que a original mostra e a candidata não mostra nem cita."""
    asked, shown = _read_fields(original), _read_fields(candidate)
    anywhere = lex.normalize(candidate.replace("_", " ").replace("-", " "))
    named = " ".join(
        lex.normalize(line) if _FIELD_LINE.search(lex.normalize(line)) else " ".join(map(lex.normalize, _NAMED.findall(line)))
        for line in candidate.splitlines()
    )

    def is_there(name: str, same_kind: tuple[str, ...], by_concept: bool) -> bool:
        if name in same_kind:
            return True
        # Se a candidata mostra um exemplo próprio, a palavra solta no texto não prova que o campo continua nele.
        text = f"{' | '.join(same_kind)} | {named}" if same_kind else anywhere
        if re.search(rf"(?<![\w-]){re.escape(name if same_kind else name.replace('_', ' ').replace('-', ' '))}(?!\w)", text):
            return True
        words = content_words(name) if by_concept else ()
        present = re.findall(r"[a-z][a-z0-9_]*", text) if words else []
        return bool(words) and all(is_said(w, present) for w in words)

    missing = [k for k in asked.keys if not is_there(k, shown.keys + shown.labels, by_concept=False)]
    missing += [n for n in asked.labels if not is_there(n, shown.labels + shown.keys, by_concept=True)]
    # Tabela de dados que virou lista perde o cabeçalho sem perder o conteúdo.
    if shown.columns or asked.sample_table:
        missing += [c for c in asked.columns if not is_there(c, shown.columns, by_concept=True)]
    return missing
