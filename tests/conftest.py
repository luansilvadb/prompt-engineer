import functools
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import fastapi.testclient
import pytest
from unittest.mock import patch, MagicMock
import sys
from types import ModuleType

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
    sem._cached_encode.cache_clear()
    sem._vectors.clear()
    check_preservation.cache_clear()
    yield
    sem._embedder = None
    sem._embedder_failed = False
    sem._cached_encode.cache_clear()
    sem._vectors.clear()
    check_preservation.cache_clear()


@pytest.fixture
def mock_heavy_evaluators():
    """Provides mocked heavy evaluators so tests avoid real LLM/network calls.

    The configured AvaliacaoModoB result is reused by mock_optimizer_factory as the
    Optimizer's avaliador_modo_b, so simulation() returns a deterministic numeric
    score instead of a bare MagicMock (whose nota attributes break calcular_composite).
    SentenceTransformer is patched at import-bound locations to short-circuit the
    semantic evaluator.
    """
    from src.signatures import AvaliacaoModoB

    mock_resultado = AvaliacaoModoB(
        manteve_regras_criticas=True,
        nota_clareza=80.0,
        nota_formatacao=80.0,
        nota_robustez=80.0,
        nota_densidade_informacional=80.0,
        nota_acionabilidade=80.0,
        nota_anti_fragilidade=80.0,
        feedback_detalhado='Mock feedback.',
        defeitos_encontrados=[],
    )
    mock_avaliador = MagicMock(return_value=mock_resultado)

    import torch

    def mock_encode(text, convert_to_tensor=True):
        if isinstance(text, list):
            return torch.stack([mock_encode(item) for item in text])
        h = abs(hash(text))
        vec = torch.zeros(384)
        vec[h % 384] = 1.0
        return vec

    mock_st_instance = MagicMock()
    mock_st_instance.encode.side_effect = mock_encode

    with patch('src.infrastructure.dspy_impl.DSPyAvaliadorModoB', mock_avaliador), \
         patch('sentence_transformers.SentenceTransformer'), \
         patch('src.evaluators.semantic.SentenceTransformer') as mock_st_module:
        mock_st_module.return_value = mock_st_instance
        yield {
            'AvaliadorModoB': mock_avaliador,
            'SentenceTransformer': mock_st_module,
        }

@pytest.fixture
def sample_verbose_text():
    """Returns a large, highly verbose text string for testing Layer 2 readability penalties."""
    return "O gato senta no tapete macio e dorme bem. " * 30

@pytest.fixture
def sample_short_text():
    """Returns a short, direct text string for Layer 1 bypass testing."""
    return "Curto e direto. Poucas palavras."


