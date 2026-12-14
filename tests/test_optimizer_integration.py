from unittest.mock import MagicMock

import pytest

from src.domain.mcts import MCTSNode

SKILL = (
    "Você responde dúvidas de clientes sobre a fatura. Responda em português, com no máximo três frases, "
    "e cite sempre a fonte."
)
COGNITIVE = MagicMock(
    nova_instrucao=(
        "## Raciocínio\nVocê responde dúvidas de clientes sobre a fatura.\n## Regras\nResponda em português, "
        "com no máximo três frases, e cite sempre a fonte.\n## Conclusão\nSeja breve."
    ),
    critica="Precisa de mais estrutura lógica.",
    raciocinio_estruturado=(
        "Premissas: The feedback shows gaps.\nDeducoes: Structure must change.\nConclusao: Rewrite with logic."
    ),
)


@pytest.fixture
def opt(mock_optimizer_factory, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("src.optimizer.time.sleep", lambda seconds: None)
    opt = mock_optimizer_factory(skill_original=SKILL)
    opt.mutation_bandit.select = MagicMock(return_value='mutador_cognitivo')
    opt.agent_cognitivo.return_value = COGNITIVE
    return opt


def test_cognitivo_routing_uses_agent_cognitivo(opt):
    child = opt._expand_node(MCTSNode(SKILL))
    assert opt.agent_cognitivo.called
    assert not opt.agent.called
    assert child.mutation_strategy == 'mutador_cognitivo'


def test_non_cognitivo_routing_uses_agent(opt):
    opt.mutation_bandit.select.return_value = 'compressao_formalizacao'
    opt.agent.return_value = MagicMock(
        nova_instrucao="Responda dúvidas de clientes sobre a fatura em português, em até três frases, citando a fonte.",
        critica="Dá para encurtar.",
    )
    child = opt._expand_node(MCTSNode(SKILL))
    assert opt.agent.called
    assert not opt.agent_cognitivo.called
    assert child.mutation_strategy == 'compressao_formalizacao'


def test_cognitivo_routing_soft_validation(opt):
    """Raciocínio fora do formato vira aviso, não exceção."""
    opt.agent_cognitivo.return_value = MagicMock(
        raciocinio_estruturado="invalid missing labels", nova_instrucao="short", critica="Needs work."
    )
    opt._expand_node(MCTSNode(SKILL))
    errors = [args[0] for args, _ in opt._emitter.emit_error.call_args_list]
    assert any('raciocinio_estruturado invalido' in line for line in errors)


def test_cognitivo_integration_child_strategy(opt):
    root = MCTSNode(SKILL)
    should_break, reward = opt._run_mcts_iteration(root)
    assert not should_break
    assert reward > 0.0
    assert [child.mutation_strategy for child in root.children] == ['mutador_cognitivo']
