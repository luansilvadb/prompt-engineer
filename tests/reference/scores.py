"""Contas de nota: a composição das seis dimensões e o crédito pela melhoria."""

from itertools import product

NAMES = ("clareza", "formatacao", "robustez", "densidade_informacional", "acionabilidade", "anti_fragilidade")
GRADES = [(80,) * 6, (0,) * 6, (100,) * 6, (90, 10, 55.5, 70, 33, 99), (1, 2, 3, 4, 5, 6), ("75", 60, 60, 60, 60, 60)]
BAD_GRADES = [(101, 1, 1, 1, 1, 1), (-1, 1, 1, 1, 1, 1), ("alta", 1, 1, 1, 1, 1), (None, 1, 1, 1, 1, 1)]
REWARDS = [0.0, 0.2, 0.333, 0.5, 2 / 3, 0.9, 1.0]


def _grade(values):
    from src.signatures import AvaliacaoModoB

    grades = {f"nota_{name}": value for name, value in zip(NAMES, values, strict=True)}
    return AvaliacaoModoB(manteve_regras_criticas=True, **grades, feedback_detalhado="Feedback.", defeitos_encontrados=[])


def _try(call):
    try:
        return call()
    except Exception as error:
        return [type(error).__name__, str(error)]


def current():
    """O que a busca, o histórico e a vigia do juiz usam."""
    from src.signatures import calcular_composite, calcular_delta_reward

    composite = [_try(lambda g=g: calcular_composite(_grade(g))) for g in GRADES + BAD_GRADES]
    delta = [calcular_delta_reward(new, old) for new, old in product(REWARDS, REWARDS)]
    return {"composta": composite, "melhoria": delta}
