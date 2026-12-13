import dspy
import re
import logging
from pathlib import Path
from typing import Literal
from src.signatures import Avaliacao, AvaliacaoModoB
from src.utils.fresh_answers import wants_fresh_answer
from src.utils.unicode_sanitizer import _sanitize_unicode_for_api
from src.infrastructure.judge_module import JudgeModule
from src.domain.agent_interfaces import (
    DiscoveredStrategy,
    SelfReflectiveOutput,
    MutadorCognitivoAgentOutput,
    IStrategyDiscoverer,
    ISelfReflectiveAgent,
    IMutadorCognitivoAgent,
    IAvaliadorModoB,
    IProvaPratica,
    VereditoComparacao,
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

class AvaliadorDeSkillSignature(dspy.Signature):
    """
    Avalia se uma skill otimizada para agentes de IA é estruturalmente superior à original.
    Analisa 6 dimensões ortogonais: clareza, formatação, robustez, densidade informacional,
    acionabilidade e anti-fragilidade. Todas as regras exigidas devem ser cumpridas.
    """
    skill_original: str = dspy.InputField()
    skill_otimizada: str = dspy.InputField()
    regras_adicionais: str = dspy.InputField(desc="Diretrizes, restrições ou métricas extras especificadas pelo usuário que devem ser estritamente seguidas.")

    manteve_regras_criticas: bool = dspy.OutputField(desc="True se nenhuma regra comportamental vital (inclusive as regras adicionais) foi omitida. False caso contrário.")
    nota_clareza: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando se a instrução é clara e direta. (use underscore '_' not hyphen '-' in field names)")
    nota_formatacao: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando o uso de markdown, listas e negritos. (use underscore '_' not hyphen '-' in field names)")
    nota_robustez: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando a imunidade a 'lost in the middle' e ambiguidades. (use underscore '_' not hyphen '-' in field names)")
    nota_densidade_informacional: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando a razão sinal/ruído - penaliza verbosidade vazia e repetição sem valor. (use underscore '_' not hyphen '-' in field names)")
    nota_acionabilidade: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando se as instruções são claras o suficiente para um agente de IA executar sem ambiguidade. (use underscore '_' not hyphen '-' in field names)")
    nota_anti_fragilidade: float = dspy.OutputField(desc="Nota de 0 a 100 avaliando se a skill resiste a edge cases, inputs adversariais e contextos ambíguos. (use underscore '_' not hyphen '-' in field names)")
    feedback_detalhado: str = dspy.OutputField(desc="Explicação detalhada dos pontos fortes e fracos, justificando as notas.")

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
    texto todo o contexto necessário (o plano, o código, os dados). Varie: um caso comum, um com pouca
    informação e um que ponha à prova uma regra da skill. Escreva no mesmo idioma da skill. Não cite a
    skill nem diga que é um teste."""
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


# Adapters

class DSPyStrategyDiscoverer(IStrategyDiscoverer):
    def __init__(self):
        self._predictor = dspy.ChainOfThought(StrategyDiscovererSignature)

    def __call__(self, skill_atual: str, feedbacks_recentes: str, estrategias_conhecidas: str) -> DiscoveredStrategy:
        res = self._predictor(
            skill_atual=_sanitize_unicode_for_api(skill_atual),
            feedbacks_recentes=_sanitize_unicode_for_api(feedbacks_recentes),
            estrategias_conhecidas=_sanitize_unicode_for_api(estrategias_conhecidas)
        )
        return DiscoveredStrategy(
            nome_estrategia=res.nome_estrategia,
            prompt_estrategia=res.prompt_estrategia
        )

class DSPySelfReflectiveAgent(ISelfReflectiveAgent):
    def __init__(self):
        self._predictor = dspy.ChainOfThought(SelfReflectiveAgentSignature)
        self._fast_predictor = dspy.Predict(SelfReflectiveAgentSignature)

    def __call__(self, instrucao_anterior: str, nota_anterior: str, feedback_juiz: str, estrategia_mutacao: str) -> SelfReflectiveOutput:
        # Sanitização para APIs que não aceitam Unicode (ex: Zhipu/Zai)
        instrucao_anterior = _sanitize_unicode_for_api(instrucao_anterior)
        feedback_juiz = _sanitize_unicode_for_api(feedback_juiz)
        estrategia_mutacao = _sanitize_unicode_for_api(estrategia_mutacao)

        # Uso avançado de módulos: selecionar arquitetura baseada na heurística
        if "direto" in estrategia_mutacao.lower() or "simples" in estrategia_mutacao.lower():
            predictor = self._fast_predictor
        else:
            predictor = self._predictor

        max_retries = 2
        res = None
        current_strategy = estrategia_mutacao
        for attempt in range(max_retries):
            res = predictor(
                instrucao_anterior=instrucao_anterior,
                nota_anterior=nota_anterior,
                feedback_juiz=feedback_juiz,
                estrategia_mutacao=current_strategy
            )
            
            if res.nova_instrucao and res.nova_instrucao.strip() and res.nova_instrucao.strip() != instrucao_anterior.strip():
                break
                
            # Internal Refine: hint aggressively if LLM generated identical output
            current_strategy += "\n[CRÍTICO] A ÚLTIMA RESPOSTA GERADA FOI IDÊNTICA À ORIGINAL. ISSO É INACEITÁVEL. VOCÊ DEVE REESCREVER O TEXTO APLICANDO A MUTAÇÃO!"

        return SelfReflectiveOutput(
            critica=res.critica,
            nova_instrucao=res.nova_instrucao
        )

class DSPyMutadorCognitivoAgent(IMutadorCognitivoAgent):
    def __init__(self):
        self._predictor = dspy.ChainOfThought(MutadorCognitivoAgentSignature)
        self._predict_predictor = dspy.Predict(MutadorCognitivoAgentSignature)

    def __call__(self, instrucao_anterior: str, nota_anterior: str, feedback_juiz: str, estrategia_mutacao: str) -> MutadorCognitivoAgentOutput:
        # Sanitização para APIs que não aceitam Unicode (ex: Zhipu/Zai)
        instrucao_anterior = _sanitize_unicode_for_api(instrucao_anterior)
        feedback_juiz = _sanitize_unicode_for_api(feedback_juiz)
        estrategia_mutacao = _sanitize_unicode_for_api(estrategia_mutacao)

        # Se a estratégia já exige raciocínio explícito estruturado, 
        # ChainOfThought pode causar redundância dupla. Podemos usar Predict em heurísticas lógicas.
        if "premissas" in estrategia_mutacao.lower() or "dedução" in estrategia_mutacao.lower():
            predictor = self._predict_predictor
        else:
            predictor = self._predictor

        _FORMAT_TEMPLATE = (
            "\n\n[FORMATO OBRIGATÓRIO DA RESPOSTA]\n"
            "O campo nova_instrucao DEVE seguir este template exato:\n"
            "## Raciocinio\n[analise logica]\n\n"
            "## Regras\n[regras derivadas]\n\n"
            "## Conclusao\n[conclusao final]\n"
            "Títulos e texto ficam no idioma da instrucao_anterior.\n"
        )

        max_retries = 2
        res = None
        current_strategy = estrategia_mutacao
        for attempt in range(max_retries):
            res = predictor(
                instrucao_anterior=instrucao_anterior,
                nota_anterior=nota_anterior,
                feedback_juiz=feedback_juiz,
                estrategia_mutacao=current_strategy
            )

            if res.nova_instrucao and res.nova_instrucao.strip() and res.nova_instrucao.strip() != instrucao_anterior.strip():
                break

            # Reforça o formato obrigatório no retry
            current_strategy = estrategia_mutacao + _FORMAT_TEMPLATE + (
                "\n[CRÍTICO] A ÚLTIMA RESPOSTA GERADA FOI IDÊNTICA À ORIGINAL. "
                "ISSO É INACEITÁVEL. VOCÊ DEVE REESCREVER O TEXTO APLICANDO A MUTAÇÃO!"
            )

        return MutadorCognitivoAgentOutput(
            critica=res.critica,
            raciocinio_estruturado=res.raciocinio_estruturado,
            nova_instrucao=res.nova_instrucao
        )


def _normalize_json_keys(text: str) -> str:
    """Converte hífens em underscores nos nomes de chaves JSON."""
    # Pattern: match quoted JSON keys containing hyphens
    # Looks for "key-with-hyphens": pattern
    pattern = re.compile(r'"([^"]*-[^"]*)"\s*:')

    def replace_hyphens(match):
        key = match.group(1)
        normalized = key.replace('-', '_')
        return f'"{normalized}":'

    return pattern.sub(replace_hyphens, text)


class NormalizingLM(dspy.LM):
    """Wrapper de LM que normaliza chaves JSON com hífen para underscore.
    Herda de dspy.LM para satisfazer o contrato dspy.BaseLM exigido pelo DSPy
    (isinstance check em predict.py)."""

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
        if isinstance(result, list):
            normalized = []
            for r in result:
                if isinstance(r, str):
                    nr = _normalize_json_keys(r)
                    if nr != r:
                        logging.info(
                            "[NormalizingLM] Chaves JSON com hífen foram normalizadas "
                            "para underscore na resposta do LM."
                        )
                    normalized.append(nr)
                else:
                    normalized.append(r)
            return normalized
        return result

    def __getattr__(self, name):
        # Fallback para atributos não copiados explicitamente
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._wrapped_lm, name)


class DSPyAvaliadorModoB(IAvaliadorModoB):
    def __init__(self, predictor=None):
        self._predictor = predictor or dspy.ChainOfThought(AvaliadorModoBSignature)
        # Normalização de schema (hyphen→underscore) é injetada globalmente
        # via NormalizingLM em config.py (dspy.configure), não via monkey-patch aqui.
        # Isso evita conflitos com Predict que usa settings.lm (None em __init__).

    def __call__(self, skill_original: str, skill_otimizada: str, regras_adicionais: str) -> AvaliacaoModoB:
        if not regras_adicionais:
            regras_adicionais = 'Preservar todas as regras comportamentais anteriores.'

        res = self._predictor(
            skill_original=_sanitize_unicode_for_api(skill_original),
            skill_otimizada=_sanitize_unicode_for_api(skill_otimizada),
            regras_adicionais=_sanitize_unicode_for_api(regras_adicionais)
        )

        return AvaliacaoModoB(
            manteve_regras_criticas=bool(res.manteve_regras_criticas),
            defeitos_encontrados=list(getattr(res, 'defeitos_encontrados', [])),
            nota_clareza=float(res.nota_clareza),
            nota_formatacao=float(res.nota_formatacao),
            nota_robustez=float(res.nota_robustez),
            nota_densidade_informacional=float(res.nota_densidade_informacional),
            nota_acionabilidade=float(res.nota_acionabilidade),
            nota_anti_fragilidade=float(res.nota_anti_fragilidade),
            feedback_detalhado=res.feedback_detalhado
        )

class DSPyProvaPratica(IProvaPratica):
    def __init__(self):
        self._gerador = dspy.Predict(GeradorPedidosSignature)
        self._comparador = dspy.Predict(ComparadorRespostasSignature)

    def gerar_pedidos(self, skill: str, quantidade: int) -> list[str]:
        return list(self._gerador(skill=_sanitize_unicode_for_api(skill), quantidade=quantidade).pedidos or [])

    def executar(self, skill: str, pedido: str) -> str:
        """Usa a skill como o agente a usaria: instrução do sistema, com o pedido do usuário logo depois."""
        resposta = dspy.settings.lm(messages=[
            {"role": "system", "content": _sanitize_unicode_for_api(skill)},
            {"role": "user", "content": _sanitize_unicode_for_api(pedido)},
        ])[0]
        # Modelos que mostram o raciocínio devolvem um dicionário, com a resposta em "text".
        return (resposta.get("text") if isinstance(resposta, dict) else resposta) or ""

    def comparar(self, objetivo: str, pedido: str, resposta_a: str, resposta_b: str) -> VereditoComparacao:
        res = self._comparador(
            objetivo=_sanitize_unicode_for_api(objetivo),
            pedido=_sanitize_unicode_for_api(pedido),
            resposta_a=_sanitize_unicode_for_api(resposta_a),
            resposta_b=_sanitize_unicode_for_api(resposta_b),
        )
        return VereditoComparacao(vencedora=res.vencedora, motivo=res.motivo or "")


avaliador_modo_b_module = JudgeModule()

def load_avaliador():
    model_path_b = Path('src/outputs/models/avaliador_modo_b_otimizado.json')
    if model_path_b.exists():
        try:
            avaliador_modo_b_module.load(str(model_path_b))
            print(f"[*] Avaliador otimizado Modo B carregado de {model_path_b}.")
        except Exception as e:
            print(f"[!] Erro ao carregar avaliador Modo B: {e}")

# Helpers for drift runner that needs to inject its own predictor
def _invoke_judge_with(module, exemplo, predicao) -> Avaliacao:
    regras = getattr(exemplo, 'regras_adicionais', '')
    if not regras:
        regras = 'Preservar todas as regras comportamentais anteriores.'

    res = module(
        skill_original=exemplo.skill_original,
        skill_otimizada=predicao.skill_otimizada,
        regras_adicionais=regras
    )

    return Avaliacao(
        manteve_regras_criticas=bool(res.manteve_regras_criticas),
        nota_clareza=float(res.nota_clareza),
        nota_formatacao=float(res.nota_formatacao),
        nota_robustez=float(res.nota_robustez),
        nota_densidade_informacional=float(res.nota_densidade_informacional),
        nota_acionabilidade=float(res.nota_acionabilidade),
        nota_anti_fragilidade=float(res.nota_anti_fragilidade),
        feedback_detalhado=res.feedback_detalhado
    )

def _invoke_judge_modo_b_with(module, exemplo, predicao) -> AvaliacaoModoB:
    regras = getattr(exemplo, 'regras_adicionais', '')
    if not regras:
        regras = 'Preservar todas as regras comportamentais anteriores.'

    res = module(
        skill_original=exemplo.skill_original,
        skill_otimizada=predicao.skill_otimizada,
        regras_adicionais=regras
    )

    return AvaliacaoModoB(
        manteve_regras_criticas=bool(res.manteve_regras_criticas),
        defeitos_encontrados=list(getattr(res, 'defeitos_encontrados', [])),
        nota_clareza=float(res.nota_clareza),
        nota_formatacao=float(res.nota_formatacao),
        nota_robustez=float(res.nota_robustez),
        nota_densidade_informacional=float(res.nota_densidade_informacional),
        nota_acionabilidade=float(res.nota_acionabilidade),
        nota_anti_fragilidade=float(res.nota_anti_fragilidade),
        feedback_detalhado=res.feedback_detalhado
    )
