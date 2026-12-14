"""Só a própria tela usa o app, e a chave salva só vai para o endereço de IA salvo."""

import json
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from src import config, services, store
from src.api import app
from src.routers import jobs

APP = "http://127.0.0.1:8765"
client = TestClient(app, base_url=APP)

SAVED = "https://ia.salva.example/v1"
OTHER = "https://outra.example/v1"
KEY = "chave-salva"
KEY_NAMES = ["API_KEY", "NVIDIA_API_KEY", "OPENAI_API_KEY"]


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    """Um .env vazio e nenhum modelo, endereço ou chave no ambiente; tudo volta ao que era no fim."""
    for name in [*KEY_NAMES, "API_BASE", "MODEL_NAME", "MODEL_PREFIX", "ZAI_API_KEY", "ZHIPUAI_API_KEY"]:
        monkeypatch.setenv(name, "")  # guarda o valor de antes, para desfazer também o que o código gravar
        monkeypatch.delenv(name)
    path = tmp_path / ".env"
    monkeypatch.setattr(config, "_get_env_path", lambda: path)
    monkeypatch.setattr(jobs, "_ENV_PATH", path)
    monkeypatch.setattr(jobs.limiter, "enabled", False)
    monkeypatch.setattr(store, "JOBS_DIR", tmp_path)
    return path


@pytest.fixture
def sent(env_file, monkeypatch):
    """Cada (endereço, chave, modelo) com que o app montaria o modelo de IA."""
    found = []

    def fake_lm(self, **kwargs):
        found.append((kwargs["api_base"], kwargs["api_key"], kwargs["model"]))
        raise RuntimeError("modelo falso")

    monkeypatch.setattr(config.dspy.LM, "__init__", fake_lm)
    monkeypatch.setattr(services, "logger", Mock())  # o registro de erro de lá quebra dentro do pytest
    return found


@pytest.fixture(params=["arquivo", "ambiente"])
def saved(request, env_file, sent, monkeypatch):
    values = {"MODEL_NAME": "modelo", "MODEL_PREFIX": "openai", "API_BASE": SAVED, "API_KEY": KEY}
    if request.param == "arquivo":
        env_file.write_text("".join(f"{name}={value}\n" for name, value in values.items()), encoding="utf-8")
    else:
        for name, value in values.items():
            monkeypatch.setenv(name, value)
    return env_file


def optimize(**body):
    return client.post("/api/optimize", json={"skillOriginal": "Responda em português.", **body})


def restart(monkeypatch):
    """O app fecha e abre: o que veio do .env sai do ambiente e é lido de novo."""
    for name in ["API_KEY", "API_BASE", "MODEL_NAME", "MODEL_PREFIX"]:
        monkeypatch.delenv(name, raising=False)


# ── Só a própria tela ────────────────────────────────────────────────────────

