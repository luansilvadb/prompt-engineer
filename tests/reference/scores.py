"""Contas de nota: a composição das seis dimensões."""

NAMES = ("clareza", "formatacao", "robustez", "densidade_informacional", "acionabilidade", "anti_fragilidade")
GRADES = [(80,) * 6, (0,) * 6, (100,) * 6, (90, 10, 55.5, 70, 33, 99), (1, 2, 3, 4, 5, 6), ("75", 60, 60, 60, 60, 60)]
BAD_GRADES = [(101, 1, 1, 1, 1, 1), (-1, 1, 1, 1, 1, 1), ("alta", 1, 1, 1, 1, 1), (None, 1, 1, 1, 1, 1)]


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
    """O que a vigia do juiz usa."""
    from src.signatures import calcular_composite

    return {"composta": [_try(lambda g=g: calcular_composite(_grade(g))) for g in GRADES + BAD_GRADES]}
