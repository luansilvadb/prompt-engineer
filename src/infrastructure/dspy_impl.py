"""Tudo que o programa pede ao modelo: as assinaturas do DSPy e quem as usa."""

import logging
import re
from typing import Literal

import dspy

from src.config import JUDGE_PATH
from src.domain.agent_interfaces import IProvaPratica, VereditoComparacao
from src.signatures import SCORE_WEIGHTS, AvaliacaoModoB
from src.utils.fresh_answers import wants_fresh_answer

DEFAULT_RULES = "Preservar todas as regras comportamentais anteriores."
# Vai depois da skill, com o mesmo texto para a original e para a nova.
NO_TOOLS_NOTICE = (
    "No tools are available in this conversation: you cannot read files, run commands, browse or call functions. "
    "Do not write tool calls. Always reply to the user in text."
)


class StrategyDiscovererSignature(dspy.Signature):
    """Analisa o contexto atual (a skill, as falhas passadas, e o que já foi tentado) e INVENTA uma heurística de mutação totalmente nova e criativa para quebrar o platô atual."""
    skill_atual: str = dspy.InputField(desc="O estado atual da instrução que estamos tentando melhorar.")
    feedbacks_recentes: str = dspy.InputField(desc="Resumo das críticas mais recentes, o que está falhando?")
    estrategias_conhecidas: str = dspy.InputField(desc="Lista das estratégias que o sistema já conhece. VOCÊ NÃO PODE REPETIR ESTAS.")
    nome_estrategia: str = dspy.OutputField(desc="Um nome curto e impactante para sua nova estratégia (ex: 'Paradoxo de Exclusão').")
    prompt_estrategia: str = dspy.OutputField(desc="O prompt detalhado descrevendo exatamente COMO aplicar esta estratégia. Deve ser imperativo e focado (ex: 'Reescreva tudo removendo...').")


class SelfReflectiveAgentSignature(dspy.Signature):
    """Analisa uma instrução avaliada. OBRIGATÓRIO: Mesmo que a nota seja altíssima, você DEVE propor uma reescrita usando uma abordagem diferente, testando novos formatos ou tons arquiteturais. É PROIBIDO dizer que a instrução atual está perfeita e recusar-se a alterá-la."""
    instrucao_anterior: str = dspy.InputField()
    nota_anterior: str = dspy.InputField()
    feedback_juiz: str = dspy.InputField(desc="Feedback detalhado do avaliador explicando os motivos da nota.")
    estrategia_mutacao: str = dspy.InputField(desc="Estratégia de mutação a ser aplicada nesta iteração. Siga rigorosamente a diretriz.")
    critica: str = dspy.OutputField(desc="Análise do feedback e proposta de qual nova abordagem testar (proibido dizer que está perfeito).")
    nova_instrucao: str = dspy.OutputField(desc="A nova skill reescrita e otimizada, formatada em Markdown, no mesmo idioma da instrucao_anterior.")


class MutadorCognitivoAgentSignature(dspy.Signature):
    """Analisa a instrução com derivação lógica estruturada obrigatória. OBRIGATÓRIO: preencha
    raciocinio_estruturado com premissas, deduções e conclusão explícitas antes de reescrever.
    A nova instrução DEVE incluir EXATAMENTE as três seções no seguinte formato:

    ## Raciocinio
    [explicação da derivação lógica]

    ## Regras
    [regras extraídas]

    ## Conclusao
    [conclusão final]

    NOTA: Use 'Raciocinio', 'Regras', 'Conclusao' (sem acentos) nos headings. Se a instrucao_anterior
    não estiver em português, escreva tudo no idioma dela, inclusive os headings (em inglês:
    'Reasoning', 'Rules', 'Conclusion')."""
    instrucao_anterior: str = dspy.InputField()
    nota_anterior: str = dspy.InputField()
    feedback_juiz: str = dspy.InputField(desc="Feedback detalhado do avaliador explicando os motivos da nota.")
    estrategia_mutacao: str = dspy.InputField(desc="Estratégia de mutação a ser aplicada nesta iteração. Siga rigorosamente a diretriz.")
    critica: str = dspy.OutputField(desc="Análise do feedback e proposta de nova abordagem com derivação cognitiva.")
    raciocinio_estruturado: str = dspy.OutputField(
        desc="Derivação lógica obrigatória com campos: premissas | deducoes | conclusao. Não pode ser genérico."
    )
    nova_instrucao: str = dspy.OutputField(
        desc="A nova skill reescrita em Markdown. DEVE conter EXATAMENTE as seções: ## Raciocinio, ## Regras, ## Conclusao (use sem acento nos headings), com títulos e texto no mesmo idioma da instrucao_anterior."
    )