ROUTES = [
    ("GET", "/"),
    ("GET", "/src/index.js"),
    ("GET", "/openapi.json"),
    ("GET", "/api/health"),
    ("GET", "/api/config"),
    ("GET", "/api/jobs"),
    ("GET", "/api/jobs/um-job"),
    ("GET", "/api/stream/um-job"),
    ("GET", "/api/drift-status"),
    ("DELETE", "/api/jobs/um-job"),
    ("POST", "/api/stop/um-job"),
    ("POST", "/api/audit"),
    ("POST", "/api/optimize"),
    ("POST", "/api/config"),
    ("POST", "/api/compile"),
]
OTHER_PAGES = [
    "https://outro.example",
    "null",
    "http://localhost:8765",
    "http://127.0.0.1:3000",
    "https://127.0.0.1:8765",
    "http://127.0.0.1:8765.outro.example",
    "",
]
BODY = json.dumps({"skillOriginal": "x", "skillText": "x", "modelName": "trocado"}).encode()
CONTENT_TYPES = [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data; boundary=x"]


def test_every_api_route_is_checked_here():
    paths = {path for path in app.openapi()["paths"] if path.startswith("/api/")}
    assert paths == {path.replace("um-job", "{job_id}") for _, path in ROUTES if path.startswith("/api/")}


@pytest.fixture
def untouched(env_file, sent, monkeypatch):
    """Nada pode acontecer num pedido recusado: nem rota, nem job, nem arquivo."""
    touched = Mock()
    for owner, name in [
        (jobs, "cancel_all_active_jobs"),
        (jobs, "get_job"),
        (jobs, "_write_dotenv"),
        (services.OptimizationService, "execute"),
        (store, "save_job_state"),
        (store, "load_job"),
        (store, "load_all_jobs"),
        (store, "delete_job"),
    ]:
        monkeypatch.setattr(owner, name, touched)
    yield
    touched.assert_not_called()
    assert not env_file.exists()


def assert_refused(response):
    assert response.status_code == 403
    assert "access-control-allow-origin" not in response.headers
    assert response.json()["detail"].startswith("Pedido recusado")


@pytest.mark.parametrize("method, path", ROUTES)
@pytest.mark.parametrize("origin", OTHER_PAGES)
def test_page_of_another_site_is_refused(method, path, origin, untouched):
    assert_refused(client.request(method, path, headers={"Origin": origin}, json=json.loads(BODY)))


@pytest.mark.parametrize("path", [path for method, path in ROUTES if method == "POST"])
@pytest.mark.parametrize("content_type", CONTENT_TYPES)
def test_simple_request_of_another_site_is_refused(path, content_type, untouched):
    headers = {"Origin": "https://outro.example"} | ({"Content-Type": content_type} if content_type else {})
    assert_refused(client.post(path, headers=headers, content=BODY))


@pytest.mark.parametrize("method, path", ROUTES)
@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_request_without_origin_made_by_another_site_is_refused(method, path, site, untouched):
    """Imagem, link e quadro não mandam Origin; o navegador avisa de outro jeito."""
    assert_refused(client.request(method, path, headers={"Sec-Fetch-Site": site}))


def test_preflight_of_another_site_is_refused(untouched):
    headers = {"Origin": "https://outro.example", "Access-Control-Request-Method": "POST"}
    assert_refused(client.options("/api/optimize", headers=headers))


@pytest.mark.parametrize(
    "host", ["outro.example", "outro.example:8765", "127.0.0.1.outro.example", "localhost.outro.example:8765", ""]
)
def test_other_host_is_refused(host, untouched):
    for method, path in ROUTES:
        assert_refused(client.request(method, path, headers={"Host": host, "Origin": f"http://{host}"}))
        assert_refused(client.request(method, path, headers={"Host": host}))


@pytest.mark.parametrize("host", ["127.0.0.1:8765", "localhost:8765", "127.0.0.1", "localhost"])
@pytest.mark.parametrize("site", ["same-origin", "none"])
def test_own_page_is_accepted(host, site):
    headers = {"Host": host, "Sec-Fetch-Site": site}
    assert client.get("/", headers=headers).status_code == 200
    assert client.get("/api/health", headers=headers).json()["status"] == "ok"
    audit = client.post("/api/audit", headers={**headers, "Origin": f"http://{host}"}, json={"skillText": "Seja útil."})
    assert audit.status_code == 200


# ── A chave salva só vai para o endereço salvo ───────────────────────────────


def assert_key_stayed(response, sent):
    assert response.status_code == 400
    assert "chave" in response.json()["detail"]
    assert sent == []


@pytest.mark.parametrize(
    "body",
    [
        {"apiBase": OTHER},
        {"apiBase": OTHER, "apiKey": ""},
        {"apiBase": SAVED + ".outra.example"},
        {"apiBase": " "},
        {"modelPrefix": "oobabooga", "modelName": OTHER},
        {"modelPrefix": "huggingface/https:/", "modelName": "/outra.example"},
    ],
)
def test_optimize_does_not_take_the_saved_key_elsewhere(body, saved, sent, monkeypatch):
    cancel = Mock()
    monkeypatch.setattr(jobs, "cancel_all_active_jobs", cancel)
    assert_key_stayed(optimize(**body), sent)
    cancel.assert_not_called()


@pytest.mark.parametrize("name", KEY_NAMES)
def test_key_of_any_variable_stays(name, env_file, sent, monkeypatch):
    monkeypatch.setenv(name, KEY)
    assert_key_stayed(optimize(modelName="m", apiBase=OTHER), sent)


@pytest.mark.parametrize(
    "body, expected",
    [
        ({}, (SAVED, KEY, "openai/modelo")),
        ({"apiBase": None, "apiKey": None}, (SAVED, KEY, "openai/modelo")),
        ({"apiBase": SAVED}, (SAVED, KEY, "openai/modelo")),
        ({"apiBase": SAVED, "modelName": "outro", "modelPrefix": "deepseek"}, (SAVED, KEY, "deepseek/outro")),
        ({"apiBase": OTHER, "apiKey": "digitada"}, (OTHER, "digitada", "openai/modelo")),
    ],
)
def test_optimize_in_normal_use(body, expected, saved, sent):
    assert optimize(**body).status_code == 200
    assert sent == [expected]


def test_optimize_with_a_blank_key_does_not_fall_back_to_the_saved_one(saved, sent):
    optimize(apiBase=OTHER, apiKey=" ")
    assert KEY not in [key for _, key, _ in sent]


def test_address_without_any_saved_key_needs_no_key(env_file, sent):
    assert optimize(modelName="m", apiBase=OTHER).status_code == 200
    assert client.post("/api/config", json={"apiBase": OTHER}).status_code == 200
    assert sent == [(OTHER, "sk-1234", "m")]


def test_setup_checks_again(saved, sent):
    """O endereço salvo pode mudar entre o pedido e o começo da otimização."""
    with pytest.raises(ValueError, match="chave"):
        config.setup(model_name="m", api_base=OTHER)
    assert sent == []


def test_command_line_uses_the_saved_pair(saved, sent):
    with pytest.raises(RuntimeError, match="modelo falso"):
        config.setup()
    assert sent == [(SAVED, KEY, "openai/modelo")]


@pytest.mark.parametrize(
    "body",
    [
        {"apiBase": OTHER},
        {"apiBase": ""},
        {"apiBase": OTHER, "apiKey": ""},
        {"apiBase": OTHER, "apiKey": " "},
        {"apiBase": OTHER, "apiKey": '""'},
        {"apiBase": OTHER, "apiKey": """ " ' " """},
        {"apiBase": OTHER, "apiKey": "${API_KEY}"},
        {"apiBase": OTHER + "/${API_KEY}", "apiKey": "digitada"},
        {"apiBase": OTHER, "apiKey": "nulo\0"},
        {"apiBase": OTHER, "apiKey": "x" * 40_000},
        {"modelName": f"m\nAPI_BASE={OTHER}"},
        {"modelName": f"m\rAPI_BASE={OTHER}"},
        {"modelName": f"m API_BASE={OTHER}"},
        {"modelPrefix": "oobabooga", "modelName": OTHER},
    ],
)
def test_saving_does_not_take_the_saved_key_elsewhere(body, saved, sent, monkeypatch):
    before = saved.read_bytes() if saved.exists() else None
    response = client.post("/api/config", json=body)
    assert response.status_code == 400
    assert isinstance(response.json()["detail"], str)
    assert (saved.read_bytes() if saved.exists() else None) == before
    optimize()
    assert sent == [(SAVED, KEY, "openai/modelo")]


@pytest.mark.parametrize("typed", [" digitada ", '"digitada"', '"digitada'])
def test_spaces_and_quotes_around_the_typed_key_are_ignored(typed, saved, sent, monkeypatch):
    assert client.post("/api/config", json={"apiBase": OTHER, "apiKey": typed}).status_code == 200
    assert "API_KEY=digitada\n" in saved.read_text(encoding="utf-8")
    optimize(modelName="m", modelPrefix="openai")
    assert sent == [(OTHER, "digitada", "openai/m")]


def test_saving_in_steps_does_not_take_another_saved_key(env_file, sent, monkeypatch):
    """Sem a chave digitada, valeria a do ambiente, que nunca foi usada naquele endereço."""
    monkeypatch.setenv("OPENAI_API_KEY", KEY)
    client.post("/api/config", json={"modelName": "m", "apiBase": OTHER, "apiKey": "digitada"})
    assert client.post("/api/config", json={"apiKey": ""}).status_code == 400
    restart(monkeypatch)
    optimize()
    assert sent == [(OTHER, "digitada", "m")]


def test_saving_in_normal_use(saved, sent, monkeypatch):
    def save(**body):
        assert client.post("/api/config", json=body).status_code == 200

    save(modelName="outro", modelPrefix="openai", apiBase=SAVED)
    optimize()
    save(modelName="outro", modelPrefix="openai", apiBase=OTHER, apiKey="digitada")
    optimize()
    save(modelName="outro", modelPrefix="openai", apiBase=OTHER)
    restart(monkeypatch)
    optimize()
    assert sent == [(SAVED, KEY, "openai/outro")] + [(OTHER, "digitada", "openai/outro")] * 2
    assert client.get("/api/config").json() == {
        "modelName": "outro",
        "modelPrefix": "openai",
        "apiBase": OTHER,
        "hasApiKey": True,
    }


def test_clearing_everything_is_accepted(env_file, sent):
    client.post("/api/config", json={"modelName": "m", "apiBase": SAVED, "apiKey": KEY})
    cleared = client.post("/api/config", json={"modelName": "", "modelPrefix": "", "apiBase": "", "apiKey": ""})
    assert cleared.status_code == 200
    assert env_file.read_text(encoding="utf-8").strip() == ""
