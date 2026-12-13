from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded

from src.infrastructure.exception_handlers import register_exception_handlers
from src.infrastructure.logging_config import setup_logging
from src.routers import frontend, jobs

setup_logging()

app = FastAPI(title="Skill Optimizer API", version="0.4.0")
app.state.limiter = jobs.limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)
register_exception_handlers(app)

for folder in ("assets", "src"):
    if (frontend.FRONTEND_DIR / folder).exists():
        app.mount(f"/{folder}", StaticFiles(directory=frontend.FRONTEND_DIR / folder), name=folder)

app.include_router(jobs.router)
app.include_router(frontend.router)  # por último: atende qualquer caminho
