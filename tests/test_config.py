import json
import os
from contextlib import contextmanager
from unittest.mock import patch

import dspy
import litellm
import pytest

from src.config import (
    _apply_model_quirks,
    _resolve_api_key,
    _resolve_model_name,
    get_drift_thresholds,
    setup,
)
from src.domain.config import load_mcts_config
from src.infrastructure.dspy_impl import JudgeModule, ask_judge
from src.utils.fresh_answers import fresh_answers


def test_cognitivo_config_defaults(monkeypatch):
    # Sobrescreve com os defaults hardcoded do sistema (evita que .env interfira)
    monkeypatch.setenv('MCTS_COGNITIVO_PRIOR_COUNT', '1')
    monkeypatch.setenv('MCTS_COGNITIVO_PRIOR_MEAN_DELTA', '0.05')
    cfg = load_mcts_config()
    assert cfg.cognitivo_prior_count == 1
    assert cfg.cognitivo_prior_mean_delta == 0.05


def test_cognitivo_config_override(monkeypatch):
    monkeypatch.setenv('MCTS_COGNITIVO_PRIOR_COUNT', '6')
    monkeypatch.setenv('MCTS_COGNITIVO_PRIOR_MEAN_DELTA', '0.1')
    cfg = load_mcts_config()
    assert cfg.cognitivo_prior_count == 6
    assert cfg.cognitivo_prior_mean_delta == 0.1


def test_resolve_api_key_explicit_arg_takes_priority(monkeypatch):
    for var in ('API_KEY', 'NVIDIA_API_KEY', 'OPENAI_API_KEY'):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv('API_KEY', 'env-key')
    assert _resolve_api_key('explicit-key') == 'explicit-key'


def test_resolve_api_key_fallback_chain(monkeypatch):
    for var in ('API_KEY', 'NVIDIA_API_KEY', 'OPENAI_API_KEY'):
        monkeypatch.delenv(var, raising=False)

    monkeypatch.setenv('API_KEY', 'api-key')
    assert _resolve_api_key() == 'api-key'

    monkeypatch.delenv('API_KEY', raising=False)
    monkeypatch.setenv('NVIDIA_API_KEY', 'nv-key')
    assert _resolve_api_key() == 'nv-key'

    monkeypatch.delenv('NVIDIA_API_KEY', raising=False)
    monkeypatch.setenv('OPENAI_API_KEY', 'oai-key')
    assert _resolve_api_key() == 'oai-key'


def test_resolve_api_key_default_when_no_env(monkeypatch):
    for var in ('API_KEY', 'NVIDIA_API_KEY', 'OPENAI_API_KEY'):
        monkeypatch.delenv(var, raising=False)
    assert _resolve_api_key() == 'sk-1234'


def test_resolve_model_name_without_prefix(monkeypatch):
    monkeypatch.delenv('MODEL_NAME', raising=False)
    monkeypatch.delenv('MODEL_PREFIX', raising=False)
    assert _resolve_model_name('gpt-4o') == 'gpt-4o'


def test_resolve_model_name_nvidia_nim_alias(monkeypatch):
    assert _resolve_model_name('gpt-4o', 'nvidia_nim') == 'openai/gpt-4o'


def test_resolve_model_name_zhipu_alias(monkeypatch):
    assert _resolve_model_name('glm-4', 'zhipu') == 'zai/glm-4'


def test_resolve_model_name_generic_prefix_appends_slash(monkeypatch):
    assert _resolve_model_name('claude-3', 'anthropic') == 'anthropic/claude-3'


def test_resolve_model_name_prefix_keeps_existing_trailing_slash(monkeypatch):
    assert _resolve_model_name('claude-3', 'anthropic/') == 'anthropic/claude-3'


def test_resolve_model_name_from_env(monkeypatch):
    monkeypatch.setenv('MODEL_NAME', 'gpt-4o-mini')
    monkeypatch.setenv('MODEL_PREFIX', 'openai')
    assert _resolve_model_name() == 'openai/gpt-4o-mini'


