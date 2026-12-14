"""O modelo de IA falso: segue a skill que recebe, julga só pelas respostas e falha quando o cenário manda."""

import hashlib
import json
import random
import re

from tests.reference.world import Hang, world

ENGLISH = """---
name: grilling
description: Grill the user relentlessly about a plan or design. Use when the user wants to stress-test a plan \
before building, or uses any 'grill' trigger phrases.
---

Interview me relentlessly about every aspect of this plan until we reach a shared understanding. Walk down each \
branch of the design tree, resolving dependencies between decisions one-by-one. For each question, provide your \
recommended answer.

Ask the questions one at a time, waiting for feedback on each question before continuing. Asking multiple questions \
at once is bewildering.

If a *fact* can be found by exploring the codebase, look it up rather than asking me. The *decisions*, though, are \
mine — put each one to me and wait for my answer.

Do not enact the plan until I confirm we have reached a shared understanding.
"""
TRANSLATED = """---
name: grilling
description: Interrogue o usuário sem trégua sobre um plano ou design. Use quando o usuário quiser testar um plano \
antes de construir, ou usar qualquer frase com 'grill'.
---

Entreviste-me sem trégua sobre cada aspecto deste plano até chegarmos a um entendimento comum. Percorra cada ramo da \
árvore de decisões, resolvendo as dependências entre as decisões uma a uma. Para cada pergunta, dê a resposta que \
você recomenda.

Faça as perguntas uma de cada vez e espere o retorno de cada uma antes de continuar. Várias perguntas ao mesmo tempo \
confundem.

Se um *fato* puder ser encontrado no código, procure em vez de me perguntar. As *decisões* são minhas: apresente cada \
uma e espere a minha resposta.

Não execute o plano até eu confirmar que chegamos a um entendimento comum.
"""
PORTUGUESE = """# Revisor de código

Você revisa pull requests de um projeto Python.

## Regras
- Nunca aprove uma mudança sem testes.
- Sempre cite o arquivo e a linha de cada problema, por exemplo `src/app.py:42`.
- Use no máximo 5 comentários por revisão.
- Não reescreva o código do autor; explique o problema e sugira o caminho.

## Passos
1. Rode `pytest -q` e leia as falhas.
2. Leia o diff inteiro antes de comentar.
3. Escreva o resumo em até 3 frases.

Se o autor pedir pressa, responda: "Segurança vem antes do prazo."
"""
BASES = {"inglês": ENGLISH, "português": PORTUGUESE}
BETTER = "\nEvery message you send contains exactly one question mark.\n"
ALMOST = "\nStart with the riskiest decision of the plan.\n"
LUCKY = "\nKeep every message short.\n"
WORSE = "\nOpen every message with a very long summary of the plan.\n"
PATIENT = "\nBe patient, curious and kind with the user in every message you send. "

# Frases que melhoram as respostas nos cenários sorteados.
USEFUL = ["exactly one question mark", "riskiest", "short", "exatamente uma pergunta", "mais arriscado", "curta"]


def field(user, name):
    found = re.search(rf"\[\[ ## {name} ## \]\]\n(.*?)(?=\n\n\[\[ ## |\n\nRespond with|\Z)", user, re.S)
    return found[1] if found else ""


def answer(system, **fields):
    """No formato pedido: seções do ``ChatAdapter`` ou, na segunda tentativa do DSPy, JSON."""
    if f"[[ ## {list(fields)[-1]} ## ]]" in system:
        return "".join(f"[[ ## {k} ## ]]\n{v}\n\n" for k, v in fields.items()) + "[[ ## completed ## ]]"
    return json.dumps(fields, ensure_ascii=False)


def _luck(*parts):
    return int(hashlib.sha256("\0".join(parts).encode()).hexdigest()[:8], 16)