class AvaliadorModoBSignature(dspy.Signature):
    """
    Avalia se uma skill otimizada para agentes de IA e estruturalmente superior a original.
    Analisa 6 dimensoes: clareza, formatacao, robustez, densidade informacional,
    acionabilidade e anti-fragilidade. Enumere contradicoes e defeitos primeiro.

    REGRAS DE AVALIACAO (OBRIGATORIO seguir):
    (1) PRIORIZE instruction following sobre estilo superficial.
        Um output que executa precisamente a instrucao e SEMPRE melhor
        que um output com tom polido mas que desvia do solicitado.
    (2) Vocabulario pomposo sem substancia DEVE ser penalizado na nota
        de densidade informacional. Palavras como 'axioma', 'decomposicao
        espectral', 'oraculo' sem necessidade tecnica sao ruido, nao qualidade.
    (3) Outputs com MAIS ou MENOS conteudo que o solicitado sao piores,
        independente da qualidade do conteudo extra.
    (4) REGRAS ADICIONAIS SAO CONTRATO INABALAVEL. O campo regras_adicionais
        contem restricoes que DEVEM ser preservadas na skill_otimizada.
        Se a skill_otimizada violar QUALQUER restricao das regras_adicionais,
        manteve_regras_criticas DEVE ser False. Nao ha excecoes nem
        interpretacoes criativas - a violacao e binaria e inegociavel.
    """
    skill_original: str = dspy.InputField()
    skill_otimizada: str = dspy.InputField()
    regras_adicionais: str = dspy.InputField(desc="Diretrizes, restrições ou métricas extras especificadas pelo usuário que devem ser estritamente seguidas.")

    manteve_regras_criticas: bool = dspy.OutputField(desc="True se nenhuma regra comportamental vital (inclusive as regras adicionais) foi omitida. False caso contrário.")
    defeitos_encontrados: list[str] = dspy.OutputField(desc="Lista de violações, paradoxos e ambiguidades detectadas.")
    nota_clareza: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando se a instrução é clara e direta. (use underscore '_' not hyphen '-' in field names)")
    nota_formatacao: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando o uso de markdown, listas e negritos. (use underscore '_' not hyphen '-' in field names)")
    nota_robustez: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando a imunidade a 'lost in the middle' e ambiguidades. (use underscore '_' not hyphen '-' in field names)")
    nota_densidade_informacional: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando a razão sinal/ruído - penaliza verbosidade vazia e repetição sem valor. (use underscore '_' not hyphen '-' in field names)")
    nota_acionabilidade: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando se as instruções são claras o suficiente para um agente de IA executar sem ambiguidade. (use underscore '_' not hyphen '-' in field names)")
    nota_anti_fragilidade: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando se a skill resiste a edge cases, inputs adversariais e contextos ambíguos. (use underscore '_' not hyphen '-' in field names)")
    feedback_detalhado: str = dspy.OutputField(desc="Explicação detalhada dos pontos fortes e fracos, justificando as notas.")


class GeradorPedidosSignature(dspy.Signature):
    """Cria pedidos realistas que um usuário faria a um agente que segue a skill.

    Cada pedido será respondido uma única vez, sem ferramentas, arquivos ou internet: ponha no próprio
    texto todo o contexto necessário (o plano, o código, os dados). Varie, sem repetir a situação: casos
    comuns, casos com pouca informação e casos que ponham à prova uma regra da skill. Escreva no mesmo
    idioma da skill. Não cite a skill nem diga que é um teste."""
    skill: str = dspy.InputField()
    quantidade: int = dspy.InputField()
    pedidos: list[str] = dspy.OutputField(desc="Exatamente a quantidade pedida, cada item com a mensagem completa do usuário.")


