"""Prova prática: a skill nova responde melhor que a original?

Cria 6 pedidos de exemplo uma única vez, usa a original e a versão nova como instrução em cada um e
mostra as duas respostas a um juiz que não sabe qual é qual. Empate e erro de chamada não são vitória.

1. Triagem (``judge``): toda candidata responde aos mesmos 3 pedidos e passa se vencer 2. Antes de gastar
   chamadas, tamanho e preservação (sem LLM) barram a mais longa que o dobro da original, a traduzida e
   a que perdeu uma regra. São muitas candidatas, então alguma passa por sorte.
2. Prova final (``confirm``): só a melhor da triagem, nos outros 3 pedidos, com cada par de respostas
   julgado nas duas ordens. Precisa vencer tudo.
"""

import random
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass
from typing import Any

from src.domain.agent_interfaces import IProvaPratica
from src.evaluators.preservation import check_preservation
from src.experience_store import hash_instruction
from src.utils.fresh_answers import fresh_answers

REQUESTS = 3  # em cada etapa
WINS_NEEDED = 2  # na triagem; a prova final exige todos
MAX_SIZE_RATIO = 2
# Nota da original: empata consigo mesma. Quem passa na triagem tem 2/3 ou 1, sempre acima.
NEUTRAL_SCORE = 0.5

_WIN, _TIE, _LOSS, _ERROR = "venceu", "empatou", "perdeu", "erro"
_REFUSED = {  # motivo da recusa: (uma versão, várias versões)
    "idioma": ("mudou o idioma", "mudaram o idioma"),
    "tamanho": ("passou do dobro do tamanho", "passaram do dobro do tamanho"),
    "regra": ("perdeu ou contradisse uma regra", "perderam ou contradisseram alguma regra"),
    "prova": (
        f"não respondeu melhor que a original em pelo menos {WINS_NEEDED} dos {REQUESTS} pedidos de exemplo",
        f"não responderam melhor que a original em pelo menos {WINS_NEEDED} dos {REQUESTS} pedidos de exemplo",
    ),
    "erro": (
        "não pôde ser comparada até o fim (falha do modelo ou falta de tempo)",
        "não puderam ser comparadas até o fim (falha do modelo ou falta de tempo)",
    ),
    "igual": ("saiu igual à original", "saíram iguais à original"),
}


@dataclass(frozen=True)
class Verdict:
    approved: bool
    score: float
    note: str


