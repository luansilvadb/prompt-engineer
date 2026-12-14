from unittest.mock import patch

from src.infrastructure.container import Container


@patch('src.infrastructure.container.check_compiled_judge')
def test_container_initialization(mock_check_compiled_judge):
    container = Container()

    mock_check_compiled_judge.assert_called_once()

    assert container.get_experience_store() is container.get_experience_store()
    parts = container.optimizer_parts()
    assert set(parts) == {'config', 'evolucao', 'prova_pratica', 'experience_store'}
    assert None not in parts.values()
    assert container.optimizer_parts()['experience_store'] is parts['experience_store']  # o histórico é um só
