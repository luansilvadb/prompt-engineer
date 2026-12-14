"""Memória de longo prazo: as versões que venceram, num banco SQLite. É com elas que o juiz é treinado."""

import hashlib
import json
import sqlite3
import time
from dataclasses import dataclass, fields
from pathlib import Path

EXPERIENCES_DIR = Path("src/outputs/experiences")
DB_PATH = EXPERIENCES_DIR / "experiences.db"

# O SQLite guarda o texto de cada CREATE no arquivo, com os espaços.
_SCHEMA_V1 = """
                CREATE TABLE IF NOT EXISTS experiences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    skill_hash TEXT NOT NULL,
                    mutation_strategy TEXT NOT NULL,
                    delta_reward REAL NOT NULL DEFAULT 0.0,
                    absolute_reward REAL NOT NULL DEFAULT 0.0,
                    feedback TEXT NOT NULL DEFAULT '',
                    timestamp REAL NOT NULL,
                    parent_instruction_hash TEXT NOT NULL DEFAULT '',
                    instruction TEXT NOT NULL DEFAULT '',
                    parent_instruction TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_skill_hash ON experiences(skill_hash);
                CREATE INDEX IF NOT EXISTS idx_strategy ON experiences(mutation_strategy);
                CREATE INDEX IF NOT EXISTS idx_timestamp ON experiences(timestamp);
                CREATE INDEX IF NOT EXISTS idx_delta ON experiences(delta_reward);
                PRAGMA user_version = 1;
"""


@dataclass(slots=True)
class Experience:
    skill_hash: str
    mutation_strategy: str
    delta_reward: float
    absolute_reward: float
    feedback: str
    timestamp: float = 0.0  # 0 = agora
    parent_instruction_hash: str = ""
    instruction: str = ""
    parent_instruction: str = ""

    def __post_init__(self) -> None:
        self.timestamp = self.timestamp or time.time()


_FIELDS = [field.name for field in fields(Experience)]
_COLUMNS = ", ".join(_FIELDS)


def hash_instruction(text: str) -> str:
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


class SqliteExperienceStore:
    def __init__(self, max_experiences: int = 500, db_path: Path | str | None = None) -> None:
        self.max_experiences = max_experiences
        path = DB_PATH if db_path is None else db_path
        if isinstance(path, Path):
            path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")  # leitura durante a escrita
        self._conn.execute("PRAGMA synchronous=NORMAL")
        self._conn.execute("PRAGMA cache_size=-8000")  # 8 MB
        self._conn.execute("PRAGMA busy_timeout=5000")  # 5 s de espera por um banco ocupado
        if self._conn.execute("PRAGMA user_version").fetchone()[0] < 1:
            self._conn.executescript(_SCHEMA_V1)
        self._import_old_log()

    def _import_old_log(self) -> None:
        """Na primeira execução, traz as experiências do formato antigo, uma por linha de JSON."""
        log = EXPERIENCES_DIR / "experience_log.jsonl"
        if not log.exists() or self._recent(1):
            return
        imported = 0
        try:
            with open(log, encoding="utf-8") as lines:
                for line in lines:
                    try:
                        saved = json.loads(line)
                        self._insert(Experience(**{name: saved[name] for name in _FIELDS if name in saved}))
                        imported += 1
                    except Exception:
                        continue  # linha vazia ou estragada
            self.save()
            if imported:
                log.rename(log.with_suffix(".jsonl.bak"))
        except Exception:
            pass  # arquivo ilegível: começa sem ele

    def _insert(self, experience: Experience) -> None:
        self._conn.execute(
            f"INSERT INTO experiences ({_COLUMNS}) VALUES ({', '.join('?' * len(_FIELDS))})",
            [getattr(experience, name) for name in _FIELDS],
        )

    def _recent(self, limit: int) -> list[Experience]:
        rows = self._conn.execute(f"SELECT {_COLUMNS} FROM experiences ORDER BY timestamp DESC LIMIT ?", (limit,))
        return [Experience(*row) for row in rows]

    @property
    def experiences(self) -> list[Experience]:
        """Todas, da mais nova para a mais antiga."""
        return self._recent(-1)

    def add(self, experience: Experience) -> None:
        """Guarda a experiência e apaga as mais antigas que passam de `max_experiences`."""
        self._insert(experience)
        self._conn.execute(
            "DELETE FROM experiences WHERE id IN (SELECT id FROM experiences ORDER BY timestamp ASC "
            "LIMIT MAX(0, (SELECT COUNT(*) FROM experiences) - ?))",
            (self.max_experiences,),
        )

    def save(self) -> None:
        self._conn.commit()

    def close(self) -> None:
        self.save()
        self._conn.close()