def test_apply_model_quirks_gemma_sets_thinking_kwargs():
    kwargs = {'model': 'gemma-4-xxx'}
    _apply_model_quirks('google/gemma-4-it', kwargs)
    assert kwargs['extra_body'] == {'chat_template_kwargs': {'enable_thinking': True}}
    assert kwargs['max_tokens'] == 16384
    assert kwargs['timeout'] == 120


def test_apply_model_quirks_non_gemma_gets_default_timeout():
    kwargs = {'model': 'gpt-4o'}
    _apply_model_quirks('gpt-4o', kwargs)
    assert 'extra_body' not in kwargs
    assert 'max_tokens' not in kwargs
    assert kwargs['timeout'] == 90


def test_setup_normal_model_configures_dspy(monkeypatch):
    for var in ('API_KEY', 'NVIDIA_API_KEY', 'OPENAI_API_KEY', 'MODEL_NAME', 'MODEL_PREFIX', 'API_BASE'):
        monkeypatch.delenv(var, raising=False)

    with setup_dspy_mocks() as mocks:
        lm = setup(model_name='gpt-4o', model_prefix='', api_key='my-key', api_base='https://api.test')

    mocks['lm_class'].assert_called_once()
    call_kwargs = mocks['lm_class'].call_args.kwargs
    assert call_kwargs['model'] == 'gpt-4o'
    assert call_kwargs['api_key'] == 'my-key'
    assert call_kwargs['api_base'] == 'https://api.test'
    mocks['configure'].assert_called_once_with(lm=lm)
    assert lm._wrapped_lm is mocks['lm_instance']


def test_setup_zhipu_provider_sets_zhipu_env(monkeypatch):
    for var in ('API_KEY', 'NVIDIA_API_KEY', 'OPENAI_API_KEY', 'ZAI_API_KEY', 'ZHIPUAI_API_KEY'):
        monkeypatch.delenv(var, raising=False)

    with setup_dspy_mocks():
        setup(model_name='glm-4', model_prefix='zhipu', api_key='zhipu-key')

    assert os.environ.get('ZAI_API_KEY') == 'zhipu-key'
    assert os.environ.get('ZHIPUAI_API_KEY') == 'zhipu-key'


def test_setup_swallows_runtime_error_from_configure(monkeypatch):
    for var in ('API_KEY', 'NVIDIA_API_KEY', 'OPENAI_API_KEY', 'MODEL_NAME', 'MODEL_PREFIX', 'API_BASE'):
        monkeypatch.delenv(var, raising=False)

    with setup_dspy_mocks(configure_side_effect=RuntimeError("already configured")) as mocks:
        lm = setup(model_name='gpt-4o', model_prefix='', api_key='k')

    assert lm._wrapped_lm is mocks['lm_instance']


def test_drift_thresholds_defaults(monkeypatch):
    for k in (
        'DRIFT_SPEARMAN_FLOOR', 'DRIFT_SPEARMAN_REGRESSION_MARGIN',
        'DRIFT_OFFSET_ALARM', 'DRIFT_OFFSET_REGRESSION_MARGIN',
        'DRIFT_VARIANCE_LOW_CONFIDENCE', 'DRIFT_REPETITIONS',
    ):
        monkeypatch.delenv(k, raising=False)
    cfg = get_drift_thresholds()
    assert cfg['spearman_floor'] == 0.8
    assert cfg['spearman_regression_margin'] == 0.05
    assert cfg['offset_alarm'] == 10.0
    assert cfg['offset_regression_margin'] == 3.0
    assert cfg['variance_low_confidence'] == 8.0
    assert cfg['repetitions'] == 3


def test_drift_thresholds_override(monkeypatch):
    monkeypatch.setenv('DRIFT_SPEARMAN_FLOOR', '0.9')
    monkeypatch.setenv('DRIFT_OFFSET_ALARM', '15.0')
    monkeypatch.setenv('DRIFT_REPETITIONS', '5')
    cfg = get_drift_thresholds()
    assert cfg['spearman_floor'] == 0.9
    assert cfg['offset_alarm'] == 15.0
    assert cfg['repetitions'] == 5


