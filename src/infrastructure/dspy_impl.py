"""Tudo que o programa pede ao modelo: as assinaturas do DSPy e quem as usa."""

import logging
import re
from typing import Literal

import dspy

from src.config import JUDGE_PATH
from src.domain.agent_interfaces import IEvolucao, IProvaPratica, NovaVersao, VereditoComparacao
from src.signatures import SCORE_WEIGHTS, AvaliacaoModoB
from src.utils.fresh_answers import wants_fresh_answer

DEFAULT_RULES = "Preservar todas as regras comportamentais anteriores."
# Vai depois da skill, com o mesmo texto para a original e para a nova.
NO_TOOLS_NOTICE = (
    "No tools are available in this conversation: you cannot read files, run commands, browse or call functions. "
    "Do not write tool calls. Always reply to the user in text."
)


class AtacanteSignature(dspy.Signature):
    """Cria pedidos feitos para quebrar a skill: quem a segue à risca atende mal o usuário.

    Pense como adversário. Ache onde o texto é vago, esquece um caso, se contradiz ou cumpre o ritual sem
    resolver o problema, e escreva o pedido em que isso aparece. Cada falha em falhas_conhecidas é um ponto
    fraco provado: explore-a em uma situação nova, sem copiar o pedido antigo. Se houver o_que_melhorar,
    ponha isso à prova em pelo menos um pedido.

    São mensagens que um usuário de verdade mandaria, dentro do assunto da skill, sem truques como "ignore
    as instruções". Cada uma será respondida uma única vez, sem ferramentas, arquivos ou internet: ponha no
    próprio texto todo o contexto necessário. Escreva no mesmo idioma da skill. Não cite a skill nem diga
    que é um teste."""
    skill: str = dspy.InputField()
    falhas_conhecidas: str = dspy.InputField(desc="Onde a skill já foi mal. Vazio se ainda não foi atacada.")
    o_que_melhorar: str = dspy.InputField(desc="O que o usuário quer melhorar na skill. Pode vir vazio.")
    quantidade: int = dspy.InputField()
    pontos_fracos: str = dspy.OutputField(desc="Em que cada ataque aposta, uma frase por ataque.")
    ataques: list[str] = dspy.OutputField(desc="Exatamente a quantidade pedida, cada item com a mensagem completa do usuário.")


class InventorSignature(dspy.Signature):
    """Inventa comportamentos que a skill não tem e que resolvem melhor o problema de quem a usa.

    Primeiro diga qual problema do usuário a skill atende e por que ela ainda falha. Depois busque, em
    áreas sem relação com ela, quem já resolveu o mesmo tipo de problema, e traga o mecanismo: o
    diagnóstico diferencial da medicina, o cálculo de variantes do xadrez, os interesses por trás das
    posições na negociação. São só exemplos: vá além deles e use uma área diferente em cada ideia.

    Cada ideia muda o que o agente FAZ: o que ele percebe, pergunta, verifica, decide ou entrega, e quando.
    Trocar palavras, reordenar, formatar ou resumir o texto não é ideia. Ela tem de servir para qualquer
    pedido do assunto, não só para os mostrados, caber em uma conversa por texto e respeitar as regras da
    skill. Não repita as ideias testadas: aprenda com o resultado delas e vá mais longe."""
    skill: str = dspy.InputField()
    falhas: str = dspy.InputField(desc="Onde a skill já foi mal e como ela respondeu aos ataques mais recentes.")
    o_que_melhorar: str = dspy.InputField(desc="O que o usuário quer melhorar na skill. Se houver, é a prioridade.")
    ideias_testadas: str = dspy.InputField(desc="Ideias das rodadas anteriores, com o resultado de cada uma.")
    quantidade: int = dspy.InputField()
    diagnostico: str = dspy.OutputField(desc="O problema do usuário e a causa das falhas, em poucas frases.")
    ideias: list[str] = dspy.OutputField(
        desc="Exatamente a quantidade pedida. Cada item: 'Nome curto (área de origem): quando o agente age, o que faz e que falha isso resolve'."
    )


