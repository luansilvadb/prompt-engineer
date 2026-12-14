import pytest

from src.signatures import SCORE_WEIGHTS, Avaliacao, calcular_composite


class _NotaHolder:
    """Objeto simples expondo apenas os atributos nota_* p/ calcular_composite."""
    def __init__(self, value):
        for f, _ in SCORE_WEIGHTS:
            setattr(self, f, value)


# --- calcular_composite -----------------------------------------------------


def test_score_weights_total_and_relative_robustness():
    # Robustez e acionabilidade são as dimensões mais pesadas (mais críticas).
    # Ajuste manual provisorio (Fase 4 — DESIGN.md §7.7):
    #   densidade_informacional 1.0→1.4, acionabilidade 1.3→1.4
    weights = dict(SCORE_WEIGHTS)
    assert weights['nota_robustez'] == 1.2
    assert weights['nota_acionabilidade'] == 1.4
    assert weights['nota_densidade_informacional'] == 1.4
    # Total: 1.0 + 0.8 + 1.2 + 1.4 + 1.4 + 1.2 = 7.0
    assert sum(w for _, w in SCORE_WEIGHTS) == pytest.approx(7.0)


def test_calcular_composite_all_max_is_one():
    assert calcular_composite(_NotaHolder(100.0)) == pytest.approx(1.0)


def test_calcular_composite_all_zero_is_zero():
    assert calcular_composite(_NotaHolder(0.0)) == pytest.approx(0.0)


def test_calcular_composite_clamps_above_hundred():
    # Notas >100 são clampadas a 100 — nunca extrapolam o teto.
    assert calcular_composite(_NotaHolder(150.0)) == pytest.approx(1.0)


def test_calcular_composite_clamps_below_zero():
    # Notas negativas são clampadas a 0.
    assert calcular_composite(_NotaHolder(-25.0)) == pytest.approx(0.0)


def test_calcular_composite_uniform_note_equals_note_over_hundred():
    # Notas uniformes: composite = nota/100 (independente dos pesos).
    assert calcular_composite(_NotaHolder(80.0)) == pytest.approx(0.8)
    assert calcular_composite(_NotaHolder(40.0)) == pytest.approx(0.4)


def test_calcular_composite_weights_higher_dimension_more():
    # Mesma média aritmética, mas concentrada na dimensão mais pesada
    # (acionabilidade) → composite maior. Prova que os pesos agem.
    heavy = _NotaHolder(0.0)
    setattr(heavy, 'nota_acionabilidade', 100.0)  # peso 1.3
    light = _NotaHolder(0.0)
    setattr(light, 'nota_clareza', 100.0)  # peso 1.0
    assert calcular_composite(heavy) > calcular_composite(light)


def test_calcular_composite_missing_attribute_defaults_to_zero():
    # getattr(notas, field, 0.0) — atributo ausente vira 0, não AttributeError.
    class Partial:
        nota_clareza = 100.0
    # Demais dimensões ausentes → tratadas como 0.
    score = calcular_composite(Partial())
    assert 0.0 < score < 1.0


# --- Avaliacao note validation (judge output contract) ---------------------


def _av_kwargs(**overrides):
    """Defaults válidos p/ Avaliacao; sobrescreve apenas o campo sob teste."""
    base = dict(
        manteve_regras_criticas=True,
        nota_clareza=80, nota_formatacao=80, nota_robustez=80,
        nota_densidade_informacional=80, nota_acionabilidade=80,
        nota_anti_fragilidade=80, feedback_detalhado="f",
    )
    base.update(overrides)
    return base


def test_avaliacao_coerces_integer_note_to_float():
    av = Avaliacao(**_av_kwargs(nota_clareza=80))
    assert av.nota_clareza == 80.0
    assert isinstance(av.nota_clareza, float)



def test_avaliacao_rejects_note_above_hundred():
    with pytest.raises(ValueError, match="entre 0 e 100"):
        Avaliacao(**_av_kwargs(nota_clareza=150))


def test_avaliacao_rejects_negative_note():
    with pytest.raises(ValueError, match="entre 0 e 100"):
        Avaliacao(**_av_kwargs(nota_clareza=-1))


def test_avaliacao_validates_all_six_dimensions():
    # Cada uma das 6 dimensões é validada independentemente.
    dims = ['nota_clareza', 'nota_formatacao', 'nota_robustez',
            'nota_densidade_informacional', 'nota_acionabilidade',
            'nota_anti_fragilidade']
    for d in dims:
        with pytest.raises(ValueError):
            Avaliacao(**_av_kwargs(**{d: 999}))
