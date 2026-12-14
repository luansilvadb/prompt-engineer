import functools
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import ModuleType
from unittest.mock import MagicMock, patch

import fastapi.testclient
import pytest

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
