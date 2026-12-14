import os
import sys
from contextlib import suppress
from pathlib import Path

import dspy
import litellm
from dotenv import load_dotenv

MODELS_DIR = Path("src/outputs/models")
JUDGE_PATH = MODELS_DIR / "avaliador_modo_b_otimizado.json"

_PREFIX_ALIASES = {"nvidia_nim": "openai", "zhipu": "zai"}

# Limites da medição do juiz. Cada um pode vir do ambiente, em DRIFT_<NOME>.
_DRIFT_DEFAULTS = {
    "spearman_floor": 0.8,  # abaixo disto, o juiz ordena mal as skills
    "spearman_regression_margin": 0.05,  # queda aceita em relação ao juiz em uso
    "offset_alarm": 10.0,  # notas infladas acima disto
    "offset_regression_margin": 3.0,  # piora aceita em relação ao juiz em uso
    "variance_low_confidence": 8.0,  # acima disto, as notas do mesmo caso variam demais
    "repetitions": 3,  # medições de cada caso
}


def _get_env_path() -> Path:
    """O .env fica ao lado do executável ou, sem ele, na raiz do projeto."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent / ".env"
    return Path(__file__).resolve().parent.parent / ".env"


def _resolve_api_key(api_key: str | None = None) -> str:
    env = os.environ
    return api_key or env.get("API_KEY") or env.get("NVIDIA_API_KEY") or env.get("OPENAI_API_KEY", "sk-1234")


def _key_and_address(env: dict) -> tuple:
    key = env.get("API_KEY") or env.get("NVIDIA_API_KEY") or env.get("OPENAI_API_KEY")
    # Alguns provedores usam como endereço o link que estiver no nome do modelo.
    model = f"{env.get('MODEL_PREFIX')}/{env.get('MODEL_NAME')}"
    return key, env.get("API_BASE") or None, model if "://" in model else None


def check_address(changes: dict, typed_key: str | None = None) -> None:
    """A chave salva só vai para o endereço salvo: para outro endereço, a chave tem de ser digitada."""
    load_dotenv(_get_env_path())
    wanted = _key_and_address({**os.environ, **changes})
    if wanted[0] and wanted[0] != typed_key and wanted != _key_and_address(os.environ):
        raise ValueError(
            "O endereço da IA é diferente do salvo. Digite também a chave de API: "
            "a chave salva só é enviada ao endereço salvo."
        )


def check_request(model_name=None, model_prefix=None, api_base=None, api_key=None) -> None:
    """Confere o endereço de uma otimização; campo vazio vale o que está salvo."""
    asked = {"MODEL_NAME": model_name, "MODEL_PREFIX": model_prefix, "API_BASE": api_base, "API_KEY": api_key}
    check_address({name: value for name, value in asked.items() if value}, api_key)


def _resolve_model_name(model_name: str | None = None, model_prefix: str | None = None) -> str | None:
    """O nome do modelo com o prefixo do provedor no formato do litellm."""
    name = model_name or os.environ.get("MODEL_NAME")
    prefix = model_prefix if model_prefix is not None else os.environ.get("MODEL_PREFIX", "")
    if not prefix:
        return name
    prefix = _PREFIX_ALIASES.get(prefix.strip("/"), prefix)
    return f"{prefix}{name}" if prefix.endswith("/") else f"{prefix}/{name}"


def _apply_model_quirks(model_name: str, kwargs: dict) -> None:
    if "gemma-4" in model_name.lower():
        kwargs["extra_body"] = {"chat_template_kwargs": {"enable_thinking": True}}
        kwargs["max_tokens"] = 16384
        kwargs["timeout"] = 120
    else:
        kwargs["timeout"] = 90


def setup(model_name=None, model_prefix=None, api_base=None, api_key=None):
    """Cria o modelo pedido, ou o do .env, e o deixa como padrão do DSPy."""
    from src.infrastructure.dspy_impl import NormalizingLM  # dspy_impl importa este módulo

    check_request(model_name, model_prefix, api_base, api_key)
    os.environ["LITELLM_LOG"] = "DEBUG"
    litellm.drop_params = True

    model = _resolve_model_name(model_name, model_prefix)
    key = _resolve_api_key(api_key)
    if "zai/" in model or "zhipu/" in model:
        os.environ["ZAI_API_KEY"] = os.environ["ZHIPUAI_API_KEY"] = key

    kwargs = {"model": model, "api_key": key, "api_base": api_base or os.environ.get("API_BASE")}
    _apply_model_quirks(model, kwargs)
    # Uma nova tentativa cobre falhas passageiras sem gastar o tempo da busca.
    lm = NormalizingLM(dspy.LM(**kwargs, num_retries=int(os.environ.get("DSPY_NUM_RETRIES", "1"))))
    with suppress(RuntimeError):  # o DSPy só aceita a configuração da thread que o configurou primeiro
        dspy.configure(lm=lm)
    return lm


def get_drift_thresholds() -> dict:
    load_dotenv(_get_env_path())
    return {
        name: type(default)(os.environ.get(f"DRIFT_{name.upper()}", default))
        for name, default in _DRIFT_DEFAULTS.items()
    }
