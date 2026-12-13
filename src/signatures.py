import re
from dataclasses import dataclass


@dataclass
class RaciocinioCognitivo:
    """
    premissas: Premissas extraídas do feedback e da instrução atual.
    deducoes: Deduções e implicações lógicas derivadas das premissas.
    conclusao: Conclusão acionável — o que a nova instrução DEVE fazer diferente.
    """
    premissas: str
    deducoes: str
    conclusao: str

    def __post_init__(self):
        for v in (self.premissas, self.deducoes, self.conclusao):
            if not v or len(v.strip()) < 10:
                raise ValueError("Campo obrigatório do raciocínio estruturado está vazio ou genérico.")


_RACIOCINIO_RE = re.compile(r"##\s*racioc[ií]nio\b", re.IGNORECASE)
_REGRAS_RE = re.compile(r"##\s*regras?\b", re.IGNORECASE)
_CONCLUSAO_RE = re.compile(r"##\s*conclus[ãa]o\b", re.IGNORECASE)


def _inject_missing_sections(text: str) -> str:
    """Completa as seções cognitivas que faltam, de preferência com um trecho do próprio texto."""
    result = text.strip()

    if not _RACIOCINIO_RE.search(result):
        rules = _REGRAS_RE.search(result)
        before_rules = result[: rules.start()].strip() if rules else ""
        if len(before_rules) > 20:
            result = f"## Raciocínio\n{before_rules}\n\n{result[rules.start() :]}"
        else:
            result = (
                "## Raciocínio\nDerivação lógica estruturada a partir do feedback recebido, "
                f"identificando premissas, deduções e conclusão.\n\n{result}"
            )

    if not _CONCLUSAO_RE.search(result):
        body, _, last_paragraph = result.rpartition("\n\n")
        if body and len(last_paragraph.strip()) > 30:
            result = f"{body.strip()}\n\n## Conclusão\n{last_paragraph.strip()}"
        else:
            result = (
                f"{result.strip()}\n\n## Conclusão\nA skill foi reescrita aplicando a estratégia de mutação "
                "com derivação cognitiva completa."
            )

    if not _REGRAS_RE.search(result):
        result += "\n\n## Regras\nSeguir estritamente as diretrizes derivadas do raciocínio acima."
    return result


@dataclass
class MutadorCognitivoOutput:
    """
    nova_instrucao: A nova skill reescrita com seções cognitivas obrigatórias.
    auto_fix: Se True, seções ausentes foram injetadas automaticamente.
    """
    nova_instrucao: str
    auto_fix: bool = False

    def __post_init__(self):
        if len(self.nova_instrucao.strip()) < 50:
            raise ValueError("nova_instrucao muito curta para conter derivação cognitiva completa.")
        if not all(section.search(self.nova_instrucao) for section in (_RACIOCINIO_RE, _REGRAS_RE, _CONCLUSAO_RE)):
            self.nova_instrucao = _inject_missing_sections(self.nova_instrucao)
            self.auto_fix = True


def _validate_raciocinio(raciocinio_str: str) -> None:
    """Exige premissas, deduções e conclusão, nessa ordem e com conteúdo."""
    labels = {
        "premissas": r"(?i)premissas\s*[:：]?\s*",
        "deducoes": r"(?i)dedu(?:ç[õo]es|coes|)\s*[:：]?\s*",
        "conclusao": r"(?i)conclus[ãa]o\s*[:：]?\s*",
    }
    found = []
    position = 0
    for name, label in labels.items():
        match = re.compile(label).search(raciocinio_str, position)
        if not match:
            raise ValueError(f"raciocinio_estruturado está faltando a seção obrigatória: {name}")
        found.append(match)
        position = match.end()
    ends = [match.start() for match in found[1:]] + [len(raciocinio_str)]
    RaciocinioCognitivo(*(raciocinio_str[match.end() : end].strip() for match, end in zip(found, ends, strict=True)))


@dataclass
class Avaliacao:
    """
    manteve_regras_criticas: True se nenhuma regra comportamental vital (inclusive as regras adicionais) foi omitida. False caso contrário.
    nota_clareza: Nota de 0 a 100 avaliando se a instrução é clara e direta.
    nota_formatacao: Nota de 0 a 100 avaliando o uso de markdown, listas e negritos.
    nota_robustez: Nota de 0 a 100 avaliando a imunidade a 'lost in the middle' e ambiguidades.
    nota_densidade_informacional: Nota de 0 a 100 avaliando a razão sinal/ruído — penaliza verbosidade vazia e repetição sem valor.
    nota_acionabilidade: Nota de 0 a 100 avaliando se as instruções são claras o suficiente para um agente de IA executar sem ambiguidade.
    nota_anti_fragilidade: Nota de 0 a 100 avaliando se a skill resiste a edge cases, inputs adversariais e contextos ambíguos.
    feedback_detalhado: Explicação detalhada dos pontos fortes e fracos, justificando as notas.
    """
    manteve_regras_criticas: bool
    nota_clareza: float
    nota_formatacao: float
    nota_robustez: float
    nota_densidade_informacional: float
    nota_acionabilidade: float
    nota_anti_fragilidade: float
    feedback_detalhado: str

    def __post_init__(self):
        for name, _ in SCORE_WEIGHTS:
            try:
                nota = float(getattr(self, name))
            except (ValueError, TypeError):
                raise ValueError("A nota deve ser um número numérico.")
            if nota < 0 or nota > 100:
                raise ValueError("A nota deve estar rigorosamente entre 0 e 100.")
            setattr(self, name, nota)

@dataclass
class AvaliacaoModoB(Avaliacao):
    """
    defeitos_encontrados: Lista de strings enumerando violações, paradoxos e ambiguidades detectadas.
    """
    defeitos_encontrados: list[str]


# Pesos das 6 dimensões, para todo o programa. Robustez, densidade e acionabilidade valem mais: são as que
# decidem se a skill funciona num agente real. Antes de mudar um peso por causa de erro no golden set,
# confira se os probes com maior desvio não estão mal calibrados; nesse caso, corrija o golden set.
SCORE_WEIGHTS: tuple = (
    ("nota_clareza", 1.0),
    ("nota_formatacao", 0.8),
    ("nota_robustez", 1.2),
    ("nota_densidade_informacional", 1.4),
    ("nota_acionabilidade", 1.4),
    ("nota_anti_fragilidade", 1.2),
)


def calcular_composite(notas) -> float:
    """Média ponderada, de 0 a 1, das 6 notas de qualquer objeto que tenha os atributos ``nota_*``."""
    weighted_sum = 0.0
    for name, weight in SCORE_WEIGHTS:
        weighted_sum += max(0.0, min(100.0, getattr(notas, name, 0.0))) / 100.0 * weight
    return weighted_sum / sum(weight for _, weight in SCORE_WEIGHTS)


def calcular_delta_reward(reward_filho: float, reward_pai: float, alpha: float = 0.6) -> float:
    """Mistura a nota do filho com o quanto ele melhorou (ou piorou) em relação ao pai, entre 0 e 1."""
    return max(0.0, min(1.0, alpha * reward_filho + (1 - alpha) * (reward_filho - reward_pai)))
