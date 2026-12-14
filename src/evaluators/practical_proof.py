"""Prova prática: a skill nova resolve melhor o problema do usuário?

Usa duas versões da skill como instrução no mesmo pedido e mostra as respostas a um juiz que não sabe
qual é qual. Empate e erro de chamada não são vitória.

1. Duelo (``judge``): a cada rodada, cada desafiante responde aos ataques feitos contra a campeã e só
   pode tomar o lugar dela se vencer 2 dos 3, cada um nas duas ordens de leitura. Antes de gastar
   chamadas, tamanho e preservação (sem LLM) barram a mais longa que 4 vezes a original, a traduzida e a
   que perdeu uma regra da original.
2. Prova final (``confirm``): só a última campeã, contra a original, em 3 pedidos criados antes da busca
   e que ninguém viu, com cada par de respostas julgado nas duas ordens. Precisa vencer tudo. São muitos
   duelos, então alguém vence por sorte; é esta prova que segura a sorte.
"""

import random
import threading
from collections import Counter
from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, replace
from typing import Any

from src.domain.agent_interfaces import IProvaPratica
from src.evaluators.preservation import check_preservation
from src.experience_store import hash_instruction
from src.utils.fresh_answers import fresh_answers
from src.utils.pause import pause

REQUESTS = 3  # em cada duelo e na prova final
WINS_NEEDED = 2  # no duelo; a prova final exige todos
MAX_SIZE_RATIO = 4
RETRY_PAUSE_S = 5  # antes de repetir as chamadas que falharam na prova final
# Nota de quem empata consigo mesma. Quem vence o duelo tem 2/3 ou 1, sempre acima.
NEUTRAL_SCORE = 0.5

_WIN, _TIE, _LOSS, _ERROR = "venceu", "empatou", "perdeu", "erro"
_REFUSED = {  # motivo da recusa: (uma versão, várias versões)
    "idioma": ("mudou o idioma", "mudaram o idioma"),
    "tamanho": (
        f"passou de {MAX_SIZE_RATIO} vezes o tamanho da original",
        f"passaram de {MAX_SIZE_RATIO} vezes o tamanho da original",
    ),
    "regra": ("perdeu ou contradisse uma regra", "perderam ou contradisseram alguma regra"),
    "prova": (
        f"não respondeu melhor que a original em pelo menos {WINS_NEEDED} dos {REQUESTS} ataques",
        f"não responderam melhor que a original em pelo menos {WINS_NEEDED} dos {REQUESTS} ataques",
    ),
    "erro": (
        "não pôde ser comparada até o fim (falha do modelo ou falta de tempo)",
        "não puderam ser comparadas até o fim (falha do modelo ou falta de tempo)",
    ),
    "igual": ("saiu igual a uma já testada", "saíram iguais a uma já testada"),
}


@dataclass(frozen=True)
class Duel:
    """Um pedido respondido por duas versões. ``missing`` é o que até a melhor das respostas deixou de resolver."""

    request: str
    outcome: str  # da versão nova
    why: str
    missing: str = ""
    new_side: str = ""  # "A" ou "B"; vazio se o juiz não foi chamado

    @property
    def won(self) -> bool:
        return self.outcome == _WIN

    @property
    def note(self) -> str:
        side = f" (A versão nova era a resposta {self.new_side}.)" if self.new_side else ""
        return f"{self.outcome}. {self.why}{side}"

    def weakness(self, *, of_new: bool) -> str:
        """Onde a versão nova, ou a outra, foi mal neste pedido. Vazio se o juiz não apontou nada."""
        if self.outcome == (_LOSS if of_new else _WIN):
            side = self.new_side if of_new else {"A": "B", "B": "A"}[self.new_side]
            problem = f"Perdeu para outra versão: {self.why} (A skill era a resposta {side}.)"
        elif self.missing:
            problem = f"Ainda faltou: {self.missing}"
        else:
            return ""
        return f'No pedido "{self.request[:400]}": {problem}'


@dataclass(frozen=True)
class Verdict:
    approved: bool
    score: float
    note: str
    duels: tuple[Duel, ...] = ()  # os que chegaram ao fim
    barred: bool = False  # recusada pelo próprio texto, antes de responder: dá para corrigir
    undecided: bool = False  # não venceu, mas por falha nas chamadas: poderia ter vencido