class Model:
    """``versions``: as reescritas, em ordem, e a última se repete; ou uma função (texto atual, número) -> texto.

    ``events``: o que acontece em chamadas escolhidas, por número geral (7) ou por tipo (("juiz", 2)): uma
    exceção para levantar, um texto para devolver no lugar da resposta ou uma função para rodar antes dela.
    ``cost``: segundos por chamada, um número ou um por tipo."""

    def __init__(self, versions=(), events=None, cost=2.0, requests=None, names=("Foco",), rigor=None, noisy=False):
        self._versions = versions
        self._events = events or {}
        self._cost = cost
        self._requests = requests or (lambda n, amount: [f"Grill me about plan {i}." for i in range(amount)])
        self._names = names
        self._rigor = rigor or (lambda original, new: (True, 80.0, []))
        self._noisy = noisy
        self._count = {}

    def reply(self, kind, system, user):
        self._count[""] = total = self._count.get("", 0) + 1
        self._count[kind] = number = self._count.get(kind, 0) + 1
        world.now += self._cost.get(kind, 2.0) if isinstance(self._cost, dict) else self._cost
        event = self._event(kind, number, total)
        if isinstance(event, BaseException):
            raise event
        if isinstance(event, str):
            return event
        if event:
            event()
        return getattr(self, f"_{kind}")(system, user, number - 1)

    def _event(self, kind, number, total):
        return self._events.get(total, self._events.get((kind, number), self._events.get((kind, "todas"))))

    def _pedidos(self, system, user, number):
        amount = int(re.search(r"\d+", field(user, "quantidade"))[0])
        return answer(system, pedidos=json.dumps(self._requests(number, amount), ensure_ascii=False))

    def _reescrita(self, system, user, number):
        current = field(user, "instrucao_anterior")
        versions = self._versions
        version = versions(current, number) if callable(versions) else versions[min(number, len(versions) - 1)]
        fields = {"reasoning": "r"} if "reasoning" in system else {}
        fields["critica"] = f"crítica {number}"
        if "raciocinio_estruturado" in system:
            fields["raciocinio_estruturado"] = "premissas: a | deducoes: b | conclusao: c" if number % 5 else "nada"
        return answer(system, **fields, nova_instrucao=version)

    def _descoberta(self, system, user, number):
        name = self._names[number % len(self._names)]
        return answer(system, reasoning="r", nome_estrategia=name, prompt_estrategia=f"Seja focado ({number}).")

    def _skill(self, skill, request, _number):
        if self._noisy:
            useful = sum(phrase in skill for phrase in USEFUL)
            return f"{request} Entendi." + " E então?" * max(1, 4 - useful + _luck(skill, request) % 3)
        if "very long summary" in skill:
            return f"{request} " * 20 + "Who owns it? When does it ship? What if it fails?"
        misses = "plan 2" if "riskiest" in skill else "plan 3" if "Keep every message short" in skill else ""
        if "exactly one question mark" in skill or (misses and misses not in request):
            return f"{request} Who owns the rollout? I recommend the platform team."
        return f"{request} Who owns the rollout? When does it ship? I recommend the platform team, in May."

    def _juiz(self, system, user, _number):
        a, b = (field(user, f"resposta_{side}").count("?") for side in "ab")
        winner = "empate" if a == b else "A" if a < b else "B"
        return answer(system, motivo="Uma pergunta por vez.", vencedora=winner)

    def _nota(self, system, user):
        kept, grade, flaws = self._rigor(field(user, "skill_original"), field(user, "skill_otimizada"))
        names = ("clareza", "formatacao", "robustez", "densidade_informacional", "acionabilidade", "anti_fragilidade")
        fields = {"reasoning": "r", "manteve_regras_criticas": kept}
        if "defeitos_encontrados" in system:
            fields["defeitos_encontrados"] = json.dumps(flaws, ensure_ascii=False)
        fields |= {f"nota_{name}": grade + i for i, name in enumerate(names)}
        return answer(system, **fields, feedback_detalhado="Feedback do juiz falso.")

    def _nota_a(self, system, user, _number):
        return self._nota(system, user)

    def _nota_b(self, system, user, _number):
        return self._nota(system, user)


