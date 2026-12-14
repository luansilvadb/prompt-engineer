import json
import time
from unittest.mock import patch

from src.experience_store import Experience, SqliteExperienceStore, hash_instruction


def test_experience_model():
    exp = Experience(
        skill_hash="hash1",
        mutation_strategy="mut_strat",
        delta_reward=0.5,
        absolute_reward=1.5,
        feedback="This is a feedback",
        timestamp=100.0,
        parent_instruction_hash="hash0",
        instruction="new inst",
        parent_instruction="old inst"
    )

    store = SqliteExperienceStore(db_path=":memory:")
    store.add(exp)
    assert store.experiences == [exp]


def test_experience_without_timestamp_is_from_now():
    before = time.time()
    assert Experience("h", "s", 0.0, 0.0, "f").timestamp >= before


def test_import_of_the_old_json_lines_log(tmp_path):
    good = {"skill_hash": "h", "mutation_strategy": "s", "delta_reward": 0.1, "absolute_reward": 0.5, "feedback": "f"}
    log = tmp_path / "experience_log.jsonl"
    log.write_text(json.dumps({**good, "timestamp": 5.0, "campo_antigo": 1}) + "\n\n{quebrado\n{}\n", encoding="utf-8")
    with patch("src.experience_store.EXPERIENCES_DIR", tmp_path):
        store = SqliteExperienceStore(db_path=":memory:")
    assert store.experiences == [Experience(**good, timestamp=5.0)]
    assert not log.exists()
    assert (tmp_path / "experience_log.jsonl.bak").exists()


def test_hash_instruction():
    text = "   This is a test instruction.   "
    h1 = hash_instruction(text)
    h2 = hash_instruction("This is a test instruction.")
    assert h1 == h2
    assert len(h1) == 16

def test_experience_store_lifecycle(tmp_path):
    db_path = tmp_path / "test.db"
    with patch("src.experience_store.DB_PATH", db_path):
        store = SqliteExperienceStore(max_experiences=3)

        # Test initial state
        assert len(store.experiences) == 0

        exp1 = Experience("h1", "strat1", 0.1, 1.1, "feedback one", timestamp=time.time())
        exp2 = Experience("h2", "strat2", 0.2, 1.2, "feedback two", timestamp=time.time())
        exp3 = Experience("h3", "strat1", 0.3, 1.3, "feedback three", timestamp=time.time())
        exp4 = Experience("h4", "strat3", 0.4, 1.4, "feedback four", timestamp=time.time())

        store.add(exp1)
        store.add(exp2)
        store.add(exp3)
        assert len(store.experiences) == 3

        # Adding exp4 should truncate the oldest one (exp1) because max_experiences=3
        store.add(exp4)
        assert len(store.experiences) == 3
        # SQLite returns newest first (ORDER BY timestamp DESC): [h4, h3, h2]
        assert store.experiences[0].skill_hash == "h4"
        assert store.experiences[2].skill_hash == "h2"

        # Save to disk
        store.save()
        store.close()

        # Load from disk in a new store
        store2 = SqliteExperienceStore(max_experiences=3)
        assert len(store2.experiences) == 3
        assert store2.experiences[0].skill_hash == "h4"
        assert store2.experiences[2].skill_hash == "h2"
        store2.close()
