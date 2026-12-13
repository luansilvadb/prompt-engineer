import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

# O executável do PyInstaller extrai os arquivos em sys._MEIPASS.
FRONTEND_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parents[2])) / "frontend"

router = APIRouter(tags=["Frontend"])


@router.get("/{catchall:path}")
async def serve_spa(catchall: str):
    for path in (FRONTEND_DIR / catchall, FRONTEND_DIR / "index.html"):
        if path.is_file():
            return FileResponse(path)
    raise HTTPException(
        status_code=404, detail="Frontend build not found. Please run 'npm run build' in frontend directory."
    )