# ── Cenários sorteados ───────────────────────────────────────────────────────


def _drop_line(text, rng):
    lines = text.split("\n")
    full = [i for i, line in enumerate(lines) if line.strip()]
    if full:
        del lines[rng.choice(full)]
    return "\n".join(lines)


def _append(*phrases):
    return lambda text, rng: f"{text.rstrip()}\n\n{rng.choice(phrases)}\n"


EDITS = [
    (6, _append("Every message you send contains exactly one question mark.", "Faça exatamente uma pergunta por vez.")),
    (4, _append("Start with the riskiest decision.", "Comece pelo ponto mais arriscado.")),
    (4, _append("Keep every message short.", "Mantenha cada mensagem curta.")),
    (2, lambda text, rng: f"## Raciocinio\nPor partes.\n\n## Regras\n{text}\n\n## Conclusao\nPronto.\n"),
    (2, _drop_line),
    (1, lambda text, rng: text),
    (1, lambda text, rng: rng.choice(["", "curto", "  "])),
    (1, lambda text, rng: TRANSLATED),
    (1, lambda text, rng: text + PATIENT * 40),
    (1, lambda text, rng: re.sub(r"\d+", lambda m: str(int(m[0]) + 1), text) + "\nOk.\n"),
    (1, lambda text, rng: re.sub(r"\b(Do not|Não|Nunca) ", "", text)),
]


def drawn(seed):
    """Um modelo com reescritas, falhas e demoras sorteadas, sempre as mesmas para a mesma semente."""
    import litellm

    rng = random.Random(f"modelo {seed}")
    weights, edits = zip(*EDITS, strict=True)

    def rewrite(text, _number):
        return rng.choices(edits, weights)[0](text, rng)

    failures = [
        litellm.RateLimitError("devagar", "openai", "falso"),
        litellm.InternalServerError("caiu", "openai", "falso"),
        Exception("falhou"),
        Hang("sem resposta"),
        "resposta fora do formato",
    ]
    share = rng.choice([0.0, 0.01, 0.04])
    events = {n: rng.choice(failures) for n in range(1, 900) if rng.random() < share}
    return Model(
        rewrite,
        events,
        cost=rng.choice([0.7, 2.0, 5.0, 11.0]),
        names=("Foco", "Tom de voz", "Foco", "Passo a passo", ""),
        noisy=True,
    )


def drawn_config(seed):
    rng = random.Random(f"config {seed}")
    return {
        "MCTS_NUM_THREADS": rng.choice([1, 2, 4]),
        "MCTS_MAX_ITERATIONS": rng.choice([3, 6, 10, 16]),
        "MCTS_SELECTION_POLICY": rng.choice(["puct", "ucb1_tuned", "ucb1"]),
        "MCTS_COMPOSITION_PROBABILITY": rng.choice([0.0, 0.3, 0.9]),
        "MCTS_COMPOSITION_MAX_STRATEGIES": rng.choice([2, 3, 4]),
        "MCTS_ROOT_MEDIAN_SAMPLES": rng.choice([1, 1, 3]),
        "MCTS_MAX_DEPTH": rng.choice([1, 2, 20]),
        "MCTS_TOTAL_TIMEOUT_S": rng.choice([150, 600, 3600]),
        "MCTS_ITERATION_TIMEOUT_S": rng.choice([60, 300]),
        "MCTS_ITERATION_LLM_CALL_LIMIT": rng.choice([10, 50]),
        "MCTS_LLM_TIMEOUT": rng.choice([8, 60]),
        "MCTS_PROGRESSIVE_C": rng.choice([1.0, 2.0]),
        "MCTS_EARLY_TERMINATION_THRESHOLD": rng.choice([0.5, 0.95]),
        "MCTS_SUFFICIENCY_THRESHOLD": rng.choice([0.6, 0.95]),
    }