class PracticalProof:
    """Compara versões da skill ``original``. Pode ser usada por várias threads ao mesmo tempo.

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
        wish: str = "",
        on_call: Callable[[bool], None] = lambda failed: None,
        rng: random.Random | None = None,
    ) -> None:
        self._agent = agent
        self._original = original
        self._objective = original
        if wish.strip():
            self._objective += f"\n\nPedido do usuário para esta skill (obrigatório):\n{wish.strip()}"
        self._submit = submit
        self._time_left = time_left
        self._call_timeout = call_timeout
        self._on_call = on_call
        self._rng = rng or random.Random()

        self._reserved: list[str] = []  # ninguém responde a estes antes da prova final
        self._original_answers: dict[str, str] = {}  # aos ataques
        self._lock = threading.Lock()
        self._seen = {hash_instruction(original)}
        self._refused: Counter[str] = Counter()

    def prepare(self) -> bool:
        """Cria, só a partir da original, os pedidos da prova final. Falso se não conseguir todos."""
        found: dict[str, None] = {}
        for _ in range(3):
            try:
                with fresh_answers():
                    new = self._wait(self._submit(self._call, self._agent.gerar_pedidos, self._original, REQUESTS))
            except Exception:
                continue
            found |= dict.fromkeys(r.strip() for r in new if isinstance(r, str) and r.strip())
            if len(found) >= REQUESTS:
                self._reserved = list(found)[:REQUESTS]
                return True
        return False

    def face(self, champion: str, attacks: list[str]) -> dict[str, str]:
        """O que a campeã responde a cada ataque. Ficam de fora o reservado para a prova final e o que falhou.

        A original responde aos mesmos: os duelos conferem também se a versão nova não ficou pior que ela."""
        texts = dict.fromkeys(a.strip() for a in attacks if isinstance(a, str))
        unseen = [text for text in texts if text and text not in self._reserved][:REQUESTS]
        skills = dict.fromkeys((self._original, champion))  # uma só, na primeira rodada
        futures = [(attack, [self._submit(self._answer, skill, attack) for skill in skills]) for attack in unseen]
        answers = {}
        for attack, pair in futures:
            try:
                texts = [self._wait(future) for future in pair]
            except Exception:
                continue
            self._original_answers[attack], answers[attack] = texts[0], texts[-1]
        return answers

    def judge(self, candidate: str, champion_answers: dict[str, str]) -> Verdict:
        """O duelo da candidata com a campeã. O mesmo texto nunca volta: repetir o sorteio daria sorte a ele."""
        kind, verdict = self._decide(candidate, champion_answers)
        if kind:
            with self._lock:
                self._refused[kind] += 1
        return verdict

    def confirm(self, finalist: str) -> Verdict:
        """Prova final, uma vez por otimização: pedidos e respostas novos, e cada par julgado nas duas ordens.

        Vence o pedido quem vence nas duas, e aprova só quem vence os 3. Assim, o juiz que prefere sempre
        o mesmo lado nunca aprova, e o que responde ao acaso aprova no máximo 1 em 64. Só a chamada que
        falha é repetida, uma vez: derrota e empate ficam como estão. A primeira linha da nota completa a
        frase "nova versão aprovada: ..." ou "a original foi mantida: ..."."""
        try:
            with fresh_answers():
                skills = (self._original, finalist)
                texts = self._run_all([(self._answer, skill, r) for r in self._reserved for skill in skills])
                answered = zip(self._reserved, texts[::2], texts[1::2], strict=True)
                duels = self._run_all([(self._duel, *each, side) for each in answered for side in (True, False)])
        except Exception as e:
            why = "não deu tempo de terminar" if isinstance(e, TimeoutError) else "o modelo falhou durante"
            return Verdict(False, 0.0, f"{why} a prova final da melhor versão.\n- {str(e)[:200] or type(e).__name__}")
        pairs = list(zip(duels[::2], duels[1::2], strict=True))
        wins = sum(first.won and second.won for first, second in pairs)
        approved = wins == REQUESTS
        notes = "\n".join(
            f"- Pedido {i}, uma ordem: {first.note}\n- Pedido {i}, outra ordem: {second.note}"
            for i, (first, second) in enumerate(pairs, 1)
        )
        summary = (
            f"respondeu melhor que a original nos {REQUESTS} pedidos da prova final, nas duas ordens de leitura."
            if approved
            else f"a melhor versão venceu só {wins} de {REQUESTS} pedidos da prova final, e precisava vencer todos."
        )
        return Verdict(approved, wins / REQUESTS, f"{summary}\n{notes}")

    def why_none_won(self, *, minutes: float | None = None, cancelled: bool = False) -> str:
        """Por que nenhuma tomou o lugar da original. ``minutes``: o teto, quando foi ele que encerrou a busca."""
        if cancelled:
            return "a otimização foi cancelada."
        if not self._reserved:
            return "não consegui criar os pedidos de exemplo para comparar as versões."
        limit = f"o limite de {minutes:g} minutos acabou; " if minutes else ""
        total = sum(self._refused.values())
        if not total:
            return f"{limit}nenhuma versão nova chegou a ser gerada."
        reasons = "; ".join(f"{n} {_REFUSED[kind][n > 1]}" for kind, n in self._refused.most_common())
        tested = "1 versão nova testada" if total == 1 else f"{total} versões novas testadas"
        return f"{limit}{tested}, nenhuma venceu a original nos ataques: {reasons}."

    def _decide(self, candidate: str, champion_answers: dict[str, str]) -> tuple[str, Verdict]:
        """(motivo da recusa ou "", veredito)."""
        if not candidate.strip():
            return "regra", self._barred("o texto veio vazio.")
        key = hash_instruction(candidate)
        with self._lock:
            if key in self._seen:
                return "igual", self._barred("o texto é igual ao de uma versão já testada.")
            self._seen.add(key)
        size, limit = len(candidate.strip()), MAX_SIZE_RATIO * len(self._original.strip())
        if size > limit:
            return "tamanho", self._barred(f"{size} caracteres, e o limite é {limit}.")
        kept = check_preservation(self._original, candidate)
        if not kept.approved:
            translated = any(v.kind == "idioma trocado" for v in kept.violations)
            return "idioma" if translated else "regra", self._barred(kept.reason)
        return self._compare(candidate, champion_answers)

    @staticmethod
    def _barred(why: str) -> Verdict:
        return Verdict(False, 0.0, f"Recusada: {why}", barred=True)

    def _compare(self, candidate: str, champion_answers: dict[str, str]) -> tuple[str, Verdict]:
        futures = [(r, self._submit(self._compare_on, candidate, r, old)) for r, old in champion_answers.items()]
        duels = []
        for request, future in futures:
            try:
                duels.append(self._wait(future, calls=5))  # a resposta e até 4 comparações
            except Exception as e:
                duels.append(Duel(request, _ERROR, str(e)[:200] or type(e).__name__))
        count = Counter(duel.outcome for duel in duels)
        approved = count[_WIN] >= WINS_NEEDED
        notes = "\n".join(f"- Ataque {i}: {duel.note}" for i, duel in enumerate(duels, 1))
        verdict = Verdict(
            approved,
            count[_WIN] / REQUESTS,
            f"Venceu {count[_WIN]} de {len(duels)} ataques.\n{notes}",
            tuple(duel for duel in duels if duel.outcome != _ERROR),
            # Com erros, só é derrota de verdade se nem os pedidos que falharam dariam a vitória.
            undecided=not approved and count[_WIN] + count[_ERROR] >= WINS_NEEDED,
        )
        if approved:
            return "", verdict
        return "erro" if verdict.undecided else "prova", verdict

    def _compare_on(self, candidate: str, request: str, champion_answer: str) -> Duel:
        """Vence quem responde melhor que a campeã nas duas ordens de leitura, sem perder para a original em nenhuma.

        Com uma ordem só, trocar de campeã era quase um sorteio. Sem a original, a busca se afastaria dela: cada
        campeã só um pouco diferente da anterior, e a última, pior."""
        answer = self._answer(candidate, request)
        new_is_a = self._rng.random() < 0.5
        first = self._duel(request, champion_answer, answer, new_is_a)
        if not first.won:
            return first
        second = self._duel(request, champion_answer, answer, not new_is_a)
        if not second.won:
            why = f"Venceu em uma ordem de leitura, mas {second.outcome} na outra: {second.why}"
            return replace(second, outcome=_TIE, why=why)
        original_answer = self._original_answers[request]
        if original_answer == champion_answer:
            return second
        for side in (new_is_a, not new_is_a):
            duel = self._duel(request, original_answer, answer, side)
            if duel.outcome == _LOSS:
                return replace(duel, why=f"Superou a campeã, mas perdeu para a original: {duel.why}")
        return second

    def _duel(self, request: str, old_answer: str, new_answer: str, new_is_a: bool) -> Duel:
        if new_answer.strip() == old_answer.strip():
            return Duel(request, _TIE, "As duas respostas são iguais.")
        a, b = (new_answer, old_answer) if new_is_a else (old_answer, new_answer)
        result = self._call(self._agent.comparar, self._objective, request, a, b)
        new_side, old_side = ("A", "B") if new_is_a else ("B", "A")
        outcome = {new_side: _WIN, old_side: _LOSS}.get(result.vencedora, _TIE)
        return Duel(request, outcome, result.motivo, result.falha, new_side)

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

    def _run_all(self, calls: list[tuple]) -> list:
        """O resultado de cada ``(função, *argumentos)``, todas ao mesmo tempo. As que falham têm mais uma chance."""
        results: dict[int, Any] = {}
        for last_try in (False, True):
            futures = {i: self._submit(*call) for i, call in enumerate(calls) if i not in results}
            for i, future in futures.items():
                try:
                    results[i] = self._wait(future)
                except Exception:
                    if last_try:
                        raise
            if len(results) == len(calls):
                break
            pause(RETRY_PAUSE_S, self._time_left)
        return [results[i] for i in range(len(calls))]

    def _wait(self, future: Future, calls: int = 1) -> Any:
        try:
            return future.result(timeout=self._time_left(calls * self._call_timeout))
        except TimeoutError:
            future.cancel()
            raise TimeoutError("o tempo acabou") from None
