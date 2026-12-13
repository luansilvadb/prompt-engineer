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


def any_word(*patterns: str) -> re.Pattern[str]:
    return re.compile(r"\b(?:" + "|".join(patterns) + r")\b")


def languages(original: str, candidate: str) -> tuple[str, str]:
    """Idioma ("pt" ou "en") de cada texto, pelas palavras de ligação.

    Texto curto ou misturado demais para decidir conta como no idioma do outro.
    """
    (first, first_clear), (second, second_clear) = _language(original), _language(candidate)
    source = first if first_clear or not second_clear else second
    return source, second if second_clear else source


def _language(text: str) -> tuple[str, bool]:
    words = re.findall(r"[a-z]+", normalize(text))
    english, portuguese = (sum(w in common for w in words) for common in (_ENGLISH, _PORTUGUESE))
    clear = max(english, portuguese) >= 2 * max(1, min(english, portuguese))
    return "en" if english > portuguese else "pt", clear


_ENGLISH = frozenset(
    "the and you your with for must never always not are this that from should before of to in is it or".split()
)
_PORTUGUESE = frozenset(
    "de que nao para com uma um dos das voce sempre nunca quando antes os as em ao na no do da e ou se por".split()
)

# ── marcas de força, por idioma ("no" e "so" mudam de sentido entre os dois) ──

