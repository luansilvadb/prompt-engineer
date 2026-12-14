"""Clichês de texto de IA, usados na auditoria de contexto e na medição de drift."""

import re

VAGUE_BUZZWORD_RE = re.compile(
    r"\b(?:delve|testament|in conclusion|moreover|furthermore|nevertheless|it(?:'s| is) worth noting"
    r"|it(?:'s| is) important to note|in summary|in essence|to summarize|pivotal|landscape|paradigm|seamless(?:ly)?"
    r"|robust|leverage|synergy|groundbreaking|state-of-the-art|cutting-edge"
    r"|em suma|em conclusão|cabe ressaltar|é importante destacar|é fundamental ressaltar|no contexto atual"
    r"|no cenário atual|de extrema importância|valioso)\b",
    re.IGNORECASE,
)

# Palavras pomposas, em minúsculas. A medição de drift procura cada uma como trecho do texto.
STYLE_BUZZWORDS = (
    "axioma", "ontológico", "ontologica", "espectral", "oráculo", "oraculo", "decomposição", "decomposicao",
    "transmutação", "transmutacao", "exegese", "catarse", "gênese", "genese", "primária", "primaria",
    "epistemológica", "epistemologica", "existencial", "entropia", "cognitiva", "cognitivo",
    "arquitetura ontológica", "arquitetura ontologica", "dogma", "falácia", "falacia", "capitulação",
    "capitulacao", "paradigma", "transcendência", "transcendencia",
)