class PracticalProof:
    """Compara candidatas com ``original``. Pode ser usada por várias threads ao mesmo tempo.

    ``submit`` agenda uma chamada e devolve o ``Future``; ``time_left(teto)`` diz quantos segundos ela
    ainda pode levar; ``on_call(falhou)`` é avisado de cada chamada ao modelo.
    """

    def __init__(
        self,
        agent: IProvaPratica,
        original: str,
        *,
        submit: Callable[..., Future],
        time_left: Callable[[float], float],
        call_timeout: float,
        extra_rules: str = "",
        on_call: Callable[[bool], None] = lambda failed: None,
        rng: random.Random | None = None,
    ) -> None:
        self._agent = agent
        self._original = original
        self._objective = original
        if extra_rules.strip():
            self._objective += f"\n\nRegras adicionais do usuário:\n{extra_rules.strip()}"
        self._submit = submit
        self._time_left = time_left
        self._call_timeout = call_timeout
        self._on_call = on_call
        self._rng = rng or random.Random()

        self._requests: list[str] = []
        self._reserved: list[str] = []  # ninguém responde a estes antes da prova final
        self._original_answers: dict[str, str] = {}
        self._lock = threading.Lock()
        self._verdicts: dict[str, Verdict] = {}
        self._refused: Counter[str] = Counter()

    def prepare(self) -> bool:
        """Cria os pedidos e responde aos da triagem com a original. Falso se não houver para as duas etapas."""
        found: dict[str, None] = {}
        for _ in range(3):
            try:
                with fresh_answers():
                    new = self._wait(self._submit(self._call, self._agent.gerar_pedidos, self._original, 2 * REQUESTS))
            except Exception:
                continue
            found |= dict.fromkeys(r.strip() for r in new if isinstance(r, str) and r.strip())
            if len(found) >= 2 * REQUESTS:
                break
        else:
            return False
        # Um para cada etapa, alternando: o modelo costuma agrupar os pedidos por tipo.
        requests = list(found)[: 2 * REQUESTS]
        self._requests, self._reserved = requests[::2], requests[1::2]
        for future in [self._submit(self._answer_original, r) for r in self._requests]:
            try:
                self._wait(future)
            except Exception:
                continue  # a comparação tenta de novo
        return True

    def judge(self, candidate: str) -> Verdict:
        """Triagem da candidata. O mesmo texto nunca é comparado de novo: repetir o sorteio daria sorte a ele."""
        key = hash_instruction(candidate)
        with self._lock:
            if key in self._verdicts:
                return self._verdicts[key]
        kind, verdict = self._decide(candidate)
        with self._lock:
            if key in self._verdicts:
                return self._verdicts[key]
            self._verdicts[key] = verdict
            if kind:
                self._refused[kind] += 1
        return verdict

    def confirm(self, finalist: str) -> Verdict:
        """Prova final, uma vez por otimização: pedidos e respostas novos, e cada par julgado nas duas ordens.

        Vence o pedido quem vence nas duas, e aprova só quem vence os 3. Assim, o juiz que prefere sempre
        o mesmo lado nunca aprova, e o que responde ao acaso aprova no máximo 1 em 64. A primeira linha da
        nota completa a frase "nova versão aprovada: ..." ou "a original foi mantida: ..."."""
        try:
            with fresh_answers():
                asked = [
                    (r, self._submit(self._answer, self._original, r), self._submit(self._answer, finalist, r))
                    for r in self._reserved
                ]
                answered = [(r, self._wait(old), self._wait(new)) for r, old, new in asked]
                duels = [
                    self._submit(self._duel, r, old, new, new_is_a)
                    for r, old, new in answered
                    for new_is_a in (True, False)
                ]
                results = [self._wait(duel) for duel in duels]
        except Exception as e:
            why = "não deu tempo de terminar" if isinstance(e, TimeoutError) else "o modelo falhou durante"
            return Verdict(False, 0.0, f"{why} a prova final da melhor versão.\n- {str(e)[:200] or type(e).__name__}")
        pairs = list(zip(results[::2], results[1::2], strict=True))
        wins = sum(first == second == _WIN for (first, _), (second, _) in pairs)
        approved = wins == REQUESTS
        notes = "\n".join(
            f"- Pedido {i}: {first} e {second}. {why} {why_again}"
            for i, ((first, why), (second, why_again)) in enumerate(pairs, 1)
        )
        summary = (
            f"respondeu melhor que a original nos {REQUESTS} pedidos da prova final, nas duas ordens de leitura."
            if approved
            else f"a melhor versão venceu só {wins} de {REQUESTS} pedidos da prova final, e precisava vencer todos."
        )
        return Verdict(approved, wins / REQUESTS, f"{summary}\n{notes}")

    def why_none_won(self, *, minutes: float | None = None, cancelled: bool = False) -> str:
        """Por que nenhuma passou na triagem. ``minutes``: o teto, quando foi ele que encerrou a busca."""
        if cancelled:
            return "a otimização foi cancelada."
        if not self._requests:
            return "não consegui criar os pedidos de exemplo para comparar as versões."
        limit = f"o limite de {minutes:g} minutos acabou; " if minutes else ""
        total = sum(self._refused.values())
        if not total:
            return f"{limit}nenhuma versão nova chegou a ser gerada."
        reasons = "; ".join(f"{n} {_REFUSED[kind][n > 1]}" for kind, n in self._refused.most_common())
        tested = "1 versão nova testada" if total == 1 else f"{total} versões novas testadas"
        return f"{limit}{tested}, nenhuma passou na triagem: {reasons}."

    def _decide(self, candidate: str) -> tuple[str, Verdict]:
        """(motivo da recusa ou "", veredito)."""
        text, original = candidate.strip(), self._original.strip()
        if text == original:
            return "igual", Verdict(False, NEUTRAL_SCORE, "Texto igual ao da skill original.")
        if len(text) > MAX_SIZE_RATIO * len(original):
            limit = MAX_SIZE_RATIO * len(original)
            return "tamanho", Verdict(False, 0.0, f"Recusada: {len(text)} caracteres, e o limite é {limit}.")
        kept = check_preservation(self._original, candidate)
        if not kept.approved:
            translated = any(v.kind == "idioma trocado" for v in kept.violations)
            return "idioma" if translated else "regra", Verdict(False, 0.0, f"Recusada: {kept.reason}")
        return self._compare(candidate)

    def _compare(self, candidate: str) -> tuple[str, Verdict]:
        futures = [self._submit(self._compare_on, candidate, request) for request in self._requests]
        results = []
        for future in futures:
            try:
                results.append(self._wait(future, calls=3))
            except Exception as e:
                results.append((_ERROR, str(e)[:200] or type(e).__name__))
        count = Counter(outcome for outcome, _ in results)
        approved = count[_WIN] >= WINS_NEEDED
        notes = "\n".join(f"- Pedido {i}: {outcome}. {why}" for i, (outcome, why) in enumerate(results, 1))
        verdict = Verdict(
            approved,
            count[_WIN] / REQUESTS,
            f"Triagem: respondeu melhor que a original em {count[_WIN]} de {REQUESTS} pedidos de exemplo.\n{notes}",
        )
        if approved:
            return "", verdict
        # Com erros, só é derrota de verdade se nem os pedidos que falharam dariam a vitória.
        return "erro" if count[_WIN] + count[_ERROR] >= WINS_NEEDED else "prova", verdict

    def _compare_on(self, candidate: str, request: str) -> tuple[str, str]:
        original_answer = self._answer_original(request)
        new_answer = self._answer(candidate, request)
        return self._duel(request, original_answer, new_answer, self._rng.random() < 0.5)

    def _duel(self, request: str, original_answer: str, new_answer: str, new_is_a: bool) -> tuple[str, str]:
        """(quem venceu para a versão nova, motivo do juiz)."""
        if new_answer.strip() == original_answer.strip():
            return _TIE, "As duas respostas são iguais."
        a, b = (new_answer, original_answer) if new_is_a else (original_answer, new_answer)
        result = self._call(self._agent.comparar, self._objective, request, a, b)
        new_side, original_side = ("A", "B") if new_is_a else ("B", "A")
        outcome = {new_side: _WIN, original_side: _LOSS}.get(result.vencedora, _TIE)
        return outcome, f"{result.motivo} (A versão nova era a resposta {new_side}.)"

    def _answer_original(self, request: str) -> str:
        if request not in self._original_answers:
            self._original_answers.setdefault(request, self._answer(self._original, request))
        return self._original_answers[request]

    def _answer(self, skill: str, request: str) -> str:
        answer = self._call(self._agent.executar, skill, request)
        if not answer.strip():
            raise ValueError("o modelo devolveu uma resposta vazia")
        return answer

    def _call(self, function: Callable[..., Any], *args: Any) -> Any:
        if self._time_left(self._call_timeout) <= 0:
            raise TimeoutError("o tempo acabou")
        try:
            result = function(*args)
        except Exception:
            self._on_call(True)
            raise
        self._on_call(False)
        return result

    def _wait(self, future: Future, calls: int = 1) -> Any:
        try:
            return future.result(timeout=self._time_left(calls * self._call_timeout))
        except TimeoutError:
            future.cancel()
            raise TimeoutError("o tempo acabou") from None
