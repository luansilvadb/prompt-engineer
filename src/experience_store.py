"""Memória de longo prazo: o que rendeu cada mutação já tentada, num banco SQLite."""

import hashlib
import json
import math
import re
import sqlite3
import time
from collections import Counter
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


# ── Semelhança entre feedbacks (TF-IDF) ──

_STOP_WORDS = frozenset(
    "a o e de da do em um uma que para com não se na no os as por mais é "
    "the and is of to in it for on with at by an be or was are but not".split()
)


def _tokenize(text: str) -> list[str]:
    tokens = re.findall(r"[a-záàâãéêíóôõúç]+", text.lower())
    return [token for token in tokens if token not in _STOP_WORDS and len(token) > 2]


def _compute_tf(tokens: list[str]) -> dict[str, float]:
    return {word: count / len(tokens) for word, count in Counter(tokens).items()}


def _compute_idf(documents: list[list[str]]) -> dict[str, float]:
    frequency = Counter(word for tokens in documents for word in set(tokens))
    return {word: math.log((1 + len(documents)) / (1 + count)) + 1 for word, count in frequency.items()}


def _cosine_similarity(a: dict[str, float], b: dict[str, float]) -> float:
    dot = sum(weight * b[word] for word, weight in a.items() if word in b)
    size = math.sqrt(sum(v * v for v in a.values())) * math.sqrt(sum(v * v for v in b.values()))
    return dot / size if size else 0.0


class SqliteExperienceStore:
    def __init__(self, gamma: float = 0.995, max_experiences: int = 500, db_path: Path | str | None = None) -> None:
        self.gamma = gamma  # quanto uma experiência ainda vale a cada dia que passa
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

    def query_similar(self, feedback_query: str, top_k: int = 5) -> list[Experience]:
        """As experiências com o feedback mais parecido; entre iguais, vale mais a mais nova."""
        experiences = self._recent(self.max_experiences)
        query = _tokenize(feedback_query)
        if not query:
            return experiences[-top_k:]

        documents = [_tokenize(experience.feedback) for experience in experiences]
        idf = _compute_idf([*documents, query])

        def weigh(tokens: list[str]) -> dict[str, float]:
            return {word: tf * idf[word] for word, tf in _compute_tf(tokens).items()}

        wanted, now = weigh(query), time.time()
        scores = [
            _cosine_similarity(wanted, weigh(tokens)) * self.gamma ** ((now - experience.timestamp) / 86400)
            for experience, tokens in zip(experiences, documents, strict=True)
        ]
        ranked = sorted(zip(scores, experiences, strict=True), key=lambda pair: pair[0], reverse=True)
        return [experience for _, experience in ranked[:top_k]]

    def get_strategy_stats(self) -> dict[str, dict[str, float]]:
        """Ganho total, usos e ganho médio de cada estratégia."""
        rows = self._conn.execute(
            "SELECT mutation_strategy, SUM(delta_reward), COUNT(*) FROM experiences GROUP BY mutation_strategy"
        )
        return {
            strategy: {"total_delta": total, "count": count, "mean_delta": total / count}
            for strategy, total, count in rows
        }

    def get_feedback_frequency(self, top_k: int = 5) -> list[dict]:
        """Os feedbacks das piores mutações, com quantas vezes cada um apareceu."""
        rows = self._conn.execute(
            "SELECT feedback, delta_reward, COUNT(*) AS count, mutation_strategy FROM experiences "
            "WHERE feedback != '' GROUP BY feedback ORDER BY delta_reward ASC LIMIT ?",
            (top_k,),
        )
        return [dict(row) for row in rows]

    def get_effective_blocks(self, top_k: int = 5) -> list[dict]:
        """O começo (500 caracteres) das instruções que mais melhoraram a nota."""
        rows = self._conn.execute(
            "SELECT instruction, delta_reward, mutation_strategy FROM experiences "
            "WHERE delta_reward > 0 AND instruction != '' ORDER BY delta_reward DESC LIMIT ?",
            (top_k,),
        )
        return [{**row, "instruction": row["instruction"][:500]} for row in rows]
