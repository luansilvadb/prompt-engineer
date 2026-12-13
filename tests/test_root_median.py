"""root_median_samples > 1: cada amostra é uma chamada nova ao juiz, não a nota em cache."""

import json
import threading
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch

import dspy
import pytest

from src.domain.mcts import MCTSNode
from src.infrastructure.dspy_impl import DSPyAvaliadorModoB, NormalizingLM
from src.signatures import AvaliacaoModoB

SKILL = "Revise o texto do usuário. Nunca altere citações. Responda em português."


class JuizSimulado:
    """Juiz que dá uma nota diferente a cada chamada."""

    def __init__(self, notas):
        self.notas = list(notas)
        self.chamadas = 0

    def __call__(self, **_):
        nota = self.notas[self.chamadas]
        self.chamadas += 1
        return AvaliacaoModoB(
            manteve_regras_criticas=True,
            nota_clareza=nota,
            nota_formatacao=nota,
            nota_robustez=nota,
            nota_densidade_informacional=nota,
            nota_acionabilidade=nota,
            nota_anti_fragilidade=nota,
            feedback_detalhado=f"nota {nota}",
            defeitos_encontrados=[],
        )


@pytest.fixture
def optimizer_com_juiz(mock_optimizer_factory):
    def _create(notas, amostras=3):
        opt = mock_optimizer_factory(skill_original=SKILL, avaliador_modo_b=JuizSimulado(notas))
        opt.config = replace(opt.config, root_median_samples=amostras)
        return opt

    return _create


def test_raiz_com_tres_amostras_faz_tres_chamadas_e_usa_a_mediana(optimizer_com_juiz):
    opt = optimizer_com_juiz([90.0, 50.0, 70.0])
    root = MCTSNode(SKILL)

    opt._evaluate_root(root, opt.config.root_median_samples)

    assert opt.avaliador_modo_b.chamadas == 3
    assert "nota 70" in root.feedback  # feedback da amostra mediana, não de outra
    assert root.raw_reward == opt.simulation(SKILL)[0]  # a mediana passa a ser a nota em cache
    assert opt.avaliador_modo_b.chamadas == 3


def test_melhor_no_e_reavaliado_e_a_guarda_usa_a_mediana(optimizer_com_juiz):
    """Nota alta de sorte na busca; a mediana das reavaliações é pior que a raiz."""
    opt = optimizer_com_juiz([40.0, 95.0, 30.0])
    root, child = MCTSNode(SKILL), MCTSNode(SKILL + " Aponte cada correção.")
    root.raw_reward, child.raw_reward = 0.7, 0.95

    with patch.object(opt, "_select_and_log_best_node", return_value=(child, 0.7)):
        assert opt._format_best_node(root) == root.instruction

    assert opt.avaliador_modo_b.chamadas == 3


def test_cancelamento_antes_da_primeira_amostra_nao_quebra(optimizer_com_juiz):
    opt = optimizer_com_juiz([])
    opt._emitter.is_cancelled.return_value = True
    root = MCTSNode(SKILL)

    opt._evaluate_root(root, 3)

    assert root.raw_reward == 0.0


NOTAS = ["clareza", "formatacao", "robustez", "densidade_informacional", "acionabilidade", "anti_fragilidade"]


@pytest.fixture
def provedor_local(monkeypatch):
    """Servidor local no lugar do provedor de LLM: guarda cada pedido e nada sai da máquina."""
    pedidos = []

    class Provedor(BaseHTTPRequestHandler):
        def do_POST(self):
            pedidos.append(self.rfile.read(int(self.headers["Content-Length"])))
            campos = {"plan": "ok", "reasoning": "ok", "manteve_regras_criticas": True, "defeitos_encontrados": []}
            campos |= {f"nota_{nome}": 80.0 for nome in NOTAS} | {"feedback_detalhado": f"pedido {len(pedidos)}"}
            texto = json.dumps(campos)
            uso = {"input_tokens": 1, "output_tokens": 1, "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}
            resposta = {"id": "1", "model": "juiz", "created": 1, "usage": uso}
            if self.path.endswith("/responses"):  # o DSPy escolhe a API conforme a versão
                conteudo = {"type": "output_text", "text": texto, "annotations": []}
                mensagem = {"id": "m", "type": "message", "role": "assistant", "status": "completed"}
                resposta |= {"object": "response", "status": "completed", "output": [mensagem | {"content": [conteudo]}]}
            else:
                mensagem = {"role": "assistant", "content": texto}
                resposta |= {
                    "object": "chat.completion",
                    "choices": [{"index": 0, "message": mensagem, "finish_reason": "stop"}],
                }
            corpo = json.dumps(resposta).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(corpo)))
            self.end_headers()
            self.wfile.write(corpo)

        def log_message(self, *_):
            pass

    for nome in ("HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.setenv(nome, "http://127.0.0.1:9")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    servidor = HTTPServer(("127.0.0.1", 0), Provedor)
    threading.Thread(target=servidor.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{servidor.server_port}/v1", pedidos
    servidor.shutdown()
    servidor.server_close()


def test_tres_amostras_chegam_ao_provedor_apesar_do_cache_do_dspy(mock_optimizer_factory, provedor_local):
    """Os três prompts são idênticos: sem ``fresh_answers`` o cache do DSPy responderia dois deles."""
    endereco, pedidos = provedor_local
    lm = NormalizingLM(dspy.LM("openai/juiz-simulado", api_key="x", api_base=endereco, temperature=0.0))
    opt = mock_optimizer_factory(skill_original=SKILL, avaliador_modo_b=DSPyAvaliadorModoB())
    root = MCTSNode(SKILL)

    with dspy.context(lm=lm, adapter=dspy.JSONAdapter()):
        opt._evaluate_root(root, 3)

    assert len(pedidos) == 3
    assert "pedido" in root.feedback
    assert root.raw_reward > 0