class ComparadorRespostasSignature(dspy.Signature):
    """Compara às cegas duas respostas ao mesmo pedido e diz qual atende melhor ao objetivo.

    Julgue só o que está escrito nas respostas. Cumprir o objetivo e as regras dele vale mais do que
    estilo ou tamanho. A ordem das respostas foi sorteada e não significa nada. Responda 'empate' quando
    a diferença for pequena ou de gosto."""
    objetivo: str = dspy.InputField(desc="O que o agente que respondeu tem de fazer e as regras que tem de cumprir.")
    pedido: str = dspy.InputField()
    resposta_a: str = dspy.InputField()
    resposta_b: str = dspy.InputField()
    motivo: str = dspy.OutputField(desc="Uma ou duas frases com a diferença concreta que decidiu.")
    vencedora: Literal["A", "B", "empate"] = dspy.OutputField()


class RewriteAgent:
    """Pede uma nova versão da skill. Se ela voltar vazia ou igual à original, insiste uma vez.

    Estratégias que citam uma das ``direct_words`` dispensam o raciocínio que o ChainOfThought pede antes da resposta.
    ``format_reminder`` acompanha o segundo pedido."""

    def __init__(self, signature: type[dspy.Signature], direct_words: tuple[str, ...], format_reminder: str = "") -> None:
        self._predictor = dspy.ChainOfThought(signature)
        self._direct_predictor = dspy.Predict(signature)
        self._direct_words = direct_words
        self._reminder = (
            f"{format_reminder}\n[CRÍTICO] A ÚLTIMA RESPOSTA GERADA FOI IDÊNTICA À ORIGINAL. "
            "ISSO É INACEITÁVEL. VOCÊ DEVE REESCREVER O TEXTO APLICANDO A MUTAÇÃO!"
        )

    def __call__(
        self, instrucao_anterior: str, nota_anterior: str, feedback_juiz: str, estrategia_mutacao: str
    ) -> dspy.Prediction:
        strategy = estrategia_mutacao.lower()
        direct = any(word in strategy for word in self._direct_words)
        predictor = self._direct_predictor if direct else self._predictor
        for reminder in ("", self._reminder):
            answer = predictor(
                instrucao_anterior=instrucao_anterior,
                nota_anterior=nota_anterior,
                feedback_juiz=feedback_juiz,
                estrategia_mutacao=estrategia_mutacao + reminder,
            )
            if (answer.nova_instrucao or "").strip() not in ("", instrucao_anterior.strip()):
                break
        return answer


def strategy_discoverer() -> dspy.Module:
    return dspy.ChainOfThought(StrategyDiscovererSignature)


def reflective_agent() -> RewriteAgent:
    return RewriteAgent(SelfReflectiveAgentSignature, direct_words=("direto", "simples"))


def cognitive_agent() -> RewriteAgent:
    return RewriteAgent(
        MutadorCognitivoAgentSignature,
        direct_words=("premissas", "dedução"),
        format_reminder=(
            "\n\n[FORMATO OBRIGATÓRIO DA RESPOSTA]\n"
            "O campo nova_instrucao DEVE seguir este template exato:\n"
            "## Raciocinio\n[analise logica]\n\n"
            "## Regras\n[regras derivadas]\n\n"
            "## Conclusao\n[conclusao final]\n"
            "Títulos e texto ficam no idioma da instrucao_anterior.\n"
        ),
    )


class DSPyProvaPratica(IProvaPratica):
    def __init__(self) -> None:
        self._gerador = dspy.Predict(GeradorPedidosSignature)
        self._comparador = dspy.Predict(ComparadorRespostasSignature)

    def gerar_pedidos(self, skill: str, quantidade: int) -> list[str]:
        return list(self._gerador(skill=skill, quantidade=quantidade).pedidos or [])

    def executar(self, skill: str, pedido: str) -> str:
        """Usa a skill como o agente a usaria: instrução do sistema, com o pedido do usuário logo depois.

        Na prova não há ferramentas. Sem o aviso, o modelo às vezes responde só com uma chamada de ferramenta."""
        resposta = dspy.settings.lm(messages=[
            {"role": "system", "content": f"{skill}\n\n{NO_TOOLS_NOTICE}"},
            {"role": "user", "content": pedido},
        ])[0]
        # Modelos que mostram o raciocínio devolvem um dicionário, com a resposta em "text".
        return (resposta.get("text") if isinstance(resposta, dict) else resposta) or ""

    def comparar(self, objetivo: str, pedido: str, resposta_a: str, resposta_b: str) -> VereditoComparacao:
        res = self._comparador(objetivo=objetivo, pedido=pedido, resposta_a=resposta_a, resposta_b=resposta_b)
        return VereditoComparacao(vencedora=res.vencedora, motivo=res.motivo or "")


