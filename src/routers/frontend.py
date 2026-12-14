import os
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

# O executável do PyInstaller extrai os arquivos em sys._MEIPASS.
FRONTEND_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).parents[2])) / "frontend"

router = APIRouter(tags=["Frontend"])


@router.get("/{catchall:path}")
async def serve_spa(catchall: str):
    # abspath resolve o ".." só no texto: o que está fora da pasta é recusado sem tocar no disco nem na rede.
    asked = Path(os.path.abspath(FRONTEND_DIR / catchall))
    for path in (asked, FRONTEND_DIR / "index.html"):
        if path.is_relative_to(FRONTEND_DIR) and path.is_file():
            return FileResponse(path)
    raise HTTPException(
        status_code=404, detail="Frontend build not found. Please run 'npm run build' in frontend directory."
    )
