import functools
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import ModuleType
from unittest.mock import MagicMock, patch

import fastapi.testclient
import pytest

from src.domain.agent_interfaces import VereditoComparacao

try:
    import sentence_transformers
except ImportError:
    sentence_transformers = ModuleType('sentence_transformers')
    sys.modules['sentence_transformers'] = sentence_transformers
    sentence_transformers.SentenceTransformer = MagicMock()

# O app só atende o endereço da própria tela; o padrão do TestClient é "testserver".
fastapi.testclient.TestClient = functools.partial(fastapi.testclient.TestClient, base_url="http://127.0.0.1")

@pytest.fixture(autouse=True)
def clear_semantic_cache():
    import src.evaluators.semantic as sem
    from src.evaluators import check_preservation
    sem._embedder = None
    sem._embedder_failed = False
    sem._vectors.clear()
    check_preservation.cache_clear()
    yield
    sem._embedder = None
    sem._embedder_failed = False
    sem._vectors.clear()
    check_preservation.cache_clear()


@pytest.fixture
def mock_heavy_evaluators():
    """Vetores falsos no lugar do modelo de embeddings: só frases iguais se parecem."""
    import torch

    def mock_encode(text, convert_to_tensor=True):
        if isinstance(text, list):
            return torch.stack([mock_encode(item) for item in text])
        vec = torch.zeros(384)
        vec[abs(hash(text)) % 384] = 1.0
        return vec

    with patch('src.evaluators.semantic.SentenceTransformer') as model:
        model.return_value.encode.side_effect = mock_encode
        yield model


class FakeProof:
    """Prova prática sem LLM: em todo pedido, vence a resposta da versão nova ou, sem ``new_wins``, a da original."""

    def __init__(self, original, new_wins=True):
        self.original = original
        self.new_wins = new_wins

    def gerar_pedidos(self, skill, quantidade):
        return [f"pedido {i}" for i in range(quantidade)]

    def executar(self, skill, pedido):
        return f"{'original' if skill == self.original else 'nova'}: {pedido}"

    def comparar(self, objetivo, pedido, resposta_a, resposta_b):
        return VereditoComparacao("A" if resposta_a.startswith("nova") == self.new_wins else "B", "motivo do juiz")


@pytest.fixture
def mock_optimizer_factory(mock_heavy_evaluators):
    """Cria um ``Optimizer`` com todas as dependências falsas. A prova já tem os pedidos e aprova qualquer versão."""
    from src.domain.config import MCTSConfig
    from src.experience_store import SqliteExperienceStore
    from src.mutation_strategies.bandit import MutationBandit
    from src.mutation_strategies.registry import StrategyRegistry
    from src.optimizer import Optimizer

    def _create_optimizer(skill_original: str = "Test", **overrides):
        emitter = MagicMock()
        emitter.is_cancelled.return_value = False
        parts = {
            'config': MCTSConfig(
                max_iterations=100,
                progressive_alpha=1.0,
                progressive_c=10.0,
                value_threshold=0.3,
                cognitivo_prior_count=2,
            ),
            'emitter': emitter,
            'strategy_discoverer': MagicMock(),
            'agent': MagicMock(),
            'agent_cognitivo': MagicMock(),
            'prova_pratica': FakeProof(skill_original),
            'experience_store': SqliteExperienceStore(db_path=":memory:"),
            'bandit': MutationBandit(),
            'strategy_registry': StrategyRegistry(),
        }
        opt = Optimizer(skill_original=skill_original, **parts | overrides)
        assert opt._proof.prepare()
        return opt

    return _create_optimizer


NOTAS = ["clareza", "formatacao", "robustez", "densidade-informacional", "acionabilidade", "anti-fragilidade"]


@pytest.fixture
def provedor_local(monkeypatch):
    """Servidor local no lugar do provedor de LLM: guarda cada pedido e nada sai da máquina."""
    pedidos = []

    class Provedor(BaseHTTPRequestHandler):
        def do_POST(self):
            pedidos.append(self.rfile.read(int(self.headers["Content-Length"])))
            campos = {"plan": "ok", "reasoning": "ok", "manteve_regras_criticas": True, "defeitos_encontrados": []}
            # Alguns modelos devolvem as chaves com hífen; NormalizingLM tem de trocar por "_".
            campos |= {f"nota-{nome}": 80.0 for nome in NOTAS} | {"feedback_detalhado": f"pedido {len(pedidos)}"}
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
