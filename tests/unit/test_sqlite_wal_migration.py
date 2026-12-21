from __future__ import annotations

import importlib.util
import sqlite3
from pathlib import Path


SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "dev" / "migrate_sqlite_wal.py"
SPEC = importlib.util.spec_from_file_location("migrate_sqlite_wal", SCRIPT)
assert SPEC is not None and SPEC.loader is not None
migrate_sqlite_wal = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(migrate_sqlite_wal)

DOCTOR_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "jarvis_doctor.py"
DOCTOR_SPEC = importlib.util.spec_from_file_location("jarvis_doctor", DOCTOR_SCRIPT)
assert DOCTOR_SPEC is not None and DOCTOR_SPEC.loader is not None
jarvis_doctor = importlib.util.module_from_spec(DOCTOR_SPEC)
DOCTOR_SPEC.loader.exec_module(jarvis_doctor)


def test_migration_discovers_db_extensions_and_dry_run_is_read_only(tmp_path: Path):
    data = tmp_path / "data"
    data.mkdir()
    db_path = data / "legacy.db"
    sqlite_path = data / "current.sqlite"
    ignored_path = data / "not-sqlite.txt"
    for path in (db_path, sqlite_path):
        with sqlite3.connect(path) as conn:
            conn.execute("CREATE TABLE sample (value TEXT)")
    ignored_path.write_text("not a database", encoding="utf-8")

    assert migrate_sqlite_wal.iter_data_databases(data) == [sqlite_path, db_path]
    assert jarvis_doctor.sqlite_db_paths(data) == [sqlite_path, db_path]
    result = migrate_sqlite_wal.migrate_database(db_path)

    assert result["ok"] is True
    assert result["mode"] == "delete"
    assert result["would_change"] == "wal"
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "delete"


def test_migration_verifies_then_enables_wal(tmp_path: Path):
    db_path = tmp_path / "legacy.db"
    with sqlite3.connect(db_path) as conn:
        conn.execute("CREATE TABLE sample (value TEXT)")
        conn.execute("INSERT INTO sample VALUES ('preserved')")

    result = migrate_sqlite_wal.migrate_database(db_path, apply=True)

    assert result == {
        "path": str(db_path),
        "ok": True,
        "mode": "wal",
        "changed": True,
    }
    with sqlite3.connect(db_path) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("SELECT value FROM sample").fetchone()[0] == "preserved"


def test_persistent_legacy_store_initializers_enable_wal(tmp_path: Path):
    from jarvis_one.core.execution_tracer import ExecutionTracer
    from jarvis_one.core.governance import GovernanceEngine
    from jarvis_one.core.reflexion_memory import ReflexionMemory
    from jarvis_one.core.state_persistence import StatePersistence
    from jarvis_one.memory.episodic_store import EpisodicStore
    from jarvis_one.memory.memory_decision_engine import MemoryDecisionEngine
    from jarvis_one.memory.procedural_store import ProceduralStore
    from jarvis_one.memory.unified_memory import UnifiedMemory
    from jarvis_one.memory.working_memory import WorkingMemory

    initializers = (
        (StatePersistence, "_init_db", "_db_path"),
        (ReflexionMemory, "_init_db", "db_path"),
        (GovernanceEngine, "_init_db", "_db_path"),
        (ExecutionTracer, "_init_trace_db", "_db_path"),
        (WorkingMemory, "_init_db", "_db_path"),
        (UnifiedMemory, "_init_recall_db", "recall_db_path"),
        (MemoryDecisionEngine, "_init_db", "_db_path"),
        (ProceduralStore, "_init_db", "_db_path"),
        (EpisodicStore, "_init_temporal_db", "_db_path"),
    )
    for index, (store_type, initializer, path_attribute) in enumerate(initializers):
        path = tmp_path / f"store-{index}.db"
        store = store_type.__new__(store_type)
        setattr(store, path_attribute, str(path) if path_attribute == "db_path" else path)
        getattr(store, initializer)()

        with sqlite3.connect(path) as conn:
            assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal", store_type.__name__

        for connection_name in ("conn",):
            connection = getattr(store, connection_name, None)
            if connection is not None:
                connection.close()
