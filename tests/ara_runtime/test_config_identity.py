import hashlib
import importlib.util
import json
import shutil
import sqlite3
from pathlib import Path

import pytest

from ara_mcp.ara_runtime.config import RuntimeConfig
from ara_mcp.ara_runtime.identity import IdentityStore


REAL_IDENTITY = Path("/home/byron/sensorium-lab.8mcAPXiR/nativitas-arae.GfCAEJQN/nativitas-arae-r1")
MECHANISMS = {
    "IDENTITAS", "PERSONALITAS", "FORMA", "VOX", "CREDENTIA",
    "AXIOLOGIA", "ANIMUS", "VOLUNTAS", "MEMORIA", "REFLEXIO",
}


def tree(tmp_path: Path) -> Path:
    root = tmp_path / "identity"
    shutil.copytree(REAL_IDENTITY, root)
    return root


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_ara(root: Path):
    spec = importlib.util.spec_from_file_location("fixture_ara", root / "ara.py")
    module = importlib.util.module_from_spec(spec)
    assert spec.loader
    spec.loader.exec_module(module)
    return module


def test_config_defaults_follow_current_local_markers():
    cfg = RuntimeConfig.from_env({"HOME": "/home/byron"})
    assert cfg.api_host == "127.0.0.1"
    assert cfg.api_port == 8134
    assert cfg.conversation_model == "lilith-stheno:8b"
    assert cfg.vision_model == "qwen2.5vl:3b"
    assert cfg.raw_retention_days == 7
    assert cfg.appearance_enabled is True
    assert cfg.identity_root == REAL_IDENTITY
    assert cfg.runtime_db == Path("/home/byron/.config/ara_mcp/ara.db")


def test_config_accepts_explicit_overrides(tmp_path):
    cfg = RuntimeConfig.from_env({
        "HOME": str(tmp_path),
        "ARA_IDENTITY_ROOT": str(tmp_path / "identity"),
        "ARA_HISTORICAL_MEMORY_ROOT": str(tmp_path / "memory"),
        "ARA_RUNTIME_DB": str(tmp_path / "runtime.db"),
        "ARA_MEDIA_ROOT": str(tmp_path / "media"),
        "ARA_OLLAMA_URL": "http://127.0.0.1:21434",
        "ARA_COMFY_URL": "http://127.0.0.1:28188",
        "ARA_TTS_URL": "http://127.0.0.1:18133",
        "ARA_LOCAL_MODEL": "model:test",
        "ARA_LOCAL_VISION_MODEL": "vision:test",
        "ARA_RUNTIME_PORT": "18134",
        "ARA_RAW_RETENTION_DAYS": "3",
        "ARA_APPEARANCE_ENABLED": "false",
    })
    assert cfg.identity_root == (tmp_path / "identity").resolve()
    assert cfg.historical_memory_root == (tmp_path / "memory").resolve()
    assert cfg.api_port == 18134
    assert cfg.raw_retention_days == 3
    assert cfg.appearance_enabled is False


def test_verify_projects_exact_identity_and_keeps_ledger_read_only(tmp_path):
    root = tree(tmp_path)
    database = root / "state" / "ara.sqlite3"
    before = sha(database)
    first = IdentityStore(root).verify()
    second = IdentityStore(root).verify()
    assert first == second
    assert first.projection["name"] == "Ara"
    assert set(first.projection) == {
        "name", "alias", "profile", "capabilities", "authority", "GEN14_INTERLOCK"
    }
    assert set(first.projection["profile"]) == MECHANISMS
    assert first.projection["authority"] == "NONE"
    assert first.projection["GEN14_INTERLOCK"] == "KEEP_CLOSED"
    assert first.events >= 1
    assert len(first.head) == len(first.source_sha256) == 64
    assert sha(database) == before


def test_verify_refuses_changed_manifest_asset(tmp_path):
    root = tree(tmp_path)
    (root / "sources" / "TESTAMENTUM-001.md").write_text("changed")
    with pytest.raises(ValueError, match="SOURCE_MISMATCH"):
        IdentityStore(root).verify()


def test_verify_refuses_source_manifest_drift(tmp_path):
    root = tree(tmp_path)
    source_manifest = root / "SOURCE.sha256"
    source_manifest.write_text(source_manifest.read_text().replace("README.md", "missing.md"))
    with pytest.raises(ValueError, match="SOURCE_MANIFEST"):
        IdentityStore(root).verify()


def test_verify_refuses_changed_chain_hash(tmp_path):
    root = tree(tmp_path)
    with sqlite3.connect(root / "state" / "ara.sqlite3") as db:
        db.execute("UPDATE events SET hash=? WHERE seq=0", ("f" * 64,))
    with pytest.raises(ValueError, match="CHAIN_HASH_MISMATCH"):
        IdentityStore(root).verify()


def test_verify_refuses_reserved_identity_override(tmp_path):
    root = tree(tmp_path)
    ara = load_ara(root)
    with sqlite3.connect(root / "state" / "ara.sqlite3") as db:
        previous = db.execute("SELECT hash FROM events ORDER BY seq DESC LIMIT 1").fetchone()[0]
        body = {"field": "IDENTITAS", "value": {"name": "Other"}, "reason": "test", "actor": "operator"}
        stamp = "2026-12-04T00:00:00+00:00"
        event_hash = ara.event_hash(1, previous, "PROFILE_UPDATE", body, stamp)
        db.execute("INSERT INTO events VALUES(?,?,?,?,?,?)", (1, previous, "PROFILE_UPDATE", ara.canonical(body), stamp, event_hash))
    with pytest.raises(ValueError, match="FIELD_NOT_EDITABLE_R1"):
        IdentityStore(root).verify()


def test_missing_ledger_fails_closed_but_health_remains_available(tmp_path):
    root = tree(tmp_path)
    (root / "state" / "ara.sqlite3").unlink()
    store = IdentityStore(root)
    with pytest.raises(ValueError, match="DATABASE_NOT_FOUND"):
        store.verify()
    health = store.health()
    assert health["ok"] is False
    assert health["usable"] is False
    assert "snapshot" not in health
    assert "DATABASE_NOT_FOUND" in health["error"]


def test_projection_cannot_be_mutated(tmp_path):
    snapshot = IdentityStore(tree(tmp_path)).verify()
    with pytest.raises(TypeError):
        snapshot.projection["name"] = "Other"
    with pytest.raises(TypeError):
        snapshot.projection["profile"]["FORMA"] = {}
