import os
import re
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.datastructures import Headers

from src.infrastructure.exception_handlers import register_exception_handlers
from src.infrastructure.logging_config import setup_logging
from src.routers import frontend, jobs

setup_logging()

app = FastAPI(title="Skill Optimizer API", version="0.4.0")
app.state.limiter = jobs.limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
register_exception_handlers(app)


class _OwnPageOnly:
    """Recusa, antes de qualquer rota, o pedido que outro site aberto no navegador faz ao app."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and not self._from_own_page(scope):
            detail = "Pedido recusado: o app só atende a própria tela, aberta neste computador."
            response = JSONResponse({"error": "http_error", "detail": detail, "code": 403}, status_code=403)
            await response(scope, receive, send)
        else:
            await self.app(scope, receive, send)

    @staticmethod
    def _from_own_page(scope) -> bool:
        headers = Headers(scope=scope)
        host = headers.get("host", "")
        own_page = f"{scope['scheme']}://{host}"
        return (
            re.fullmatch(r"(127\.0\.0\.1|localhost)(:\d+)?", host) is not None
            and headers.get("origin", own_page) == own_page
            # Imagem, link e quadro de outro site vêm sem Origin; este o navegador sempre manda.
            and headers.get("sec-fetch-site") not in ("cross-site", "same-site")
        )


app.add_middleware(_OwnPageOnly)


class _StaticFiles(StaticFiles):
    """O original segue o caminho no disco e só depois confere a pasta. Aqui a pasta é conferida antes, só no texto."""

    def lookup_path(self, path: str):
        if not Path(os.path.abspath(os.path.join(self.directory, path))).is_relative_to(self.directory):
            return "", None
        return super().lookup_path(path)


for folder in ("assets", "src"):
    if (frontend.FRONTEND_DIR / folder).exists():
        app.mount(f"/{folder}", _StaticFiles(directory=frontend.FRONTEND_DIR / folder), name=folder)

app.include_router(jobs.router)
app.include_router(frontend.router)  # por último: atende qualquer caminho
