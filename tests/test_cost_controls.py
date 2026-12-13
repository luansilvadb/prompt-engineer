"""Testes para controle de custo e tempo (spec add-cost-controls)."""
import itertools
import json
from unittest.mock import MagicMock

import pytest

from src.domain.config import MCTSConfig, load_mcts_config
from src.domain.mcts import MCTSNode
from src.evaluators.practical_proof import Verdict
from src.mutation_strategies.bandit import MutationBandit

# ── Task 1 / SubTask 8.6: Config parameters ────────────────────────────────

class TestConfigNewParams:
    def test_default_values(self):
        c = MCTSConfig()
        assert c.iteration_timeout_s == 300
        assert c.iteration_llm_call_limit == 50
        assert c.composite_timeout_s == 45

    def test_override_via_env(self, monkeypatch):
        monkeypatch.setenv('MCTS_ITERATION_TIMEOUT_S', '120')
        monkeypatch.setenv('MCTS_ITERATION_LLM_CALL_LIMIT', '30')
        monkeypatch.setenv('MCTS_COMPOSITE_TIMEOUT_S', '25')
        cfg = load_mcts_config()
        assert cfg.iteration_timeout_s == 120
        assert cfg.iteration_llm_call_limit == 30
        assert cfg.composite_timeout_s == 25

    @pytest.mark.parametrize(
        ("field", "minimum"),
        [("iteration_timeout_s", 30), ("iteration_llm_call_limit", 10), ("composite_timeout_s", 20)],
    )
    def test_validation_minimum(self, field, minimum):
        with pytest.raises(ValueError, match=field):
            MCTSConfig(**{field: minimum - 1})
        MCTSConfig(**{field: minimum})  # ok


# ── Task 5 / SubTask 8.3: Bandit cost tracking ─────────────────────────────

class TestBanditCostTracking:
    def test_record_cost_success(self):
        mb = MutationBandit()
        mb.record_cost('mutador_cognitivo', 10, 20000, success=True)
        assert mb._total_llm_calls['mutador_cognitivo'] == 10
        assert mb._estimated_tokens['mutador_cognitivo'] == 20000
        assert mb._successful_expansions['mutador_cognitivo'] == 1

    def test_record_cost_failure(self):
        mb = MutationBandit()
        mb.record_cost('test_strat', 5, 10000, success=False)
        assert mb._total_llm_calls['test_strat'] == 5
        assert mb._successful_expansions['test_strat'] == 0  # unchanged

    def test_record_cost_accumulates(self):
        mb = MutationBandit()
        mb.record_cost('s', 3, 6000, True)
        mb.record_cost('s', 7, 14000, True)
        mb.record_cost('s', 2, 4000, False)
        assert mb._total_llm_calls['s'] == 12
        assert mb._successful_expansions['s'] == 2

    def test_get_stats_includes_cost_fields(self):
        mb = MutationBandit()
        mb.record_cost('s', 10, 20000, True)
        stats = mb.get_stats()
        assert stats['s'].total_llm_calls == 10
        assert stats['s'].estimated_tokens == 20000
        assert stats['s'].successful_expansions == 1

    def test_ucb_cost_penalty_when_above_median(self):
        """Estratégia com custo elevado recebe penalidade no score UCB."""
        mb = MutationBandit()
        # Estratégia barata: 1 chamada por aprovação
        mb.record_cost('cheap', 1, 2000, True)
        mb.update('cheap', 0.5)
        # Estratégia cara: 20 chamadas por aprovação (>> 1.5x mediana)
        mb.record_cost('expensive', 20, 40000, True)
        mb.update('expensive', 0.5)

        total_pulls = sum(mb._counts.values())
        score_cheap = mb._ucb_score('cheap', total_pulls)
        score_expensive = mb._ucb_score('expensive', total_pulls)
        # A estratégia cara deve ter score menor devido à penalidade
        assert score_expensive < score_cheap, \
            f"expensive={score_expensive} should be < cheap={score_cheap}"

    def test_no_penalty_without_successful_expansions(self):
        """Estratégias sem expansões bem-sucedidas não são penalizadas."""
        mb = MutationBandit()
        mb.update('no_success', 0.5)  # tem reward mas 0 successful_expansions
        mb.record_cost('no_success', 100, 200000, success=False)

        total_pulls = sum(mb._counts.values())
        score = mb._ucb_score('no_success', total_pulls)
        # Deve ser um valor finito (não penalizado)
        assert score > 0, f"Score should be positive, got {score}"

    def test_force_composition_returns_list(self):
        mb = MutationBandit()
        # Primeiro puxa para ter dados UCB
        mb.update('mutador_cognitivo', 0.5)
        comp = mb.force_composition(2)
        assert isinstance(comp, list)
        assert len(comp) == 2

    def test_force_composition_with_few_strategies(self):
        mb = MutationBandit()
        # Apenas mutador_cognitivo disponível inicialmente
        comp = mb.force_composition(3)
        # Deve retornar lista com estratégias disponíveis
        assert isinstance(comp, list)
        assert len(comp) >= 1


