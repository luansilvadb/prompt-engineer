import os
import sys
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.util import get_remote_address

from src.infrastructure.exception_handlers import register_exception_handlers
from src.infrastructure.logging_config import setup_logging
from src.routers import frontend, jobs

# ── Logging estruturado ──────────────────────────────────────────────────────
setup_logging()

# ── Rate Limiting ─────────────────────────────────────────────────────────────
limiter = Limiter(key_func=get_remote_address, default_limits=["60/minute"])

app = FastAPI(title="Skill Optimizer API", version="0.4.0")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)

# ── CORS ──────────────────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ── Exception Handlers ────────────────────────────────────────────────────────
register_exception_handlers(app)

# ── Static Files (frontend SPA) ───────────────────────────────────────────────
if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
    base_dir = Path(sys._MEIPASS)
else:
    base_dir = Path(__file__).parent.parent

frontend_dir = base_dir / "frontend"


class _StaticFiles(StaticFiles):
    """O original segue o caminho no disco e só depois confere a pasta. Aqui a pasta é conferida antes, só no texto."""

    def lookup_path(self, path: str):
        if not Path(os.path.abspath(os.path.join(self.directory, path))).is_relative_to(self.directory):
            return "", None
        return super().lookup_path(path)


if (frontend_dir / "assets").exists():
    app.mount("/assets", _StaticFiles(directory=str(frontend_dir / "assets")), name="assets")

if (frontend_dir / "src").exists():
    app.mount("/src", _StaticFiles(directory=str(frontend_dir / "src")), name="src")

# ── Routers ───────────────────────────────────────────────────────────────────
app.include_router(jobs.router)
app.include_router(frontend.router)