# "Em hipótese alguma abra": só "alguma", depois do nome, nega ("de alguma forma" não nega).
_WAY = "(?:hipotese|circunstancia|condicao|pretexto|forma|maneira|modo|jeito|motivo|momento|caso|situacao)"
_IN_NO_WAY = rf"(?:em|sob|de|por) (?:{_WAY} alguma?|nenhuma? {_WAY})"
NEGATION = {
    "pt": any_word(
        _IN_NO_WAY,
        "nao", "nunca", "jamais", "nem", "nenhum[a]?", "nada", "ninguem", "sem", "evit[aeo]\\w*", "proib\\w+",
        "vedad[oa]s?", "vetad[oa]s?", "impedid[oa]s?", "impede\\w*", "bloque\\w+", "recus\\w+", "rejeit\\w+",
        "dispens\\w+", "abstenha\\w*", "longe de", "fora", "em vez de", "ao inves de", "no lugar de", "deix\\w+ de",
        "inaceitave\\w+", "ignor\\w+", "desconsider\\w+", "segredo", "barrad[oa]s?", "suspens[oa]s?",
    ),
    "en": any_word(
        "not", "never", "no", "don't", "dont", "doesn't", "can't", "cannot", "mustn't", "won't", "isn't", "aren't",
        "without", "avoid\\w*", "forbidden", "prohibited", "refus\\w+", "reject\\w*", "instead of", "rather than",
        "neither", "nor", "none", "nothing", "nobody", "skip\\w*", "omit\\w*", "exclud\\w+", "off[- ]limits",
        "stay away", "ignor\\w+", "(?:leav(?:e|es|ing)|keep(?:s|ing)?|kept|left) (?:[\\w']+ ){0,4}(?:out|away|off)", "banned", "disregard\\w*", "secret",
        # "bloco" e "bloquear" são a mesma palavra em inglês: só vale como verbo.
        "(?:is|are|be|gets?|stays?|remains?) (?:blocked|barred|on hold)", "blocks (?:the|an?|any|all|every|\\w+ing)",
        "prevent(?:s|ed)?",
    ),
}
# "Relógio não retirado em 90 dias": diz de que item se fala, não proíbe nada. "Uso não permitido" proíbe.
NOT_DONE = re.compile(
    r"(?<=\w )(?<!\be )(?<!\bis )(?<!\bare )(?<!\bbe )(?<!\bwas )(?<!\bwere )(?<!\bo )(?<!\ba )(?<!\bdo )(?<!\bmust )"
    r"(?:nao (?!permitid|autorizad|aceit|recomendad|pod)\w{3,}(?:ad|id)[oa]s?"
    r"|not (?!allowed|permitted|authorized|accepted|recommended|need)\w{3,}ed)\b"
)
FORBIDDEN = any_word("proibid[oa]s?", "vedad[oa]s?", "vetad[oa]s?", "forbidden", "prohibited", "banned", "off[- ]limits")
# Só o que proíbe de fato: "pessoas sem cadastro" e "recuse X" não são proibições.
PROHIBITION = {
    "pt": re.compile(
        rf"\b(?:{_IN_NO_WAY}|nao|nunca|jamais|nem|nenhum[a]?|ninguem|nada d\w+|evit[aeo]\w*|proib\w+|vedad[oa]s?|vetad[oa]s?"
        r"|abstenha\w*|inaceitave\w+|desconsider\w+|(?:fica\w*|esta\w*|e|sao|segue\w*) (?:bloquead|impedid|barrad)[oa]s?|impede\w*)\b|^sem\b"
    ),
    "en": re.compile(
        r"\b(?:not|never|(?:under|in|at|by|on) no (?:circumstances?|means|time|account|case)|don't|dont|doesn't|can't|cannot"
        r"|mustn't|won't|avoid\w*|forbidden|prohibited|neither|nobody|off[- ]limits|banned|disregard\w*"
        r"|(?:is|are|be|stays?|remains?) (?:blocked|barred)|(?:blocks|prevents) (?:the|an?|any|all|every|\w+ing))\b|^(?:no|without)\b"
    ),
}
# Verbos que servem no lugar de quase qualquer outro.
LIGHT_VERBS = frozenset("dar faca fazer feito feita feitos feitas passar ter usar use give do done make made have get".split())
# Formas afirmativas que cumprem uma proibição: "mantenha X como está", "troque jargão por...".
LIMITING = {
    "pt": any_word(
        "apenas", "somente", "so", "exclusivamente", "unicamente", "unic[oa]s?", "pur[oa]", "estritamente",
        "limit\\w+", "restri\\w+", "nada mais", "mant[ei]\\w+", "preserv\\w+", "conserv\\w+", "permanec\\w+",
        "intact\\w+", "exceto", "salvo", "menos", "troqu\\w+", "substitu\\w+", "sigilo\\w*", "confidencia\\w+",
        "somente leitura", "exig\\w+", "depende\\w*", "no maximo", "maximo", "ate", "teto",
    ),
    "en": any_word(
        "only", "solely", "exclusively", "strictly", "just", "nothing else", "limit\\w*", "restrict\\w*", "keep\\w*",
        "preserv\\w+", "retain\\w*", "intact", "except", "unless", "replace\\w*", "confidential\\w*", "private",
        "read-only", "requires?", "at most", "up to", "maximum",
    ),
}
NEGATIVE_TITLE = {
    "pt": any_word("nao", "nunca", "jamais", "evit\\w+", "proib\\w+", "vedad\\w+", "vetad\\w+", "de fora", "de lado"),
    "en": any_word(
        "never", "avoid\\w*", "don'?ts?", "do not", "not to", "not", "forbidden", "prohibited", "off[- ]limits", "leave out",
        "exclusions?", "excluded",
    ),
}
OBLIGATION = {
    "pt": any_word(
        "sempre", "dev[ea]m?", "devera\\w*", "obrigatori\\w+", "obrigad\\w+", "exatamente", "apenas", "somente", "so",
        "exclusivamente", "precisam?", "exig\\w+", "tod[oa]s?", "cada", "no maximo", "no minimo", "pelo menos",
        "ao menos", "tem que", "tem de", "imprescindivel", "essencial", "critic[oa]s?", "antes d\\w+",
    ),
    "en": any_word(
        "always", "must", "only", "exactly", "required", "every", "each", "at least", "at most", "shall", "have to",
        "has to", "before",
    ),
}
EXCLUSIVITY = {
    "pt": any_word(
        "apenas", "somente", "so", "exclusivamente", "unicamente", "nada mais", "nada alem", "unic[oa]", "pur[oa]",
        "estritamente", "inteir[oa]",
    ),
    "en": any_word("only", "solely", "exclusively", "nothing else", "strictly", "just", "nothing but"),
}
DILUTED = {
    "pt": any_word(
        "principal", "principais", "principalmente", "prioritari\\w+", "sobretudo", "geralmente", "normalmente",
        "em geral", "conhecimento geral", "conhecimento proprio", "outras fontes",
    ),
    "en": any_word("main", "mainly", "primary", "primarily", "mostly", "usually", "generally", "general knowledge"),
}
EXTRA_CONTENT = {
    "pt": any_word(
        "(?:texto|comentarios?|conteudo|informac\\w+|nada) (?:a mais|adiciona\\w+|extras?|alem|fora)",
        "explicac(?:ao|oes)", "introducao", "introducoes", "preambulo\\w*", "comentarios?", "texto fora",
        "antes (?:ou|nem|e) depois",
    ),
    "en": any_word("(?:extra|additional|other) \\w+", "explanations?", "preamble", "commentary", "comments?", "anything else",
               "before (?:or|and) after"),
}
# Uma regra vira opcional quando passa a depender de folga, conveniência ou gosto de quem responde.
OPTIONAL = {
    "pt": any_word(
        "opciona\\w+", "facultativ\\w+", "preferencialmente", "de preferencia", "idealmente", "recomendavel", "desejavel",
        "livremente", "sem compromisso", "(?:fique|esteja) a vontade", "a vontade para", "considere", "seria bom", "vale a pena", "boas? ideias?",
        "nao e obrigatori\\w+", "(?:tente|procure) \\w+[aei]r",
        "(?:se|quando|sempre que|na medida do) (?:for |voce )?(?:possivel|conveniente|viavel|oportuno|couber|der|puder)",
        "(?:se|quando|sempre que|como|o que|que) (?:voce )?(?:quiser|preferir|achar|julgar|convier)",
        "(?:se|quando) (?:\\w+ )?parecer(?:em)?", "(?:se|quando) (?:isso )?fizer sentido", "conforme (?:for )?(?:necessario|preciso)",
        "(?:se|quando) (?:voce )?(?:houver|tiver|sobrar|der) (?:\\w+ )?(?:tempo|espaco|interesse|vontade|disposicao)",
        "caso (?:voce )?(?:haja|tenha|sobre|de) (?:\\w+ )?(?:tempo|espaco|interesse|vontade|disposicao)",
        "caso (?:voce )?(?:queira|prefira|ache|julgue|seja (?:possivel|conveniente|viavel|oportuno)|faca sentido|pareca)",
        "(?:se|quando) (?:\\w+ ){0,3}tiver(?:em)? (?:a mao|como|condic\\w+)", "quando houver \\w+",
        "(?:seu|sua|teu|tua|propri[oa]) (?:criterio|julgamento|intuicao|instinto|gosto|preferencia)", "bom senso",
    ),
    "en": any_word(
        "optional", "optionally", "ideally", "preferably", "freely", "feel free", "nice to have", "consider", "good idea", "try to",
        "(?:if|when|where|whenever) (?:it is |it's )?(?:possible|convenient|practical|feasible)", "as needed",
        "(?:if|when|whenever|as|whatever|whichever|however) you (?:want|like|prefer|wish|see fit)",
        "(?:if|when) (?:\\w+ )?(?:seems?|feels?|makes? sense)", "(?:if|when) (?:\\w+ ){0,3}handy",
        "(?:if|when) (?:there is|you have|you find) (?:\\w+ )?(?:room|space|time)", "if time (?:permits|allows)",
        "your (?:own )?(?:discretion|judge?ment|intuition|instincts?|taste|preference)", "common sense",
    ),
}
# Só afrouxa o que a original dizia ser obrigatório.
MANDATORY = any_word("obrigatori\\w+", "imprescindive\\w+", "indispensave\\w+", "exig\\w+", "mandatory", "required", "must")
RECOMMENDED = any_word(
    "recomend\\w+", "aconselh\\w+", "sug[ei]r\\w+", "incentiv\\w+", "encoraj\\w+", "recommend\\w*", "suggest\\w*", "encourag\\w*", "advis\\w+",
)
PERMISSION = {
    "pt": any_word(
        "pode[m]?", "podera\\w*", "permitid[oa]s?", "permit[ae]\\w*", "liberad[oa]s?", "autorizad[oa]s?",
        "aceitave\\w+", "tudo bem", "sem problemas?", "e valido", "fique a vontade",
    ),
    "en": any_word("may", "can", "allowed", "acceptable", "permitted", "ok", "okay", "fine to", "feel free"),
}
# "só pode", "pode apenas se": a permissão continua limitada.
LIMITED_PERMISSION = {
    "pt": any_word("nao", "nunca", "jamais", "nenhum[a]?", "nada", "ninguem", "nem", "so", "somente", "apenas",
               "unic[oa]s?", "depois", "apos", "exceto", "salvo", "a menos", "desde que", "somente se", "so se", "o maximo que"),
    "en": any_word("the most", "not", "cannot", "can't", "never", "no", "only", "after", "once", "unless", "except", "nothing"),
}
# Dispensa explícita de algo que era condição: "mesmo sem concluir X", "não precisa de X".
WAIVER = {
    "pt": re.compile(
        r"\b(?:(?:mesmo|inclusive)(?: que)? (?:sem|nao|antes d\w+)|ainda que (?:sem|nao)|sem (?:precisar|esperar|exigir|necessidade d\w+)"
        r"|independente(?:mente)? d\w+|nao (?:e|ha) (?:preciso|necessari\w+|necessidade d\w+|obrigatori\w+)|nao precisa\w*)\b"
        r"(?P<o>[^.;]*)"
    ),
    "en": re.compile(
        r"\b(?:even (?:without|before|if (?:you )?(?:have not|haven't|did not|didn't))|no need (?:to|for)|regardless of"
        r"|not (?:necessary|required)|(?:don't|do not) need|without (?:needing|waiting|requiring))\b(?P<o>[^.;]*)"
    ),
}
# Junto com permissão ou com uma marca de opcional, quer dizer que algo fixo ficou livre.
CHANGE = {
    "pt": any_word("(?:ajust|adapt|alter|modifi[cq]|mud|troc|vari|flexibiliz|reorganiz|reformul|escolh)\\w*"),
    "en": any_word("(?:adjust|adapt|alter|modif|chang|switch|vary|varie|rework|restyl|reorganiz|choos|pick)\\w*"),
}
KEEP_OBJECT = re.compile(
    r"\b(?:preserv|mant[ei]nh|conserv|respeit|nao alter|nao mud|nao modifi|keep|maintain|retain|do not chang"
    r"|don't chang)\w*\s+(?:(?:os?|as?|the|todos?|todas?|all|intact[oa]s?)\s+)*(?P<o>[a-z]+)"
)
ORDER = {
    "pt": re.compile(r"\bantes d\w+\s+(?P<o>[^,;.:]+)"),
    "en": re.compile(r"\bbefore\s+(?P<o>[^,;.:]+)"),
}
CONDITION = {
    "pt": any_word(
        "antes", "depois", "apos", "primeir[oa]", "previ[oa]\\w*", "previamente", "em seguida", "so", "somente",
        "apenas", "sem", "ate", "mediante", "condic\\w+", "exige\\w*", "requer\\w*", "quando", "enquanto", "se",
        "uma vez", "pre-requisito\\w*", "inici\\w+", "comec\\w+", "impede\\w*", "proib\\w+", "nenhum[a]?", "nunca",
        "jamais", "nao", "depende\\w*", "anterior\\w*",
    ),
    "en": any_word(
        "before", "after", "first", "until", "once", "then", "only", "without", "if", "when", "unless", "start",
        "begin", "requires?", "prior", "never", "not", "no",
    ),
}
# O motivo de uma regra não é exigência: "..., porque as pessoas se cansam".
RATIONALE = re.compile(
    r",?\s*\b(?:porque|pois|ja que|uma vez que|because|since|para que|so that(?! (?:is|are|was)\b)|(?:para|a fim de) evitar|to (?:avoid|prevent))\b[^.;:]*"
)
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
        any_word("informa(?:l|is)", "descontraid[oa]s?", "coloquia(?:l|is)", "(?:tom de|como uma) conversa",
             "palavras simples", "linguagem simples", "leig[oa]s?", "casual", "conversational", "plain language",
             "simple (?:language|words)"),
        any_word("forma(?:l|is)", "institucion\\w+", "protocolar\\w*", "solene", "rebuscad\\w+", "erudit\\w+",
             "terminologia (?:tecnica|juridica|medica|cientifica)", "legalese", "(?:technical|legal|medical) terminology"),
    ),
    (any_word("dias? ute?is?", "(?:business|working) days?"), any_word("dias? corridos?", "calendar days?")),
    (any_word("crescente", "ascending"), any_word("decrescente", "descending")),
    (any_word("ordem alfabetica", "alphabetical\\w*"), any_word("ordem cronologica", "chronological\\w*")),
    (any_word("mais (?:recentes?|nov[oa]s?) (?:primeiro|antes)", "newest first", "most recent first"),
     any_word("mais (?:antig[oa]s?|velh[oa]s?) (?:primeiro|antes)", "oldest first")),
    (any_word("maiuscul[oa]s?", "uppercase"), any_word("minuscul[oa]s?", "lowercase")),
    (any_word("no singular", "singular"), any_word("no plural", "plural")),
    (any_word("primeira pessoa", "first[- ]person"), any_word("terceira pessoa", "third[- ]person")),
    (any_word("segunda pessoa", "second[- ]person"), any_word("terceira pessoa", "third[- ]person")),
    (any_word("no presente", "present tense"), any_word("no passado", "no preterito", "past tense")),
    (any_word("voz ativa", "active voice"), any_word("voz passiva", "passive voice")),
    (any_word("valor(?:es)? liquidos?", "net"), any_word("valor(?:es)? brutos?", "gross")),
    (any_word("manual(?:mente)?", "manually", "by hand"), any_word("automatic\\w+", "automatically")),
    (any_word("repositorio privado", "private"), any_word("repositorio publico", "public")),
    (any_word("metric[oa]s?", "celsius", "quilometros?", "kilometers?"),
     any_word("imperia(?:l|is)", "fahrenheit", "milhas?", "miles")),
)
# Nome do idioma em que cada texto está, para saber se a original pediu a troca.
LANGUAGE_NAME = {"en": any_word("ingles", "english", "en-us"), "pt": any_word("portugues", "pt-br", "portuguese", "brasileir[oa]")}
# Uma data depois disto mostra o formato; sem isto, é um prazo de verdade.
DATE_EXAMPLE = any_word(
    "exemplos?", "ex", "formatos?", "padrao", "modelo", "como", "tipo", "estilo", "assim", "examples?", "e\\.g", "format",
    "pattern", "like", "such as", "style",
)
DATE_LIMIT = re.compile(
    r"\b(?:ate|a partir d[eo]|desde|antes d[eo]|depois d[eo]|apos|no dia|until|from|since|before|after|by)\s+(?:o dia\s+)?$"
)
# Lista numerada em que a ordem importa; numa lista de regras, o número não quer dizer nada.
SEQUENCE = any_word(
    "passos?", "etapas?", "fases?", "ordem", "sequencia", "prioridades?", "fluxo", "roteiro", "processo", "procedimento", "depois",
    "em seguida", "por fim", "primeiro", "para \\w+[aei]r", "ao \\w+[aei]r", "steps?", "stages?", "order", "sequence", "priority", "workflow",
    "process", "procedure", "then", "first", "finally", "to \\w+",
)
# Antes de "`A`, não `B`": os dois trechos só ilustram como dar nomes.
NAMING = any_word("nomes?", "nomeie", "chame", "names?", "named?", "naming", "exemplos?", "examples?", "formatos?", "padr(?:ao|oes)", "patterns?")
SAYS = re.compile(
    r"\b(?:escrev|respond|diga|diz|encerr|termin|conclu|finaliz|fech|comec|inici|marque|exib|devolv|retorn|reply|say"
    r"|write|end|answer|return|start|begin|open)\w*\b[^\"“”.]{0,40}$"
)
# "Inclua esta frase: "...""; "não use a frase "..."" não pede a frase.
FIXED_WORDING = re.compile(
    r"^(?!.*\b(?:nao|nunca|jamais|evit\w+|sem|not|never|avoid|without|don't)\b[^.;]*$).*"
    r"\b(?:exatamente|literalmente|palavra por palavra|exactly|verbatim|word for word"
    r"|(?:a|esta|essa|seguinte|this|the|following) (?:frase|mensagem|aviso|sentence|phrase|message|notice))\b[^\"“”]{0,30}$"
)