# ── Task 6 / SubTask 8.4: Checkpoint ────────────────────────────────────────

class TestCheckpoint:
    def _commit(self, opt, root, text, score):
        child = MCTSNode(text, parent=root, mutation_strategy='mutador_cognitivo', depth=1)
        child.gate_ab_score = child.gate_post_eval_score = score
        opt._commit_proven(child)

    def test_only_a_better_score_replaces_the_checkpoint(self, mock_optimizer_factory, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        opt = mock_optimizer_factory()
        root = MCTSNode('Test')

        self._commit(opt, root, 'melhor', 1.0)
        self._commit(opt, root, 'pior', 2 / 3)

        saved = json.loads((tmp_path / f'outputs/strategies/checkpoint_{opt.job_id}.json').read_text('utf-8'))
        assert saved['instruction'] == 'melhor'
        assert saved['score'] == 1.0
        assert saved['strategy'] == 'mutador_cognitivo'
        assert saved['depth'] == 1
        assert 'timestamp' in saved
        assert 'iteration' in saved


# ── SubTask 8.2: Abordagem gradativa ────────────────────────────────────────

class TestGradativeApproach:
    SKILL = 'Resuma o texto em três frases.'

    def _expand(self, opt, first_choice):
        """Nenhuma versão passa; devolve quantos eixos teve cada composição forçada."""
        opt._proof.judge = lambda text: Verdict(False, 0.0, 'Recusada.')
        opt.mutation_bandit.select = MagicMock(return_value=first_choice)
        opt.mutation_bandit.force_composition = MagicMock(
            side_effect=lambda n: ['compressao_formalizacao', 'variacao_tom', 'reestruturacao_formato'][:n]
        )
        answers = (f'Resuma o texto em três frases curtas ({i}).' for i in itertools.count())
        opt.agent.side_effect = lambda **_: MagicMock(nova_instrucao=next(answers), critica='c')
        assert opt._expand_node(leaf := MCTSNode(self.SKILL)) is leaf
        return [call.args[0] for call in opt.mutation_bandit.force_composition.call_args_list]

    def test_isolated_rejected_then_two_then_three_axes(self, mock_optimizer_factory, monkeypatch):
        monkeypatch.setattr('src.optimizer.time.sleep', lambda seconds: None)
        opt = mock_optimizer_factory(skill_original=self.SKILL)
        assert self._expand(opt, 'enriquecimento_exemplos') == [2, 3]

    def test_natural_composition_is_not_replaced(self, mock_optimizer_factory, monkeypatch):
        """Se o bandit já escolheu uma composição de 2 na 1ª tentativa, a 2ª não é forçada."""
        monkeypatch.setattr('src.optimizer.time.sleep', lambda seconds: None)
        opt = mock_optimizer_factory(skill_original=self.SKILL)
        assert self._expand(opt, ['enriquecimento_exemplos', 'variacao_tom']) == []
