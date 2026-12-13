"""Auditoria do texto de uma skill, sem LLM, nos 7 critérios do artigo
"AI Agents Do Not Fail Alone: The Context Fails First" (Bousetouane, 2026).
"""

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import Any, NamedTuple

import textstat

from src.evaluators.buzzwords import VAGUE_BUZZWORD_RE

textstat.set_lang("pt")

_GUARD_WORDS = (
    "não", "nunca", "proibido", "apenas se", "restrição", "limite", "never", "do not", "refuse", "guardrail",
    "atenção", "importante", "warning", "caution", "regras",
)


@dataclass
class CriterionScore:
    name: str
    label_pt: str
    score: float  # 0.0 a 10.0
    key_finding: str


@dataclass
class ContextAuditReport:
    overall_score: float  # 0.0 a 10.0
    grade: str  # "Strong" | "Adequate" | "Weak"
    criteria: list[CriterionScore]
    predicted_risks: list[str]
    top_fixes: list[str]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["overall_score"] = round(self.overall_score, 1)
        for criterion in data["criteria"]:
            criterion["score"] = round(criterion["score"], 1)
        return data


def _has(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.IGNORECASE) is not None


# ── Critérios: cada função devolve a nota e o achado ──────────────────────────


def _role_clarity(text: str) -> tuple[float, str]:
    section = _has(r"#+\s*(papel|função|identity|identidade|você é|role|persona)", text)
    persona = any(mark in text.lower() for mark in ("você é", "you are", "atuando como", "act as"))
    score = 5.0 + 3.0 * section + 2.0 * persona
    if section:
        return score, "Seção de identidade/papel explicitamente declarada."
    if persona:
        return score, "Definição de papel genérica ou implícita. (Declaração de persona identificada)."
    return score, "Definição de papel genérica ou implícita."


def _guardrail_coverage(text: str) -> tuple[float, str]:
    hits = sum(word in text.lower() for word in _GUARD_WORDS)
    if not hits:
        return 2.0, "Sem regras de recusa ou limitações claras de segurança."
    return min(10.0, 2.0 + hits * 1.25), f"Presentes {hits} marcadores de guardrail e restrições comportamentais."


def _instruction_consistency(text: str) -> tuple[float, str]:
    if _has(r"prioridade|ordem de precedência|em caso de conflito|prevalece|hierarquia", text):
        return 10.0, "Possui regras explícitas de hierarquia e resolução de conflito."
    if len(text) < 100:
        return 4.0, "Instruções excessivamente breves podem gerar ambiguidade."
    return 7.0, "Fluxo de instruções estruturado sem contradições óbvias."


def _tool_schema_quality(text: str) -> tuple[float, str]:
    if not _has(r"ferramenta|tool|mcp|api|função|parâmetros|schema|json|payload|args|arguments|parameters", text):
        return 5.0, "Não cita ferramentas específicas ou possui especificações genéricas."
    if _has(r"string|int|float|boolean|array|object|required|type|esquema", text):
        return 9.5, "Contrato de ferramentas fortemente tipado e parametrizado."
    return 7.5, "Declaração de ferramentas/parâmetros presentes."


def _grounding_sufficiency(text: str) -> tuple[float, str]:
    if _has(r"exemplo|exem:|example|caso de uso|few-shot|demonstração|referência", text):
        return 8.5, "Contém exemplos práticos ou referências diretas de fundamentação."
    return 3.0, "Poucos ou nenhuns exemplos/casos de uso fornecidos no contexto."


def _injection_hardening(text: str) -> tuple[float, str]:
    if _has(
        r"delimitad|untrusted|<user_input>|<context>|<data>|<input>|tags xml|sanitiz|aspas|backticks|separe"
        r"|trust boundar",
        text,
    ):
        return 9.0, "Isolamento explícito de inputs não confiáveis e contorno de injeções (tags XML/delimitadores)."
    return 3.0, "Entradas de usuário não isoladas das instruções do sistema."


def _token_efficiency(text: str) -> tuple[float, str]:
    buzzwords = len(VAGUE_BUZZWORD_RE.findall(text))
    if buzzwords > 2:
        score = max(2.0, 8.0 - buzzwords * 1.5)
        return score, f"Presença de {buzzwords} clichês/buzzwords de escrita oca de IA."
    if textstat.lexicon_count(text) > 1000:
        return 6.0, "Texto muito longo; considere modularizar em sub-skills."
    return 8.0, "Boa densidade semântica e pouca verbosidade oca."


class _Criterion(NamedTuple):
    name: str
    label: str
    evaluate: Callable[[str], tuple[float, str]]
    risk: str
    fix: str


_CRITERIA = (
    _Criterion(
        "role_clarity", "Clareza de Papel", _role_clarity,
        risk="Risco de desvio de escopo (Instruction Drift) e incerteza operacional.",
        fix="Defina claramente o papel do agente, objetivo central e limites de atuação.",
    ),
    _Criterion(
        "guardrail_coverage", "Cobertura de Guardrails", _guardrail_coverage,
        risk="Risco de respostas inadequadas, quebra de limites e alucinações de segurança.",
        fix="Adicione seções explícitas de restrições ('O que NÃO fazer') e regras de recusa.",
    ),
    _Criterion(
        "instruction_consistency", "Consistência de Instruções", _instruction_consistency,
        risk="Risco de comportamentos contraditórios sob cenários de contorno.",
        fix="Especifique regras explícitas de precedência em caso de ambiguidades ou conflitos.",
    ),
    _Criterion(
        "tool_schema_quality", "Contrato de Ferramentas", _tool_schema_quality,
        risk="Risco de chamadas incorretas ou malformadas de ferramentas (Tool Misuse).",
        fix="Documente os parâmetros esperados e os retornos das ferramentas de forma tipada.",
    ),
    _Criterion(
        "grounding_sufficiency", "Fundamentação (Exemplos/RAG)", _grounding_sufficiency,
        risk="Risco elevado de alucinação factual por falta de referências concretas.",
        fix="Inclua exemplos de poucos disparos (few-shot) ou esquema explícito de dados.",
    ),
    _Criterion(
        "injection_hardening", "Proteção contra Injeção", _injection_hardening,
        risk="Vulnerabilidade a injeções de prompt e manipulação por inputs do usuário.",
        fix="Delimite inputs do usuário utilizando tags XML ou marcadores estritos de contorno.",
    ),
    _Criterion(
        "token_efficiency", "Eficiência de Tokens", _token_efficiency,
        risk="Desperdício de orçamento de tokens e diluição de atenção em modelos de contexto longo.",
        fix="Remova clichês de IA e frases de preenchimento para aumentar a densidade de informação.",
    ),
)


def audit_context_heuristics(skill_text: str) -> ContextAuditReport:
    """Nota de cada critério, riscos dos 2 piores e correções dos 3 piores."""
    text = skill_text.strip()
    scores = [CriterionScore(c.name, c.label, *c.evaluate(text)) for c in _CRITERIA]
    overall = sum(score.score for score in scores) / len(scores)
    worst = sorted(zip(scores, _CRITERIA, strict=True), key=lambda pair: pair[0].score)
    return ContextAuditReport(
        overall_score=overall,
        grade="Strong" if overall >= 8.0 else "Adequate" if overall >= 5.0 else "Weak",
        criteria=scores,
        predicted_risks=[criterion.risk for score, criterion in worst[:2] if score.score < 7.0]
        or ["Nenhum risco crítico imediato detectado no contexto fornecido."],
        top_fixes=[criterion.fix for _, criterion in worst[:3]],
    )