TEXTO_COM_ACENTOS = 'Não altere citações — nem “aspas” 你好 ✅'


@pytest.mark.parametrize('prefixo', ['openai', 'zhipu'])
@pytest.mark.parametrize('adapter', [None, dspy.JSONAdapter()], ids=['chat', 'json'])
def test_setup_real_mantem_acentos_no_pedido_e_troca_hifen_na_resposta(monkeypatch, provedor_local, adapter, prefixo):
    """A troca do hífen depende de como o DSPy chama o litellm; por isso requirements.txt limita a versão."""
    endereco, pedidos = provedor_local
    monkeypatch.setenv('LITELLM_LOG', 'ERROR')
    for chave in ('ZAI_API_KEY', 'ZHIPUAI_API_KEY'):
        monkeypatch.setenv(chave, '')  # setup() grava as duas: desfaz no fim
    monkeypatch.setattr(litellm, 'drop_params', litellm.drop_params)
    monkeypatch.setattr('src.config.dspy.configure', lambda **_: None)
    lm = setup(model_name='juiz-simulado', model_prefix=prefixo, api_base=endereco, api_key='x')

    with dspy.context(lm=lm, adapter=adapter), fresh_answers():
        resultado = ask_judge(
            JudgeModule(), skill_original=TEXTO_COM_ACENTOS, skill_otimizada='Olá', regras_adicionais='Só isso.'
        )

    assert resultado.nota_anti_fragilidade == 80.0
    assert pedidos
    assert all(TEXTO_COM_ACENTOS in json.dumps(json.loads(p), ensure_ascii=False).replace('\\"', '"') for p in pedidos)


@contextmanager
def setup_dspy_mocks(configure_side_effect=None):
    """Isola setup() de efeitos colaterais reais do DSPy e litellm."""
    lm_instance = dspy.LM('gpt-4o')  # de verdade: o setup() lê os atributos dele
    with patch('src.config.dspy.LM', return_value=lm_instance) as lm_class, \
         patch('src.config.dspy.configure', side_effect=configure_side_effect) as configure:
        yield {
            'lm_class': lm_class,
            'lm_instance': lm_instance,
            'configure': configure,
        }


# ── SubTask 6.5: MCTSConfig rejeitando valores inválidos ──────────────────────

import pytest

from src.domain.config import MCTSConfig


class TestMCTSConfigValidation:
    """Testes de validação para os novos campos do MCTSConfig."""

    def test_config_rejects_invalid_composition_max_strategies(self):
        """composition_max_strategies < 2 deve levantar ValueError."""
        with pytest.raises(ValueError, match="composition_max_strategies must be at least 2"):
            MCTSConfig(composition_max_strategies=1)

    def test_config_rejects_invalid_composition_max_strategies_zero(self):
        """composition_max_strategies = 0 deve levantar ValueError."""
        with pytest.raises(ValueError, match="composition_max_strategies must be at least 2"):
            MCTSConfig(composition_max_strategies=0)

    def test_config_rejects_invalid_composition_probability_negative(self):
        """composition_probability < 0 deve levantar ValueError."""
        with pytest.raises(ValueError, match="composition_probability must be in"):
            MCTSConfig(composition_probability=-0.1)

    def test_config_rejects_invalid_composition_probability_over_one(self):
        """composition_probability > 1 deve levantar ValueError."""
        with pytest.raises(ValueError, match="composition_probability must be in"):
            MCTSConfig(composition_probability=1.5)

    def test_config_accepts_valid_boundary_values(self):
        """Valores válidos nos limites devem ser aceitos."""
        cfg = MCTSConfig(composition_max_strategies=2, composition_probability=0.0)
        assert cfg.composition_max_strategies == 2
        assert cfg.composition_probability == 0.0

        # Testa defaults
        cfg2 = MCTSConfig()
        assert cfg2.composition_max_strategies == 3
        assert cfg2.composition_probability == 0.3
