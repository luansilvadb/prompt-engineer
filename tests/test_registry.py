from src.mutation_strategies.registry import StrategyRegistry


def test_seed_registered():
    registry = StrategyRegistry()
    assert 'mutador_cognitivo' in registry.get_all_keys()


def test_seed_prompt_content():
    registry = StrategyRegistry()
    prompt = registry.get_prompt('mutador_cognitivo')
    assert prompt
    assert 'premissas' in prompt.lower()


def test_seed_name():
    registry = StrategyRegistry()
    assert registry.get_name('mutador_cognitivo') == 'Mutador Cognitivo'


def test_seed_idempotent():
    registry = StrategyRegistry()
    from unittest.mock import MagicMock
    registry.save = MagicMock()
    registry._add_seeds()
    registry.save.assert_not_called()


class TestCompositeStrategies:
    def test_static_get_composite_key(self):
        """get_composite_key estático gera chave correta."""
        keys = ['estrat_a', 'estrat_b', 'estrat_c']
        result = StrategyRegistry.get_composite_key(keys)
        assert result == 'composite:estrat_a+estrat_b+estrat_c'

    def test_get_name_for_composite_key_resolves(self):
        """get_name para chave composite: deve resolver dinamicamente."""
        name = StrategyRegistry().get_name('composite:mutador_cognitivo+enriquecimento_exemplos')
        assert name == 'Composição: Mutador Cognitivo + Enriquecimento com Exemplos'

    def test_get_prompt_for_composite_key_resolves(self):
        """get_prompt para chave composite: junta os prompts das partes; uma parte desconhecida não conta."""
        registry = StrategyRegistry()
        prompt = registry.get_prompt('composite:mutador_cognitivo+não_existe+compressao_formalizacao')
        parts = [registry.get_prompt(key) for key in ('mutador_cognitivo', 'compressao_formalizacao')]
        assert all(parts)
        assert prompt == '\n\n--- PRÓXIMA ESTRATÉGIA ---\n\n'.join(parts)
