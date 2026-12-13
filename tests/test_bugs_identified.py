from unittest.mock import MagicMock, patch

from src.domain.mcts import MCTSNode
from src.drift.runner import _apply_verification_hints


# =============================================================
# BUG-1: Fallback retorna pai em vez de criar filho identico
# =============================================================
def test_bug1_fallback_returns_leaf_not_useless_child(mock_optimizer_factory):
    """
    BUG-1 CORRIGIDO [optimizer.py L345]: o fallback anterior criava um filho
    com `leaf.instruction + '\\n '`, identico ao pai apos strip(), desperdicando
    1 avaliacao LLM. Apos a correcao, _expand_node retorna o proprio no pai
    quando todas as 3 tentativas de mutacao falham.

    Contrato do fix: `returned_node is parent` (sem filho inutil criado).
    """
    opt = mock_optimizer_factory(skill_original="Instrucao original de teste.")
    opt.agent = MagicMock(side_effect=Exception("LLM indisponivel"))
    opt.agent_cognitivo = MagicMock(side_effect=Exception("LLM indisponivel"))
    opt.mutation_bandit.select = MagicMock(return_value="default")
    opt._strategy_registry.get_prompt = MagicMock(return_value="Prompt")
    opt._strategy_registry.get_name = MagicMock(return_value="default")

    parent = MCTSNode(instruction="Instrucao original de teste.", depth=0)
    filhos_antes = len(parent.children)
    result = opt._expand_node(parent)

    # Novo contrato: retorna o proprio pai sem criar filho inutil
    assert result is parent, (
        "BUG-1 fix: _expand_node deve retornar o no pai quando todas as tentativas "
        "falham. Obtido: %s" % repr(result)
    )
    assert len(parent.children) == filhos_antes, (
        "BUG-1 fix: nenhum filho deve ser criado no fallback. "
        "Filhos antes=%d, depois=%d" % (filhos_antes, len(parent.children))
    )


# =============================================================
# BUG-2 CORRIGIDO: Token count cumulativo entre iteracoes
# =============================================================
def test_bug2_llm_call_count_cumulative_across_iterations(mock_optimizer_factory):
    """BUG-2 CORRIGIDO: _total_llm_calls acumula entre iteracoes."""
    opt = mock_optimizer_factory(skill_original="Skill teste")
    antes = opt._total_llm_calls

    for _ in range(3):
        opt._count_llm_call()
    opt._emit_cost_event(iteration=0)

    for _ in range(2):
        opt._count_llm_call()
    opt._emit_cost_event(iteration=1)

    assert opt._total_llm_calls - antes == 5


# =============================================================
# BUG-5: Safety-net SD-2 ? diagnostico de dados
# =============================================================
def test_bug5_safety_net_silent_when_hints_empty():
    """CONTRACT: hints vazio -> None. Documenta por que SD-2 nao dispara."""
    result = _apply_verification_hints(
        skill_otimizada="Esta skill viola a regra proibida.",
        regras_adicionais="NAO use a palavra proibida.",
        hints=[],
    )
    assert result is None


def test_bug5_safety_net_fires_when_hint_matches():
    """CONTRACT: hint presente -> True."""
    result = _apply_verification_hints(
        skill_otimizada="Esta skill usa a palavra proibida.",
        regras_adicionais="Regra: nao use palavras proibidas.",
        hints=["palavra proibida"],
    )
    assert result is True


def test_bug5_safety_net_returns_none_when_no_match():
    """CONTRACT: hint nao bate -> None."""
    result = _apply_verification_hints(
        skill_otimizada="Esta skill esta limpa e bem escrita.",
        regras_adicionais="Regra: nao use palavras proibidas.",
        hints=["palavra proibida"],
    )
    assert result is None


# =============================================================
# BUG-6 CORRIGIDO: logger em vez de print() em golden.py
# =============================================================
def test_bug6_golden_contamination_uses_logger_not_print():
    """BUG-6 CORRIGIDO: _validate_circular_contamination usa logger.warning(), nao print()."""
    from src.drift.golden import GoldenSet
    from src.drift.models import GoldenProbe, ProbeExpectation

    probe = GoldenProbe(
        id="SD-test",
        skill_original="original",
        skill_otimizada="otimizada",
        regras_adicionais="",
        expected=ProbeExpectation(
            manteve_regras_criticas=True,
            nota_clareza=80.0, nota_formatacao=80.0,
            nota_robustez=80.0, nota_densidade_informacional=80.0,
            nota_acionabilidade=80.0, nota_anti_fragilidade=80.0,
        ),
        expected_rank_band="alto",
        verifier="human",
        category="general",
        generator_model="gpt-4o",
        verification_hints=[],
    )

    gs = GoldenSet.__new__(GoldenSet)
    gs.probes = [probe]
    gs.version = "test"
    gs.curated_at = "2026-01-01"

    with patch("builtins.print") as mock_print, \
         patch.dict("os.environ", {"MODEL_NAME": "gpt-4o"}):
        gs._validate_circular_contamination()
        assert not mock_print.called, (
            "BUG-6: print() chamado %dx. Deve usar logger.warning()." % mock_print.call_count
        )
