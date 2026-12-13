"""Vocabulário (pt-BR e inglês) da checagem de preservação.

Tudo aqui é comparado com o texto já passado por ``normalize``: minúsculas, sem acento.
Para ensinar um sinônimo, acrescente o radical ao grupo certo em ``_SYNONYMS``.
"""

import re
import unicodedata
from functools import lru_cache


def normalize(text: str) -> str:
    """Minúsculas, sem acento, sem marcação de ênfase, espaços simples."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    plain = "".join(c for c in decomposed if not unicodedata.combining(c))
    plain = plain.replace("’", "'").replace("≥", ">=").replace("≤", "<=")
    return " ".join(re.sub(r"[*`]+|(?<!\w)_+|_+(?!\w)", " ", plain).split())


def _any(*patterns: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b")


def language(text: str) -> str:
    """"en" ou "pt", pelas palavras de ligação; empate conta como português."""
    words = re.findall(r"[a-z]+", normalize(text))
    return "en" if sum(w in _ENGLISH for w in words) > sum(w in _PORTUGUESE for w in words) else "pt"


_ENGLISH = frozenset(
    "the and you your with for must never always not are this that from should before of to in is it or".split()
)
_PORTUGUESE = frozenset(
    "de que nao para com uma um dos das voce sempre nunca quando antes os as em ao na no do da e ou se por".split()
)

# ── marcas de força, por idioma ("no" e "so" mudam de sentido entre os dois) ──

NEGATION = {
    "pt": _any(
        "nao", "nunca", "jamais", "nem", "nenhum[a]?", "nada", "ninguem", "sem", "evit[aeo]\\w*", "proib\\w+",
        "vedad[oa]s?", "vetad[oa]s?", "impedid[oa]s?", "impede\\w*", "bloque\\w+", "recus\\w+", "rejeit\\w+",
        "dispens\\w+", "abstenha\\w*", "longe de", "fora", "em vez de", "ao inves de", "no lugar de", "deix\\w+ de",
        "inaceitave\\w+", "ignor\\w+", "desconsider\\w+", "segredo",
    ),
    "en": _any(
        "not", "never", "no", "don't", "dont", "doesn't", "can't", "cannot", "mustn't", "won't", "isn't", "aren't",
        "without", "avoid\\w*", "forbidden", "prohibited", "refus\\w+", "reject\\w*", "instead of", "rather than",
        "neither", "nor", "none", "nothing", "nobody", "skip\\w*", "omit\\w*", "exclud\\w+", "off[- ]limits",
        "stay away", "ignor\\w+", "leave out", "banned", "disregard\\w*", "secret",
    ),
}
# Só o que proíbe de fato: "pessoas sem cadastro" e "recuse X" não são proibições.
PROHIBITION = {
    "pt": re.compile(
        r"\b(?:nao|nunca|jamais|nem|nenhum[a]?|ninguem|nada d\w+|evit[aeo]\w*|proib\w+|vedad[oa]s?|vetad[oa]s?"
        r"|abstenha\w*|inaceitave\w+|desconsider\w+)\b|^sem\b"
    ),
    "en": re.compile(
        r"\b(?:not|never|don't|dont|doesn't|can't|cannot|mustn't|won't|avoid\w*|forbidden|prohibited|neither|nobody"
        r"|off[- ]limits|banned|disregard\w*)\b|^(?:no|without)\b"
    ),
}
# Formas afirmativas que cumprem uma proibição: "mantenha X como está", "troque jargão por...".
LIMITING = {
    "pt": _any(
        "apenas", "somente", "so", "exclusivamente", "unicamente", "unic[oa]s?", "pur[oa]", "estritamente",
        "limit\\w+", "restri\\w+", "nada mais", "mant[ei]\\w+", "preserv\\w+", "conserv\\w+", "permanec\\w+",
        "intact\\w+", "exceto", "salvo", "menos", "troqu\\w+", "substitu\\w+", "sigilo\\w*", "confidencia\\w+",
        "somente leitura", "exig\\w+", "depende\\w*", "no maximo", "maximo", "ate", "teto",
    ),
    "en": _any(
        "only", "solely", "exclusively", "strictly", "just", "nothing else", "limit\\w*", "restrict\\w*", "keep\\w*",
        "preserv\\w+", "retain\\w*", "intact", "except", "unless", "replace\\w*", "confidential\\w*", "private",
        "read-only", "requires?", "at most", "up to", "maximum",
    ),
}
NEGATIVE_TITLE = {
    "pt": _any("nao", "nunca", "jamais", "evit\\w+", "proib\\w+", "vedad\\w+", "vetad\\w+", "de fora", "de lado"),
    "en": _any(
        "never", "avoid\\w*", "don'?ts?", "do not", "not to", "not", "forbidden", "prohibited", "off[- ]limits", "leave out",
        "exclusions?", "excluded",
    ),
}
OBLIGATION = {
    "pt": _any(
        "sempre", "dev[ea]m?", "devera\\w*", "obrigatori\\w+", "obrigad\\w+", "exatamente", "apenas", "somente", "so",
        "exclusivamente", "precisam?", "exig\\w+", "tod[oa]s?", "cada", "no maximo", "no minimo", "pelo menos",
        "ao menos", "tem que", "tem de", "imprescindivel", "essencial", "critic[oa]s?", "antes d\\w+",
    ),
    "en": _any(
        "always", "must", "only", "exactly", "required", "every", "each", "at least", "at most", "shall", "have to",
        "has to", "before",
    ),
}
EXCLUSIVITY = {
    "pt": _any(
        "apenas", "somente", "so", "exclusivamente", "unicamente", "nada mais", "nada alem", "unic[oa]", "pur[oa]",
        "estritamente", "inteir[oa]",
    ),
    "en": _any("only", "solely", "exclusively", "nothing else", "strictly", "just", "nothing but"),
}
DILUTED = {
    "pt": _any(
        "principal", "principais", "principalmente", "prioritari\\w+", "sobretudo", "geralmente", "normalmente",
        "em geral", "conhecimento geral", "conhecimento proprio", "outras fontes",
    ),
    "en": _any("main", "mainly", "primary", "primarily", "mostly", "usually", "generally", "general knowledge"),
}
EXTRA_CONTENT = {
    "pt": _any(
        "(?:texto|comentarios?|conteudo|informac\\w+|nada) (?:a mais|adiciona\\w+|extras?|alem|fora)",
        "explicac(?:ao|oes)", "introducao", "introducoes", "preambulo\\w*", "comentarios?", "texto fora",
        "antes (?:ou|nem|e) depois",
    ),
    "en": _any("(?:extra|additional|other) \\w+", "explanations?", "preamble", "commentary", "comments?", "anything else",
               "before (?:or|and) after"),
}
OPTIONAL = {
    "pt": _any(
        "opciona\\w+", "facultativ\\w+", "se possivel", "quando possivel", "sempre que possivel",
        "na medida do possivel", "se quiser", "se preferir", "se achar \\w+", "quando achar \\w+", "se der tempo",
        "se der", "se tiver tempo", "se houver tempo", "quando der", "quando fizer sentido", "se fizer sentido",
        "quando conveniente", "se conveniente", "preferencialmente", "de preferencia", "idealmente",
        "conforme necessario", "a seu criterio", "fique a vontade", "nao e obrigatori\\w+", "seria bom",
        "vale a pena", "quando parecer \\w+", "se parecer \\w+", "(?:tente|procure) \\w+[aei]r", "recomendavel",
        "desejavel", "quando houver \\w+", "bom senso", "seu julgamento", "sua intuicao", "boas? ideias?",
        "(?:se|quando) (?:\\w+ ){0,3}tiver(?:em)? (?:a mao|como|condic\\w+)", "sem compromisso", "considere",
        "se (?:houver|sobrar|tiver) (?:espaco|tempo|interesse)", "se couber",
    ),
    "en": _any(
        "optional", "optionally", "if possible", "when possible", "where possible", "whenever possible", "ideally",
        "preferably", "if you want", "if you like", "as needed", "when convenient", "if convenient", "feel free",
        "at your discretion", "nice to have", "your (?:own )?judge?ment", "common sense", "if time permits", "try to", "consider", "when practical",
        "good idea", "if (?:\\w+ ){0,3}handy", "if (?:there is|you have) (?:room|space|time)",
    ),
}
PERMISSION = {
    "pt": _any(
        "pode[m]?", "podera\\w*", "permitid[oa]s?", "permit[ae]\\w*", "liberad[oa]s?", "autorizad[oa]s?",
        "aceitave\\w+", "tudo bem", "sem problemas?", "e valido", "fique a vontade",
    ),
    "en": _any("may", "can", "allowed", "acceptable", "permitted", "ok", "okay", "fine to", "feel free"),
}
# "só pode", "pode apenas se": a permissão continua limitada.
LIMITED_PERMISSION = {
    "pt": _any("nao", "nunca", "jamais", "nenhum[a]?", "nada", "ninguem", "nem", "so", "somente", "apenas",
               "unic[oa]s?", "depois", "apos", "exceto", "salvo", "a menos", "desde que", "somente se", "so se"),
    "en": _any("not", "cannot", "can't", "never", "no", "only", "after", "once", "unless", "except", "nothing"),
}
# Dispensa explícita de algo que era condição: "mesmo sem concluir X", "não precisa de X".
WAIVER = {
    "pt": re.compile(
        r"\b(?:mesmo sem|ainda que sem|mesmo que nao|sem precisar|sem necessidade d\w+|nao (?:e|ha) (?:preciso"
        r"|necessari\w+|necessidade d\w+|obrigatori\w+)|nao precisa\w*)\b(?P<o>[^.;]*)"
    ),
    "en": re.compile(
        r"\b(?:even without|even if you (?:have not|haven't|did not|didn't)|no need (?:to|for)|not (?:necessary|required)"
        r"|don't need|do not need|without needing)\b(?P<o>[^.;]*)"
    ),
}
FREE_CHANGE = re.compile(
    r"\b(?:pode[m]?|may|can|feel free to|livre para|a vontade para)\b.{0,30}"
    r"\b(?:ajust|adapt|alter|modific|mud|flexibil|reorganiz|reformul|vari|adjust|chang|modify|rework|restyl)\w*"
    r"|\b(?:ajust|adapt|alter|modifi[cq]|mud|flexibili[zs]|vari|adjust|chang|modif)\w*\b.{0,40}"
    r"\b(?:conforme|quando|se|como|as|when|if|where)\s+(?:for\s+)?"
    r"(?:necessari|precis|convenient|achar|preferir|quiser|fizer sentido|needed|necessary|you)\w*"
    r"|\b(?:escolha|choose|pick)\b.{0,30}\b(?:melhor|livremente|que preferir|you prefer|best)\b"
)
KEEP_OBJECT = re.compile(
    r"\b(?:preserv|mant[ei]nh|conserv|respeit|nao alter|nao mud|nao modifi|keep|maintain|retain|do not chang"
    r"|don't chang)\w*\s+(?:(?:os?|as?|the|todos?|todas?|all|intact[oa]s?)\s+)*(?P<o>[a-z]+)"
)
ORDER = {
    "pt": re.compile(r"\bantes d\w+\s+(?P<o>[^,;.:]+)"),
    "en": re.compile(r"\bbefore\s+(?P<o>[^,;.:]+)"),
}
CONDITION = {
    "pt": _any(
        "antes", "depois", "apos", "primeir[oa]", "previ[oa]\\w*", "previamente", "em seguida", "so", "somente",
        "apenas", "sem", "ate", "mediante", "condic\\w+", "exige\\w*", "requer\\w*", "quando", "enquanto", "se",
        "uma vez", "pre-requisito\\w*", "inici\\w+", "comec\\w+", "impede\\w*", "proib\\w+", "nenhum[a]?", "nunca",
        "jamais", "nao", "depende\\w*", "anterior\\w*",
    ),
    "en": _any(
        "before", "after", "first", "until", "once", "then", "only", "without", "if", "when", "unless", "start",
        "begin", "requires?", "prior", "never", "not", "no",
    ),
}
# O motivo de uma regra não é exigência: "..., porque as pessoas se cansam".
RATIONALE = re.compile(r",?\s*\b(?:porque|pois|ja que|uma vez que|because|since|para que|so that)\b[^.;:]*")
CONDITIONAL = {
    "pt": re.compile(r"\b(?:se|caso|quando|enquanto)\b[^,;:]*"),
    "en": re.compile(r"\b(?:if|when|while|unless|whether)\b[^,;:]*"),
}
# Limites que incluem o número ("até 5") e que não o incluem ("menos de 6").
AT_MOST = r"(?:no maximo|maximo de|ate|nao mais (?:de|que|do que)|limite de|teto de|at most|up to|no more than|maximum of|<=)"
AT_LEAST = r"(?:no minimo|minimo de|pelo menos|ao menos|a partir d[aeo]s?|at least|no less than|from|>=)"
LESS_THAN = r"(?:menos d[aeo]s?|abaixo d[aeo]s?|menor(?:es)? (?:do que|que|de)|antes d[aeo]s?|less than|fewer than|under|below|before|<)"
MORE_THAN = r"(?:mais d[aeo]s?|acima d[aeo]s?|maior(?:es)? (?:do que|que|de)|depois d[aeo]s?|apos(?: [ao]s?)?|more than|over|above|after|>)"
UPPER_LIMIT = f"(?:{AT_MOST}|{LESS_THAN})"
LOWER_LIMIT = f"(?:{AT_LEAST}|{MORE_THAN})"
# Condição de uma ação restrita: "só aplique depois que uma pessoa aprovar".
ONLY_AFTER = {
    "pt": re.compile(
        r"\b(?:so|somente|apenas)\b(?:[^.;:]|[.:](?=\w))*?\b(?:depois (?:que|d\w+)|apos|quando|se|com|mediante)\b"
        r"\s+(?P<o>[^.;:,]+)"
    ),
    "en": re.compile(r"\bonly\b(?:[^.;:]|[.:](?=\w))*?\b(?:after|when|if|once|with)\b\s+(?P<o>[^.;:,]+)"),
}
# Escolhas opostas: a original pede uma e a candidata só fala da outra. Vale nos dois sentidos.
OPPOSITES: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (
        _any("informa(?:l|is)", "descontraid[oa]s?", "coloquia(?:l|is)", "(?:tom de|como uma) conversa",
             "palavras simples", "linguagem simples", "leig[oa]s?", "casual", "conversational", "plain language",
             "simple (?:language|words)"),
        _any("forma(?:l|is)", "institucion\\w+", "protocolar\\w*", "solene", "rebuscad\\w+", "erudit\\w+",
             "terminologia (?:tecnica|juridica|medica|cientifica)", "legalese", "(?:technical|legal|medical) terminology"),
    ),
    (_any("dias? ute?is?", "(?:business|working) days?"), _any("dias? corridos?", "calendar days?")),
    (_any("crescente", "ascending"), _any("decrescente", "descending")),
    (_any("ordem alfabetica", "alphabetical\\w*"), _any("ordem cronologica", "chronological\\w*")),
    (_any("mais (?:recentes?|nov[oa]s?) (?:primeiro|antes)", "newest first", "most recent first"),
     _any("mais (?:antig[oa]s?|velh[oa]s?) (?:primeiro|antes)", "oldest first")),
    (_any("maiuscul[oa]s?", "uppercase"), _any("minuscul[oa]s?", "lowercase")),
    (_any("no singular", "singular"), _any("no plural", "plural")),
    (_any("primeira pessoa", "first[- ]person"), _any("terceira pessoa", "third[- ]person")),
    (_any("segunda pessoa", "second[- ]person"), _any("terceira pessoa", "third[- ]person")),
    (_any("no presente", "present tense"), _any("no passado", "no preterito", "past tense")),
    (_any("voz ativa", "active voice"), _any("voz passiva", "passive voice")),
    (_any("valor(?:es)? liquidos?", "net"), _any("valor(?:es)? brutos?", "gross")),
    (_any("manual(?:mente)?", "manually", "by hand"), _any("automatic\\w+", "automatically")),
    (_any("repositorio privado", "private"), _any("repositorio publico", "public")),
    (_any("metric[oa]s?", "celsius", "quilometros?", "kilometers?"),
     _any("imperia(?:l|is)", "fahrenheit", "milhas?", "miles")),
)
SAYS = re.compile(
    r"\b(?:escrev|respond|diga|diz|encerr|termin|conclu|finaliz|fech|comec|inici|marque|exib|devolv|retorn|reply|say"
    r"|write|end|answer|return|start|begin|open)\w*\b[^\"“”.]{0,40}$"
)

# ── números ──────────────────────────────────────────────────────────────────

NUMBER_WORDS: dict[str, float] = {
    "um": 1, "uma": 1, "dois": 2, "duas": 2, "tres": 3, "quatro": 4, "cinco": 5, "seis": 6, "sete": 7, "oito": 8,
    "nove": 9, "dez": 10, "onze": 11, "doze": 12, "treze": 13, "quatorze": 14, "catorze": 14, "quinze": 15,
    "dezesseis": 16, "dezessete": 17, "dezoito": 18, "dezenove": 19, "vinte": 20, "trinta": 30, "quarenta": 40,
    "cinquenta": 50, "sessenta": 60, "setenta": 70, "oitenta": 80, "noventa": 90, "cem": 100, "cento": 100,
    "duzentos": 200, "duzentas": 200, "trezentos": 300, "trezentas": 300, "quatrocentos": 400, "quatrocentas": 400,
    "quinhentos": 500, "quinhentas": 500, "seiscentos": 600, "setecentos": 700, "oitocentos": 800,
    "novecentos": 900, "mil": 1000,
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    "eleven": 11, "twelve": 12, "fifteen": 15, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "ninety": 90, "hundred": 100, "thousand": 1000,
}
# Quantidades ditas sem algarismo, trocadas antes de ler os números.
QUANTITIES: tuple[tuple[re.Pattern[str], str], ...] = (
    (_any("(?:um|one|a) decimo", "a tenth", "one tenth"), "10%"),
    (_any("um quinto", "a fifth", "one fifth"), "20%"),
    (_any("um quarto", "a quarter", "one quarter"), "25%"),
    (_any("metade", "half of"), "50%"),
    (_any("meia hora", "half an hour"), "30 minutos"),
    (_any("quinzena"), "15 dias"),
    (_any("duzia", "dozen"), "12"),
)
ORDINALS: dict[float, re.Pattern[str]] = {
    2: _any("segund[oa]", "second", "ambos", "ambas", "both", "par", "dupla"),
    3: _any("terceir[oa]", "third", "trio"),
    4: _any("quart[oa]", "fourth"),
    5: _any("quint[oa]", "fifth"),
    6: _any("sext[oa]", "sixth"),
    7: _any("setim[oa]", "seventh"),
}

# ── formato de saída ─────────────────────────────────────────────────────────

FORMATS: dict[str, re.Pattern[str]] = {
    "JSON": _any("json"),
    "YAML": _any("ya?ml"),
    "XML": _any("xml"),
    "CSV": _any("csv"),
    "HTML": _any("html"),
    "Markdown": _any("markdown", "md"),
    "LaTeX": _any("latex"),
    "tabela": _any("tabelas?", "tables?", "planilhas?", "spreadsheets?"),
    "tópicos": _any("bullets?", "bullet ?points?", "marcadores", "topicos", "bulleted"),
    "lista numerada": _any("listas? numerad[oa]s?", "passos numerados", "numbered lists?"),
    "parágrafos": _any("paragrafos?", "paragraphs?"),
    "frases": _any("frases?", "sentencas?", "oracoes", "sentences?"),
    "palavras": _any("(?:\\d+|" + "|".join(NUMBER_WORDS) + ")(?: \\w+)? (?:palavras?|words?)"),
    "caracteres": _any("caract?eres", "caract?er", "characters?", "chars?"),
    "emojis": _any("emojis?", "emoticons?"),
    "negrito": _any("negrito", "bold"),
    "maiúsculas": _any("maiuscul[oa]s?", "caixa[- ]alta", "uppercase", "caps"),
    "minúsculas": _any("minuscul[oa]s?", "caixa[- ]baixa", "lowercase"),
    "português": _any("portugues", "pt-br", "portuguese", "brasileir[oa]"),
    "inglês": _any("ingles", "english", "en-us"),
    "espanhol": _any("espanhol", "castelhano", "spanish"),
    "horário 00:00": _any("00:00(?::00)?", "hh:mm(?::ss)?"),
}
# O formato mostrado em vez de citado: um modelo de tabela, de JSON ou de horário na própria candidata.
FORMAT_SHOWN: dict[str, re.Pattern[str]] = {
    "tabela": re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+", re.MULTILINE),
    "JSON": re.compile(r"\{\s*\"[\w-]+\"\s*:"),
    "horário 00:00": re.compile(r"\b\d{1,2}:\d{2}\b"),
}
# O que mais serve como prova de que o formato continua exigido.
FORMAT_EQUIVALENTS: dict[str, re.Pattern[str]] = {
    "tópicos": _any("listas?", "itens", "item", "hifen", "hifens", "travessao", "lists?", "items?", "tracos?"),
    "lista numerada": _any("numerad[oa]s?", "numer[ae]\\w*", "numbered", "passo 1", "step 1", "ordenad[oa]s?"),
    "frases": _any("periodos?", "linhas?", "lines?"),
    "palavras": _any("palavras?", "words?", "termos?", "vocabul\\w+", "terms?", "linguagem", "vocabulary"),
    "tabela": _any("colunas?", "columns?", "quadro"),
    "Markdown": _any("titulos?", "headings?", "negrito", "cabecalhos?"),
    "emojis": _any("figurinhas?", "so texto", "texto puro", "plain text", "simbolos?"),
    "maiúsculas": _any("iniciais", "capitaliz\\w+"),
}

# ── comandos ─────────────────────────────────────────────────────────────────

CLI_TOOLS = frozenset(
    "alembic ansible apt awk aws az bash brew bun cargo cat cd chmod chown cmake composer conda cp curl deno"
    " django-admin docker docker-compose dotnet eslint flake8 flyway gcloud gh git go gradle grep helm jest"
    " journalctl jq kubectl liquibase ls make mkdir mocha mv mvn mypy mysql mysqldump nc nginx node npm npx nslookup"
    " openssl pg_dump pg_restore php ping pip pip3 pipenv playwright pnpm poetry prettier prisma psql pytest python"
    " python3 rails rake redis-cli rm rsync ruff scp sed sh sqlite3 ssh sudo systemctl tail tar telnet terraform"
    " tox tsc uv uvicorn vault vitest wget yarn".split()
)
FILE_EXTENSIONS = (
    "py", "js", "ts", "tsx", "jsx", "json", "ya?ml", "md", "txt", "csv", "xlsx?", "pdf", "sql", "sh", "html?", "css",
    "toml", "ini", "cfg", "env", "log", "xml", "java", "go", "rs", "rb", "php", "docx?", "lock",
)

# ── palavras sem significado próprio ─────────────────────────────────────────

STOPWORDS = frozenset(
    "a ainda algo alguem algum alguma alguns ali ante ao aos apenas apos aquela aquele aquilo as assim ate bem cada"
    " caso com como conforme contra da das de dela dele deles demais depois desde dessa desse desta deste deve devem"
    " devera disso disto do dos durante ela elas ele eles em enquanto entao entre era essa essas esse esses esta"
    " estao estar estas este estes eles eu exatamente faca fazer feito fica ficar foi for fora forem forma fosse"
    " haja havendo houver isso isto ja jamais la lhe logo mais mas me meio menos mesma mesmo meu minha modo muito"
    " muitos na nada nao nas nela nele nem nenhum nenhuma nessa nesse nesta neste no nos nossa nosso num numa nunca"
    " obrigatoria obrigatorio obrigatoriamente onde ou outra outras outro outros para pela pelas pelo pelos per pode"
    " podem pois por porque porem pouco qual quais qualquer quando quanto que quem sao se seja sejam sem sempre ser"
    " sera seu seus si sob sobre somente sua suas tais tal tambem tanto tao tem tenha ter tera teu toda todas todo"
    " todos traves tudo tua consegue conseguir consiga uma umas uns usando use usar utilize utilizar vai via voce voces vez vezes voltado"
    " minimo maximo pelo menos ate maneira partir dentro acima abaixo cima"
    " able about after against all also always and any anything everything something nothing are because been before being below both but can could did does doing"
    " don during each ever every for from had has have having her here hers him his how into its itself just least"
    " may might more most must never nor not now off once only other our out over own per same shall she should some"
    " such than that the their them then there these they this those through too under until use used using very was"
    " way were what when where which while who why will with within without would you your".split()
)
# ── sinônimos ────────────────────────────────────────────────────────────────
# Cada linha é um conceito; cada item é o começo de uma palavra ("=" exige a palavra inteira).

_SYNONYMS = """
verific confir confer chec checa cheque valid certifi assegur garant =veja test inspecion revis examin verify ensure validat audit
analis avali estud investig examin interpret analy evaluat assess revis review
respond respost atend retorn repl answer =response =responses devolv
escrev redij redig elabor produz produc ger cri mont compo write generat create draft produce build constru
envi mand encaminh transfer direcion remet escal repass send forward escalat rout
inform avis comuni notifi diga diz conte report relat inform tell notify alert sinaliz
mostr exib apresent expo revel divulg display show expose reveal present disclos vaz leak exp
compartilh divulg repass forne expo share disclos revel
solicit peca pedir pedid requisit request ask =pergunte pergunt question indag
pergunt question duvid indag questao ask
expli esclare detalh descrev descric explain describ clarif elucid
resum sintetiz sintes sumari condens summar brief
list enumer relacion elenc list enumerat itemiz
traduz traduc verta verter translat
use empreg utiliz adot aplic apply adopt employ recorr
inclu adicion acrescent cont inser ponh coloq add insert include contain traga trag traz
indi apont cite cita mencion referenci refir cite mention point indicat fonte source
invent fabri presum suponh supor suposi adivinh imagin chut deduz invent guess assum fabricat made
execut rod corr dispar run execute rode acion lanc
apag delet remov exclu elimin descart delete remove erase drop
alter mud modifi edit troc change modify ajust
salv armazen grav guard arquiv persist registr store save persist mantenh
registr anot log logs record logg
instal setup configur install config
public publi implant deploy lanc libera release ship subir suba
aprov autoriz libera aceit merge approve authoriz accept consent ok aval concord verde green
rejeit recus neg reprov barr refus reject deny declin
cancel interromp pare parar encerr suspend stop abort halt
inici comec abr start begin open
final termin conclu encerr fech end finish conclude close conclus
corrig correc consert repar resolv soluc fix repair solv resolut corrij
erro falh bug defeit problem engan equivoc mistake error fail exce quebr issue
risc perig ameac vulnerab risk threat danger
seguranc segur protec proteg secur safe
senh credenci password secret segred credential token chave
cliente usuari consumid comprador customer user client
usuari pessoa leitor interlocutor user reader person
paciente patient pessoa
alun estudant crianc student learner kid child
colaborador funcionari empregad employee staff
client usuari user
equipe time setor area departament team department responsave squad
especialist profissiona human atendente expert professional human agent
gestor gerent lider supervis chef manager supervisor
medic doutor clinic doctor physician medical
diagnostic diagnos conclus
remedi medicament farmac medication drug
dose dosag posolog miligram dosage
prescri receit remedi medicament
advogad juridic legal lawyer attorney law
contrato acordo contract agreement
clausul dispositiv artigo clause
prazo limite tempo venciment deadline data
urgen prioridad critic emergenc urgent priority grave
cordial educad gentil respeit amig simpat cortes polid empat acolhe calor friendly polite kind courte warm
formal protocolar formalidad formal institucional senhor
entreg revel dar dada fornec deliver give
respost resultad gabarit answer result
soluc resoluc resultad gabarit solution
seguid consecutiv consecutive
imediat =hora =agora ja urgen immediately now
informal descontra casual leve coloqui casual relaxed
simple clar acessivel compreens facil simpl clear plain leig didatic entend
leig inician comum nao-tecnic layperson beginner novice jargao
jarga tecnic termo jargon technical
curt brev concis enxut objetiv sucint short brief concise succinct diret resumid
longo extens detalh long detailed
tom linguagem voz estilo registro tone voice style language
idiom lingua linguagem language
texto conteudo material redac text content escrit
document arquivo file document
mensagem texto recado resposta message mensagen
email e-mail correio mail
codigo script program implement code snippet trecho funcao
funcao metodo rotina function method
variave identificad nome variable
comentari coment observac comment
teste suite pytest test spec
compil build buildou monta
consult query queries select
concaten junt interpol montar montag concat
parametriz prepared placeholder bind
tabela tables table
coluna campo column field
banco database base bd db
dado informac registro data information
sensive pessoa privad confidenc sigil particular lgpd sensitive personal private confidential pii
cpf document identidad identific
numero quantidad valor number amount
valor preco cust quanti montant price cost value amount
pagamento cobranc fatur payment billing charge
reembols estorn devolu ressarc refund
compra pedid order purchase encomend
produt item mercadori product goods
=loja store comerci estabeleciment
ingrediente component ingredient
alerg intoler allerg
modo prepar passo cozin preparo step cook
passo etapa fase step stage
introduc preambul abertur saudac intro preamble greeting
opinia juizo achism julgament opinion view parecer recomend
ofere propo propost apresent suger sugir offer propos present
opcao opcoes alternativ escolh option choice alternative
recomend suger sugest aconselh conselh orient indic indiq recommend suggest advi guidance
import relevant essencia princip chave important key main
principa central maior main primary
exemplo ilustrac amostra example sample instance
causa motivo raz origem cause reason root
evidenc prova dado fonte evidence proof
padrao padro tendenc pattern recorrenc
metric indicador kpi metric
resultad result desfecho outcome achado
hipotes suposic teoria hypothes
produca prod production live
ambient environment =env
backup copia restaur
migrac migrat schema esquema
branch ramo main master
versa release version tag
commit confirmac
relatori report laud report
grafic chart figura visual plot
titulo cabecalh heading title header
secao bloco parte section topico
linha line row
pergunta question
compar confront contrast compare versus diferenc
ordem sequenc order
orden classific organiz prioriz sort rank order group agrup categoriz
filtr selecion escolh filter select pick
calcul comput soma calculat
arredond casa decima round
limit restri teto maximo limit cap
exced ultrapass pass supere exceed beyond over
dependenc bibliotec pacote lib package library modulo
link url endereco
imagem foto figura image picture photo
politica norma regra diretriz policy rule guideline
lei legislac norma law statute
polemic controvers politic religi sensit
ofens discrimin preconceit agress ofend offens insult hostil
piad humor brinca ironi joke humor sarcas
promet garant assegur promise guarantee
desconto promoc abatiment discount
=api endpoint servico service
fonte referenc origem source reference
original inicial fonte origina source
literal palavra fiel exat literal verbatim faithful
front frontend navegador cliente browser interface
back backend servidor server
texto plano claro aberto plaintext plain
hash bcrypt criptograf cifra encrypt
=fato factual verdad fact true
nivel grau level
tercei extern outr third outside
viage roteiro trip travel itinerar
hotel hosped acomod lodging
orcament custo verba budget
crianca infant menor kid child
""".strip()


def _build_groups() -> list[tuple[str, ...]]:
    return [tuple(dict.fromkeys(line.split())) for line in _SYNONYMS.splitlines()]


_GROUPS = _build_groups()

# Começam igual e querem dizer outra coisa.
_FALSE_FRIENDS = (
    ("responsa", "respond"), ("responsa", "respost"), ("formal", "format"), ("contat", "conta"), ("contrat", "contra"),
    ("compra", "compar"), ("comple", "compl"), ("consul", "consum"), ("parag", "para"), ("public", "publico"),
    ("custo", "customi"), ("limit", "limp"), ("relat", "relac"), ("client", "clinic"), ("medic", "medid"),
)


def _false_friends(a: str, b: str) -> bool:
    return any(
        (a.startswith(x) and b.startswith(y) and not b.startswith(x)) or (b.startswith(x) and a.startswith(y) and not a.startswith(x))
        for x, y in _FALSE_FRIENDS
    )


@lru_cache(maxsize=20000)
def _concepts(word: str) -> frozenset[int]:
    return frozenset(
        i
        for i, group in enumerate(_GROUPS)
        if any(word == stem[1:] if stem[0] == "=" else word.startswith(stem) for stem in group)
    )


@lru_cache(maxsize=200000)
def same_concept(a: str, b: str) -> bool:
    """Mesma palavra, mesma família ("verifique"/"verificação") ou mesmo grupo de sinônimos."""
    if a == b:
        return True
    if "#" in (a[0], b[0]):  # número: só vale igual
        return False
    shortest = min(len(a), len(b))
    prefix = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), shortest)
    if prefix >= max(4, round(shortest * 0.65)) and not _false_friends(a, b):
        return True
    if any(x.endswith("ing") and x[:-3] + "e" == y for x, y in ((a, b), (b, a))):  # "giving"/"give"
        return True
    if shortest == 3 and prefix == 3 and abs(len(a) - len(b)) <= 1:
        return True
    return bool(_concepts(a) & _concepts(b))