class JudgeModule(dspy.Module):
    """O juiz que dá as 6 notas, no formato que os otimizadores do DSPy compilam e salvam."""

    def __init__(self) -> None:
        super().__init__()
        self.judge = dspy.ChainOfThought(AvaliadorModoBSignature)

    def forward(self, skill_original: str, skill_otimizada: str, regras_adicionais: str) -> dspy.Prediction:
        return self.judge(
            skill_original=skill_original,
            skill_otimizada=skill_otimizada,
            regras_adicionais=regras_adicionais or DEFAULT_RULES,
        )


def ask_judge(
    judge: JudgeModule, skill_original: str, skill_otimizada: str, regras_adicionais: str
) -> AvaliacaoModoB:
    """A avaliação do juiz com as notas conferidas. Nota que não é um número de 0 a 100 vira ``ValueError``."""
    res = judge(skill_original=skill_original, skill_otimizada=skill_otimizada, regras_adicionais=regras_adicionais)
    return AvaliacaoModoB(
        manteve_regras_criticas=bool(res.manteve_regras_criticas),
        defeitos_encontrados=list(res.defeitos_encontrados),
        feedback_detalhado=res.feedback_detalhado,
        **{name: getattr(res, name) for name, _ in SCORE_WEIGHTS},
    )


def check_compiled_judge() -> None:
    """Avisa no terminal se o juiz compilado abre. A otimização não usa esse juiz."""
    judge = JudgeModule()
    if not JUDGE_PATH.exists():
        return
    try:
        judge.load(str(JUDGE_PATH))
        print(f"[*] Avaliador otimizado Modo B carregado de {JUDGE_PATH}.")
    except Exception as e:
        print(f"[!] Erro ao carregar avaliador Modo B: {e}")


def _normalize_json_keys(text: str) -> str:
    """Troca hífens por "_" nos nomes das chaves JSON."""
    return re.sub(r'"([^"]*-[^"]*)"\s*:', lambda match: f'"{match.group(1).replace("-", "_")}":', text)


class NormalizingLM(dspy.LM):
    """Usa outro LM e corrige as chaves JSON com hífen que ele devolve, antes de o DSPy ler a resposta.

    Herda de ``dspy.LM`` porque o DSPy só aceita um ``BaseLM``."""

    def __init__(self, lm: dspy.LM):
        super().__init__(
            model=lm.model,
            model_type=getattr(lm, "model_type", "chat"),
            temperature=getattr(lm, "temperature", 0.0),
            max_tokens=getattr(lm, "max_tokens", 1000),
            cache=getattr(lm, "cache", True),
        )
        self._wrapped_lm = lm
        self.history = getattr(lm, "history", [])
        self.num_retries = getattr(lm, "num_retries", 3)
        self.provider = getattr(lm, "provider", None)
        self.kwargs = getattr(lm, "kwargs", {})

    def forward(self, prompt=None, messages=None, **kwargs):
        return self._wrapped_lm.forward(prompt=prompt, messages=messages, **kwargs)

    async def aforward(self, prompt=None, messages=None, **kwargs):
        return await self._wrapped_lm.aforward(prompt=prompt, messages=messages, **kwargs)

    def __call__(self, prompt=None, messages=None, **kwargs):
        if wants_fresh_answer():
            kwargs["cache"] = False
        if messages is not None:  # o DSPy 3.5 recusa o parâmetro, mesmo vazio
            kwargs["messages"] = messages
        result = super().__call__(prompt, **kwargs)
        if not isinstance(result, list):
            return result
        normalized = [_normalize_json_keys(answer) if isinstance(answer, str) else answer for answer in result]
        if normalized != result:
            logging.info("[NormalizingLM] Chaves JSON com hífen foram normalizadas para underscore na resposta do LM.")
        return normalized

    def __getattr__(self, name):
        """Atributos que não foram copiados vêm do LM original."""
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._wrapped_lm, name)