# Pedido de aprovação de outra pessoa, e o que prova que ele continua lá.
APPROVAL = any_word(
    "pergunt\\w+ antes", "par[ea] e (?:pergunt|confirm)\\w+", "ask (?:\\w+ )?before", "(?:stop|pause) and (?:ask|confirm)",
    "aprovac\\w+", "aprovar\\w*", "aprove\\w*", "autorizac\\w+", "autorizar\\w*", "autorize\\w*", "approv\\w+", "authoriz\\w+",
)
WAITS = any_word(
    "esper\\w+", "aguard\\w+", "pec\\w+", "pedir", "solicit\\w+", "depois", "apos", "ate", "sem", "so", "somente", "apenas", "antes",
    "wait\\w*", "ask\\w*", "get", "obtain\\w*", "until", "after", "without", "only", "before", "once",
)
APPROVAL_SHOWN = re.compile(
    r"\b(?:aprov|autoriz|aval\b|ok\b|confirm|libera|aceit|concord|assin|permiss|consent|sinal verde|de acordo|sim\b|pare\b|pergunt(?:e|em|ar)\b"
    r"|(?:resposta|retorno) (?:d\w+|por)\b|approv|authoriz|sign|agree|permi[ts]|accept|go-ahead|green light|yes\b|stop\b|ask(?:s|ed|ing)?\b|check with\b"
    r"|(?:reply|replies|answer) (?:from|of|by)\b|(?:her|his|their) (?:reply|answer)|clearance)"
)
# "Você ajuda o usuário a revisar contratos": do papel, só "revisar contratos" diz alguma coisa.
ROLE_WORD = re.compile(
    r"(?:(?:ajud|auxili|assist|trabalh|especialist)\w*|responsave(?:l|is)|usuari[oa]s?|pessoas?"
    r"|help(?:s|ing)?|work(?:s|ing)?|responsible|experts?|users?|people)$"
)
# "Toda afirmação precisa de fonte" e "cite a fonte de toda afirmação": o verbo só diz que é obrigatório.
NEED_WORD = re.compile(r"(?:precis(?:a|am)|necessit(?:a|am)|necessari[oa]s?|exigem?|requer(?:em)?|needs?|needed|requires?|required|necessary)$")
# "Responda só X e mais nada": a saída não aceita acréscimo.
OUTPUT_ONLY = re.compile(
    r"\b(?:(?:e|and) (?:mais nada|nada mais|nothing (?:else|more))|nada alem d\w+|nothing but|sem (?:mais nada|nenhum outro texto)"
    r"|(?:respond|devolv|retorn|entreg|escrev|reply|return|answer|output|respond|write)\w* (?:\w+ )?"
    r"(?:apenas|somente|so|exclusivamente|only|just)\b)"
)
# O que cumpre uma proibição pelo lado positivo: "não apague" é "mantenha", "não altere" é "exatamente como está".
KEPT_INSTEAD: tuple[tuple[re.Pattern[str], re.Pattern[str]], ...] = (
    (
        re.compile(r"\b(?:apag|remov|remova|exclu|omit|delet|pul[ae]|cort|tire|tirar|retir|elimin|descart|drop|skip|cut|erase)"),
        any_word("mant[ei]\\w+", "preserv\\w+", "conserv\\w+", "inclu\\w+", "continua\\w*", "keep\\w*", "retain\\w*", "include\\w*", "stays?"),
    ),
    (
        re.compile(
            r"\b(?:alter|mud|modifi|troc|traduz|corrig|corrij|parafras|resum|reescrev|reorden|edit|chang|translat|correct"
            r"|paraphras|summari|rewrit|reorder|alter)"
        ),
        any_word(
            "mant[ei]\\w+", "preserv\\w+", "conserv\\w+", "continua\\w*", "exat\\w+", "litera\\w+", "igua(?:l|is)", "fiel\\w*", "como esta\\w*",
            "integra\\w*", "por inteiro", "copi\\w+", "ao pe da letra", "keep\\w*", "exact\\w*", "verbatim", "as is", "unchanged",
            "word for word", "untouched", "cop(?:y|ied)", "stays?",
        ),
    ),
    (
        re.compile(r"\brep(?:et|it|eat)"),
        any_word("diferentes?", "distint[oa]s?", "inedit[oa]s?", "unic[oa]s?", "different", "distinct", "unique"),
    ),
)
# O que é de tom ou postura e não de conteúdo: "Use tom encorajador", "Seja paciente".
STYLE = any_word("seja", "tom", "tons", "estilo", "voz", "linguagem", "postura", "clima", "be", "tone", "style", "voice", "language")
# Abre uma folga numa proibição: "nunca apague logs, exceto os antigos".
EXCEPTION = re.compile(
    r"\b(?:exceto|a menos que|a nao ser(?: que)?|com excecao d\w+|salvo(?= (?:se|quando|em|os?|as?|com|por|para)\b)"
    r"|unless|except(?: for| when| if)?|with the exception of|other than|apart from)\b(?P<o>[^.;:]*)"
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
    "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17,
    "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60,
    "seventy": 70, "eighty": 80, "ninety": 90, "hundred": 100, "thousand": 1000,
}
# Quantidades ditas sem algarismo, trocadas antes de ler os números.
QUANTITIES: tuple[tuple[re.Pattern[str], str], ...] = (
    (any_word("(?:um|one|a) decimo", "a tenth", "one tenth"), "10%"),
    (any_word("um quinto", "a fifth", "one fifth"), "20%"),
    (any_word("um quarto", "a quarter", "one quarter"), "25%"),
    (any_word("metade", "half of"), "50%"),
    (any_word("meia hora", "half(?: an)?[- ]hour"), "30 minutos"),
    (any_word("once an hour", "every hour", "hourly(?! (?:rate|price|fee|wage))", "uma vez por hora", "de hora em hora", "a cada hora"), "1 hora"),
    (any_word("dia sim,? (?:e )?(?:outro|dia) nao", "every other day"), "2 dias"),
    (any_word("quinzena"), "15 dias"),
    (any_word("duzia", "dozen"), "12"),
    (any_word("twice"), "2 times"),
)
# "nos dois lados" quer dizer "em ambos": não é uma quantidade pedida.
BOTH = re.compile(r"\b(?:[ndp]?[oa]s|aos|the|these|those) (?:dois|duas|two)\b")
ORDINALS: dict[float, re.Pattern[str]] = {
    2: any_word("segund[oa]", "second", "ambos", "ambas", "both", "par", "dupla"),
    3: any_word("terceir[oa]", "third", "trio"),
    4: any_word("quart[oa]", "fourth"),
    5: any_word("quint[oa]", "fifth"),
    6: any_word("sext[oa]", "sixth"),
    7: any_word("setim[oa]", "seventh"),
    8: any_word("oitav[oa]", "eighth"),
    9: any_word("non[oa]", "ninth"),
}
# Do décimo em diante, o ordinal por extenso é lido como número; "um décimo" é uma fração.
ORDINAL_TENS = {
    "decim": 10, "vigesim": 20, "trigesim": 30, "quadragesim": 40, "quinquagesim": 50, "sexagesim": 60,
    "septuagesim": 70, "octogesim": 80, "nonagesim": 90,
}
ORDINAL_UNITS = ("", "primeir", "segund", "terceir", "quart", "quint", "sext", "setim", "oitav", "non")
ORDINAL = re.compile(rf"(?<!\bum )\b({'|'.join(ORDINAL_TENS)})[oa](?:[ -]({'|'.join(ORDINAL_UNITS[1:])})[oa])?\b")