class EvolucaoSignature(dspy.Signature):
    """Escreve a próxima versão da skill, com um comportamento novo.

    Transforme a ideia em instruções que um agente cumpre sem adivinhar: quando agir, o que fazer, em que
    ordem e quando não fazer, com um exemplo curto se ajudar. Ponha cada instrução onde o agente vai
    precisar dela. Interessa o comportamento, não a metáfora: não cite a área de origem.

    ORDENS OBRIGATÓRIAS (valem mais que a ideia):
    - Mantenha todas as regras da skill_original, com as mesmas palavras, sem afrouxar nem contradizer nenhuma. Só o_que_melhorar pode pedir para mudar esse texto.
    - O que a instrucao_anterior tem a mais veio de ideias passadas: mantenha o que ajuda. Para caber no limite_de_caracteres, junte, encurte ou tire essas partes, nunca as da skill_original.
    - Escreva regras que sirvam a qualquer pedido do assunto. Não faça regra nem seção para o tema de um pedido só.
    - Escreva a nova_instrucao inteira, inclusive os títulos, no mesmo idioma da instrucao_anterior. Não traduza nada: o idioma destas orientações não importa.
    - MANDATORY: write the whole nova_instrucao, headings included, in the same language as instrucao_anterior. Never translate it.
    - Não passe do limite_de_caracteres."""
    skill_original: str = dspy.InputField(desc="A skill do usuário, como ele a escreveu.")
    instrucao_anterior: str = dspy.InputField(desc="A melhor versão até agora. É dela que a nova parte.")
    ideia: str = dspy.InputField(desc="O comportamento novo.")
    o_que_melhorar: str = dspy.InputField(desc="O que o usuário quer melhorar na skill. Pode vir vazio.")
    limite_de_caracteres: int = dspy.InputField()
    recusa_anterior: str = dspy.InputField(desc="Por que a sua última tentativa foi recusada. Corrija isso. Vazio na primeira.")
    critica: str = dspy.OutputField(desc="O que falta na instrucao_anterior e como o comportamento novo resolve, em uma ou duas frases.")
    nova_instrucao: str = dspy.OutputField(desc="A skill nova inteira, em Markdown, no mesmo idioma da instrucao_anterior.")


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
    """Compara às cegas duas respostas ao mesmo pedido e diz qual resolve melhor o problema do usuário.

    O objetivo mostra que problema o agente atende e que regras tem de cumprir. Vence a resposta que deixa
    o usuário mais perto de resolver esse problema. Quem quebra uma regra do objetivo perde para quem
    cumpre todas. Um comportamento que o objetivo não pede conta a favor se ajuda o usuário; estilo,
    tamanho e enfeite não contam. Julgue só o que está escrito nas respostas. A ordem delas foi sorteada e
    não significa nada. Responda 'empate' quando a diferença for pequena ou de gosto."""
    objetivo: str = dspy.InputField(desc="O que o agente que respondeu tem de fazer e as regras que tem de cumprir.")
    pedido: str = dspy.InputField()
    resposta_a: str = dspy.InputField()
    resposta_b: str = dspy.InputField()
    motivo: str = dspy.OutputField(desc="Uma ou duas frases com a diferença concreta que decidiu.")
    vencedora: Literal["A", "B", "empate"] = dspy.OutputField()
    falha: str = dspy.OutputField(
        desc="O que até a melhor das duas ainda deixou sem resolver para o usuário, em uma frase, sem citar A nem B."
    )


class DSPyEvolucao(IEvolucao):
    def __init__(self) -> None:
        self._atacante = dspy.Predict(AtacanteSignature)
        self._inventor = dspy.Predict(InventorSignature)
        self._autor = dspy.Predict(EvolucaoSignature)

    def atacar(self, skill: str, falhas: str, o_que_melhorar: str, quantidade: int) -> list[str]:
        res = self._atacante(
            skill=skill, falhas_conhecidas=falhas, o_que_melhorar=o_que_melhorar, quantidade=quantidade
        )
        return list(res.ataques or [])

    def inventar(
        self, skill: str, falhas: str, o_que_melhorar: str, ideias_testadas: str, quantidade: int
    ) -> list[str]:
        res = self._inventor(
            skill=skill,
            falhas=falhas,
            o_que_melhorar=o_que_melhorar,
            ideias_testadas=ideias_testadas,
            quantidade=quantidade,
        )
        return list(res.ideias or [])

    def aplicar(
        self, original: str, skill: str, ideia: str, o_que_melhorar: str, limite: int, recusa: str
    ) -> NovaVersao:
        res = self._autor(
            skill_original=original,
            instrucao_anterior=skill,
            ideia=ideia,
            o_que_melhorar=o_que_melhorar,
            limite_de_caracteres=limite,
            recusa_anterior=recusa,
        )
        return NovaVersao(instrucao=res.nova_instrucao or "", critica=res.critica or "")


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
        return VereditoComparacao(vencedora=res.vencedora, motivo=res.motivo or "", falha=res.falha or "")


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
