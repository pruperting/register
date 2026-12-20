"""Regression tests for the disposable index, with SQLite explicitly enabled."""
import os
import sqlite3
from pathlib import Path
import frontmatter
import pytest

import app
import checkpoints as cp
import obsidian_tasks
import project_search
import register as reg
import vault_index


@pytest.fixture
def indexed(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    project = root / "projects" / "Demo"
    (project / "handoffs").mkdir(parents=True)
    db = tmp_path / "data" / "register.db"
    monkeypatch.setenv("REGISTER_INDEX_PATH", str(db))
    monkeypatch.setattr(reg, "VAULT_PATH", root)
    reg.invalidate()
    yield root, project, db
    reg.invalidate()


def write_checkpoint(project, filename, parent="ROOT", state="first", **extra):
    slug = project.name
    text = "## Human summary\n" + state + "\n\n## AI checkpoint\nCTX/2\n" + "\n".join(
        section + "\n" + ("- " + state if section in ("OPEN", "NEXT") else "-")
        for section in cp.SECTIONS)
    meta = dict(type="handoff", checkpoint_version=1, project=slug,
                based_on=parent, created_at="2026-12-20T12:00:00Z", **extra)
    path = project / "handoffs" / filename
    path.write_text(frontmatter.dumps(frontmatter.Post(text, **meta)))
    return cp.parse(meta, text, slug)["id"]


def test_unchanged_files_not_reparsed_and_same_mtime_edits(indexed, monkeypatch):
    root, project, db = indexed
    ref = project / "note.md"
    ref.write_text("---\nproject: Demo\ntitle: Alpha\n---\nReference")
    reg.project_list()
    assert db.is_file()
    original = reg._read
    calls = []
    def counted(path):
        calls.append(path)
        return original(path)
    monkeypatch.setattr(reg, "_read", counted)
    reg.invalidate()
    assert reg.project("Demo")["files"][0]["title"] == "Alpha"
    assert ref not in calls
    st = ref.stat()
    ref.write_text(ref.read_text().replace("Alpha", "Bravo"))
    os.utime(ref, ns=(st.st_atime_ns, st.st_mtime_ns))
    reg.invalidate()
    assert reg.project("Demo")["files"][0]["title"] == "Bravo"
    assert ref in calls
    ref.unlink()
    reg.invalidate()
    assert reg.project("Demo")["file_count"] == 0
    vault_index.prune(root)
    with sqlite3.connect(db) as conn:
        assert conn.execute("SELECT count(*) FROM cache WHERE key LIKE '%note.md'").fetchone()[0] == 0


def test_background_one_scan_and_unchanged_publications(indexed, monkeypatch):
    root, project, db = indexed
    other = root / "projects" / "Other"
    (other / "handoffs").mkdir(parents=True)
    write_checkpoint(project, "one.md")
    write_checkpoint(other, "one.md")
    counts = {"scan": 0, "select": 0}
    original_scan, original_select = reg._scan, cp.select
    def scan():
        counts["scan"] += 1
        return original_scan()
    def select(p):
        counts["select"] += 1
        return original_select(p)
    monkeypatch.setattr(reg, "_scan", scan)
    monkeypatch.setattr(cp, "select", select)
    assert cp.refresh_inventory()["Demo"]["status"] == "generated"
    assert counts == {"scan": 1, "select": 2}
    counts.update(scan=0, select=0)
    assert cp.refresh_inventory()["Other"]["status"] == "fresh"
    assert counts == {"scan": 1, "select": 0}
    response = app.app.test_client().get("/")
    assert response.status_code == 200
    assert "Server-Timing" in response.headers
    assert counts == {"scan": 1, "select": 0}


def test_explicit_export_checks_new_sidecar_before_background_scan(indexed):
    root, project, db = indexed
    head = write_checkpoint(project, "one.md")
    cp.refresh_inventory()
    old = (project / "Demo_CONTEXT.md").read_bytes()
    write_checkpoint(project, "two.md", head, state="next", retired_sidecar=True)
    response = app.app.test_client().get("/api/context/Demo")
    assert response.status_code == 409
    assert "matching retired-knowledge" in response.get_json()["reason"]
    assert (project / "Demo_CONTEXT.md").read_bytes() == old


def test_old_inventory_cannot_overwrite_newer_explicit_import(indexed):
    root, project, db = indexed
    first = write_checkpoint(project, "one.md")
    cp.refresh_inventory()
    old = reg.project("Demo")
    second = write_checkpoint(project, "two.md", first, "second")
    assert cp.publish("Demo")["checkpoint_id"] == second
    cp.display_result(old, force=True)
    assert reg.context_info("Demo")["context_source_digest"] == second


def test_index_reset_preserves_source_and_rebuilds(indexed):
    root, project, db = indexed
    first = write_checkpoint(project, "one.md")
    cp.refresh_inventory()
    before = (project / "handoffs/one.md").read_bytes()
    assert vault_index.reset(root)
    cp.refresh_inventory()
    assert (project / "handoffs/one.md").read_bytes() == before
    assert cp.identity("Demo") == first


def test_search_updates_and_filters(indexed):
    root, project, db = indexed
    ref = project / "reference.txt"
    ref.write_text("literal .* Needle")
    project_search.warm_index()
    assert project_search.search(".*", project="Demo", kind="text")[0]["match"] == ".*"
    assert not project_search.search("Needle", kind="markdown")
    assert not project_search.search("Needle", modified_from="2999-01-01")
    ref.write_text("no longer matching")
    assert not project_search.search("Needle")
    ref.unlink()
    assert not project_search.search("matching")


@pytest.mark.parametrize("note_dir", ["daily", "Daily Notes/nested"])
def test_note_cache_invalidates_on_file_edits_and_membership(indexed, monkeypatch, note_dir):
    monkeypatch.setenv("DAILY_NOTES_DIR", note_dir)
    root, project, db = indexed
    daily = root / note_dir
    daily.mkdir(parents=True)
    note = daily / "2026-12-20.md"
    note.write_text("## Existing projects\n### [[Demo]]\n- [ ] task")
    assert obsidian_tasks.scan()["tasks"][0]["done"] is False
    note.write_text(note.read_text().replace("[ ]", "[x]"))
    assert obsidian_tasks.scan()["tasks"][0]["done"] is True
    assert reg.set_archived("Demo", True)["status"] == "ok"
    assert obsidian_tasks.scan()["unassigned"][0]["project"] is None


def test_broken_db_falls_back_to_markdown(indexed):
    root, project, db = indexed
    db.parent.mkdir()
    db.write_bytes(b"not a SQLite database")
    assert reg.project("Demo")["name"] == "Demo"