@pytest.fixture
def mock_optimizer_factory(mock_heavy_evaluators):
    """Factory fixture that creates a fully configured Optimizer with all dependencies mocked."""
    from src.optimizer import Optimizer
    from src.domain.config import MCTSConfig
    from src.mutation_strategies.bandit import MutationBandit
    from src.mutation_strategies.registry import StrategyRegistry
    from src.experience_store_sqlite import create_experience_store
    
    def _create_optimizer(skill_original: str = "Test", **overrides):
        mock_emitter = MagicMock()
        mock_emitter.emit_log = MagicMock()
        mock_emitter.emit_node = MagicMock()
        mock_emitter.is_cancelled = MagicMock(return_value=False)
        
        mock_strategy_discoverer = MagicMock()
        mock_agent = MagicMock()
        mock_agent_cognitivo = MagicMock()
        mock_avaliador_modo_b = mock_heavy_evaluators['AvaliadorModoB']
        
        experience_store = create_experience_store(db_path=":memory:")
        bandit = MutationBandit()
        strategy_registry = StrategyRegistry()
        
        config = MCTSConfig(
            max_iterations=100,
            c_param=1.41,
            gamma=0.95,
            progressive_alpha=1.0,
            progressive_c=10.0,
            value_threshold=0.3,
            value_lr=0.1,
            bandit_c_param=1.41,
            bandit_temperature=2.0,
            bandit_temperature_decay=0.95,
            semantic_sim_threshold=0.92,
            lexical_density_min=0.35,
            verbosity_penalty_factor=0.7,
            buzzword_threshold=3,
            cognitivo_prior_count=2,
            cognitivo_prior_mean_delta=0.05,
            density_threshold=0.9,
            density_multiplier_min=0.8,
            density_multiplier_max=1.2,
            density_structured_bonus=0.05,
            reward_floor=0.30,
        )
        
        final_config = overrides.get('config', config)
        final_emitter = overrides.get('emitter', mock_emitter)
        final_strategy_discoverer = overrides.get('strategy_discoverer', mock_strategy_discoverer)
        final_agent = overrides.get('agent', mock_agent)
        final_agent_cognitivo = overrides.get('agent_cognitivo', mock_agent_cognitivo)
        final_avaliador_modo_b = overrides.get('avaliador_modo_b', mock_avaliador_modo_b)
        final_experience_store = overrides.get('experience_store', experience_store)
        final_bandit = overrides.get('bandit', bandit)
        final_strategy_registry = overrides.get('strategy_registry', strategy_registry)
        
        opt = Optimizer(
            skill_original=skill_original,
            config=final_config,
            emitter=final_emitter,
            strategy_discoverer=final_strategy_discoverer,
            agent=final_agent,
            agent_cognitivo=final_agent_cognitivo,
            avaliador_modo_b=final_avaliador_modo_b,
            experience_store=final_experience_store,
            bandit=final_bandit,
            strategy_registry=final_strategy_registry,
        )
        
        return opt
    
    return _create_optimizer


class DeterministicJudge:
    """Juiz determinístico para experimentos de variância — isola ruído do LLM.

    Retorna rewards fixos por estratégia de mutação, permitindo medir
    a variância que vem exclusivamente do bandit e da ordem de expansão.
    """

    def __init__(self, strategy_rewards: dict = None):
        self._rewards = strategy_rewards or {}
        self._call_count = 0
        self._calls: list[dict] = []

    def set_reward(self, strategy_key: str, reward: float):
        self._rewards[strategy_key] = reward

    def __call__(self, skill_original: str, skill_otimizada: str, regras_adicionais: str = ""):
        """Emula a interface do avaliador_modo_b.

        Determina a estratégia inferindo-a do conteúdo da skill_otimizada
        ou usa um fallback round-robin determinístico.
        """
        from src.signatures import AvaliacaoModoB

        self._call_count += 1
        idx = self._call_count

        # Tenta inferir a estratégia a partir de padrões no texto
        strategy = self._infer_strategy(skill_otimizada)
        reward = self._rewards.get(strategy, 0.50 + (idx * 0.03) % 0.20)

        self._calls.append({
            'call_num': idx,
            'inferred_strategy': strategy,
            'reward': reward,
            'skill_len': len(skill_otimizada),
        })

        defeitos = []
        if reward < 0.4:
            defeitos = ["Qualidade insuficiente — simulação determinística."]

        resultado = AvaliacaoModoB(
            manteve_regras_criticas=True,
            nota_clareza=reward * 100,
            nota_formatacao=reward * 100,
            nota_robustez=reward * 100,
            nota_densidade_informacional=reward * 100,
            nota_acionabilidade=reward * 100,
            nota_anti_fragilidade=reward * 100,
            feedback_detalhado=f'Deterministic judge: strategy={strategy}, reward={reward:.3f}',
            defeitos_encontrados=defeitos,
        )
        return resultado

    def _infer_strategy(self, text: str) -> str:
        """Infere a estratégia a partir de marcadores no texto."""
        normalized = text.lower()
        if '## raciocínio' in normalized and '## regras' in normalized:
            return 'mutador_cognitivo'
        if 'simplif' in normalized or 'simpler' in normalized:
            return 'simplificar'
        if 'exemplo' in normalized or 'example' in normalized:
            return 'adicionar_exemplos'
        if 'passo' in normalized or 'step' in normalized:
            return 'detalhar_passos'
        return 'default'

    def get_call_log(self) -> list[dict]:
        return list(self._calls)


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