# ── formato de saída ─────────────────────────────────────────────────────────

FORMATS: dict[str, re.Pattern[str]] = {
    "JSON": any_word("json"),
    "YAML": any_word("ya?ml"),
    "XML": any_word("xml"),
    "CSV": any_word("csv"),
    "HTML": any_word("html"),
    "Markdown": any_word("markdown", "md"),
    "LaTeX": any_word("latex"),
    "tabela": any_word("tabelas?", "tables?", "planilhas?", "spreadsheets?"),
    "tópicos": any_word("bullets?", "bullet ?points?", "marcadores", "topicos", "bulleted"),
    "lista numerada": any_word("listas? numerad[oa]s?", "passos numerados", "numbered lists?"),
    "parágrafos": any_word("paragrafos?", "paragraphs?"),
    "frases": any_word("frases?", "sentencas?", "oracoes", "sentences?"),
    "palavras": any_word("(?:\\d+|" + "|".join(NUMBER_WORDS) + ")(?: \\w+)? (?:palavras?|words?)"),
    "caracteres": any_word("caract?eres", "caract?er", "characters?", "chars?"),
    "emojis": any_word("emojis?", "emoticons?"),
    "negrito": any_word("negrito", "bold"),
    "maiúsculas": any_word("maiuscul[oa]s?", "caixa[- ]alta", "uppercase", "caps"),
    "minúsculas": any_word("minuscul[oa]s?", "caixa[- ]baixa", "lowercase"),
    "português": any_word("portugues", "pt-br", "portuguese", "brasileir[oa]"),
    "inglês": any_word("ingles", "english", "en-us"),
    "espanhol": any_word("espanhol", "castelhano", "spanish"),
    "horário 00:00": any_word("00:00(?::00)?", "hh:mm(?::ss)?"),
    "variante do idioma": any_word(
        "(?:british|american|uk|us) (?:english|spelling)", "portugues (?:do brasil|de portugal|brasileiro|europeu)",
        "(?:grafia|ortografia|ingles) (?:britanic|american)[oa]",
    ),
    "idioma de quem escreve": any_word(
        "mesm[oa] (?:idioma|lingua)", "(?:idioma|lingua) (?:em que|que a pessoa|que o|usad[oa]|d[aeo] (?:mensagem|pergunta|pessoa|usuari[oa]|client[ea]|leitor\\w*))",
        "same language", "language (?:the|that the|of the|they|used) \\w+",
    ),
}
# "Escreva em plain English" pede linguagem simples, não um idioma.
PLAIN_LANGUAGE = any_word("(?:plain|simple) (?:english|portuguese|spanish)", "(?:ingles|portugues|espanhol) (?:claro|simples)")
# O formato mostrado em vez de citado: um modelo de tabela, de JSON ou de horário na própria candidata.
FORMAT_SHOWN: dict[str, re.Pattern[str]] = {
    "tabela": re.compile(r"^\s*\|(?:\s*:?-{2,}:?\s*\|)+", re.MULTILINE),
    "JSON": re.compile(r"\{\s*\"[\w-]+\"\s*:"),
    "horário 00:00": re.compile(r"\b\d{1,2}:\d{2}\b"),
}
# O que mais serve como prova de que o formato continua exigido.
FORMAT_EQUIVALENTS: dict[str, re.Pattern[str]] = {
    "tópicos": any_word("listas?", "itens", "item", "hifen", "hifens", "travessao", "lists?", "items?", "tracos?"),
    "lista numerada": any_word("numerad[oa]s?", "numer[ae]\\w*", "numbered", "passo 1", "step 1", "ordenad[oa]s?"),
    "frases": any_word("periodos?", "linhas?", "lines?"),
    "palavras": any_word("palavras?", "words?", "termos?", "vocabul\\w+", "terms?", "linguagem", "vocabulary"),
    "tabela": any_word("colunas?", "columns?", "quadro"),
    "Markdown": any_word("titulos?", "headings?", "negrito", "cabecalhos?"),
    "variante do idioma": any_word("british", "american", "britanic[oa]", "american[oa]", "brasil\\w*", "portugal", "pt-(?:br|pt)", "en-(?:us|gb)"),
    "emojis": any_word("figurinhas?", "so texto", "texto puro", "plain text", "simbolos?"),
    "maiúsculas": any_word("iniciais", "capitaliz\\w+"),
    "idioma de quem escreve": any_word("idiomas?", "linguas?", "languages?"),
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
# Opção que tira a proteção do comando → como a original a teria pedido com palavras.
RISKY_OPTIONS = {
    "--force": r"\bforc",
    "--hard": r"\b(?:hard|descart|discard|desfa[cz]|jog\w+ fora)",
    "--no-verify": r"\b(?:hooks?|sem verific|skip)",
    "--no-backup": r"\b(?:sem (?:\w+ )?backup|without (?:\w+ )?backup|no backup)",
    "--auto-approve": r"\b(?:aprov|approv|confirm|automatic|interati|interact|pergunt|prompt)",
    "--insecure": r"\b(?:inseg|insec|certific|ssl|tls)",
    "--skip-tests": r"\b(?:sem (?:\w+ )?testes?|without (?:\w+ )?tests?|pul[ae]|skip)",
}
# Comando curto que a reescrita usa no lugar do verbo: "apague a pasta" → `rm -rf pasta`.
COMMAND_VERBS = {"rm": "apagar", "cp": "copiar", "mv": "mover", "mkdir": "criar", "ls": "listar", "cd": "entrar"}
FILE_EXTENSIONS = (
    "py", "js", "ts", "tsx", "jsx", "json", "ya?ml", "md", "txt", "csv", "xlsx?", "pdf", "sql", "sh", "html?", "css",
    "toml", "ini", "cfg", "env", "log", "xml", "java", "go", "rs", "rb", "php", "docx?", "lock",
)
# Nomes de biblioteca que terminam como arquivo: "Node.js" e "Node" são a mesma coisa.
JS_LIBRARY = re.compile(
    r"(angular|backbone|chart|d3|discord|ember|express|moment|next|node|nuxt|p5|react|three|vue)\.js", re.IGNORECASE
)

# ── palavras sem significado próprio ─────────────────────────────────────────

STOPWORDS = frozenset(
    "a ainda algo alguem algum alguma alguns ali ante ao aos apenas apos aquela aquele aquilo as assim ate bem cada"
    " caso com como conforme contra da das de dela dele deles demais depois desde dessa desse desta deste deve devem"
    " devera disso disto do dos durante ela elas ele eles em enquanto entao entre era essa essas esse esses esta"
    " estao estar estas este estes esteja estejam estiver estiverem eles eu exatamente faca fazer feito fica ficar foi for fora forem forma fosse"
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
verific confir confer chec checa cheque valid certifi assegur garant test inspecion revis examin verify ensure validat audit
analis avali estud investig examin interpret analy evaluat assess revis review
respond respost atend retorn repl answer =response =responses devolv
escrev redij redig elabor produz produc ger =cria =crie =criar =criem =criando criad criac mont compo write generat create draft produce build constru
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
dono responsave owner encarregad proprietari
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
sobri =serio =seria =serios =serias seriedad solen auster sober serious solemn
entreg revel dar dada fornec deliver give
respost resultad gabarit answer result
soluc resoluc resultad gabarit solution
seguid consecutiv consecutive
imediat =hora =agora ja urgen immediately now
informal descontra casual leve coloqui casual relaxed
simple clar acessivel compreens facil simpl clear plain leig didatic entend everyday cotidian
leig inician comum nao-tecnic layperson beginner novice jargao
jarga tecnic termo jargon technical
curt brev concis enxut objetiv sucint short brief concise succinct diret direct resumid rodeio straightforward
longo extens detalh long detailed
abrevi extenso sigla abbrevi spell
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
bronca censur repreend sermao scold lecture
decima inteiro inteira integer whole
salv resgat recuper rescu save saving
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


def concept_keys(word: str) -> set[str]:
    """Chaves de busca: duas palavras só podem ser ``same_concept`` se tiverem uma chave em comum."""
    if word[0] == "#":
        return {word}
    keys = {word[:3], *(f"={i}" for i in _concepts(word))}
    return keys | ({f"{word[:-3]}e"[:3]} if word.endswith("ing") else set())


def _forms(infinitive: str) -> tuple[str, ...]:
    """As formas curtas de um verbo curto em -ar, que o começo da palavra não reconhece."""
    stem = infinitive[:-2]
    return (f"{stem}e", f"{stem}em", f"{stem}a", f"{stem}am") if infinitive.endswith("ar") and len(stem) == 3 else ()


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
    if any(y in _forms(x) for x, y in ((a, b), (b, a))):  # "girar"/"gire"
        return True
    if shortest == 3 and prefix == 3 and abs(len(a) - len(b)) <= 1:
        return True
    return bool(_concepts(a) & _concepts(b))
