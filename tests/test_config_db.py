import pytest
import yaml

from shorts.core import db
from shorts.core.config import load_config
from shorts.core.errors import ConfigError


def test_config_loads(settings, project):
    assert settings.clip.max_seconds == 60
    assert settings.root == project
    assert settings.sources[0].rights == "own"


def test_bad_value_names_key_and_file(project):
    path = project / "config" / "config.yaml"
    cfg = yaml.safe_load(path.read_text())
    cfg["clip"]["max_seconds"] = "lots"
    path.write_text(yaml.safe_dump(cfg))
    with pytest.raises(ConfigError) as err:
        load_config(path)
    assert "clip.max_seconds" in err.value.message
    assert str(path) in err.value.message


def test_unknown_key_rejected(project):
    path = project / "config" / "config.yaml"
    cfg = yaml.safe_load(path.read_text())
    cfg["editor"]["typo_key"] = 1
    path.write_text(yaml.safe_dump(cfg))
    with pytest.raises(ConfigError, match="editor.typo_key"):
        load_config(path)


def test_db_created_with_schema(settings):
    conn = db.connect(settings.db_path)
    assert db.schema_version(conn) == len(db.MIGRATIONS)
    tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {"jobs", "clips", "stage_runs", "uploads", "quota_ledger", "llm_usage", "analytics", "sources_seen"} <= tables
    assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    conn.close()
    # reopening does not re-run migrations
    conn = db.connect(settings.db_path)
    assert db.schema_version(conn) == len(db.MIGRATIONS)
