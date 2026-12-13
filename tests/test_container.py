from unittest.mock import patch

from src.infrastructure.container import Container


@patch('src.infrastructure.container.check_compiled_judge')
def test_container_initialization(mock_check_compiled_judge):
    container = Container()

    mock_check_compiled_judge.assert_called_once()

    assert container.get_experience_store() is container.get_experience_store()
    parts = container.optimizer_parts()
    assert set(parts) == {
        'config', 'strategy_discoverer', 'agent', 'agent_cognitivo', 'prova_pratica', 'experience_store', 'bandit',
        'strategy_registry',
    }
    assert None not in parts.values()
    # Cada otimização tem o bandit e as estratégias dela; o histórico é um só.
    other = container.optimizer_parts()
    assert other['bandit'] is not parts['bandit']
    assert other['strategy_registry'] is not parts['strategy_registry']
    assert other['experience_store'] is parts['experience_store']
