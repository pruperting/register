"""Disposable, local SQLite read-through index. Markdown remains authoritative.

Derived JSON values and bounded search text are cached. File fingerprints include ctime/inode as well as
mtime/size (Syncthing can preserve mtimes). Missing/changed files are never
served from a previous fingerprint. A broken/unavailable index is a cache miss.
"""
import contextlib
import json
import logging
import os
from pathlib import Path
import sqlite3
import threading

logger = logging.getLogger(__name__)
# Bump whenever the meaning of cached values changes.
VERSION = 2
_local = threading.local()


def enabled():
    return bool(os.environ.get("REGISTER_INDEX_PATH", "").strip()) and not getattr(_local, "bypass", False)


@contextlib.contextmanager
def authoritative():
    """Explicit import/export must consult the original evidence, not SQLite."""
    previous = getattr(_local, "bypass", False)
    _local.bypass = True
    try:
        yield
    finally:
        _local.bypass = previous



def fingerprint(path):
    try:
        st = path.stat()
        return stat_fingerprint(st)
    except OSError:
        return None


def stat_fingerprint(st):
    return [st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns]


@contextlib.contextmanager
def batch():
    """Reuse a connection per thread during a scan; never hold a write transaction."""
    if not enabled() or hasattr(_local, "connection"):
        yield
        return
    conn = None
    try:
        path = Path(os.environ["REGISTER_INDEX_PATH"])
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(path, timeout=1, isolation_level=None)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("""CREATE TABLE IF NOT EXISTS cache (
            version INTEGER NOT NULL, vault TEXT NOT NULL, namespace TEXT NOT NULL,
            key TEXT NOT NULL, fingerprint TEXT NOT NULL, value TEXT NOT NULL,
            PRIMARY KEY (version, vault, namespace, key))""")
    except (OSError, sqlite3.Error) as exc:
        logger.warning("Register index unavailable; reading Markdown: %s", exc)
        if conn:
            conn.close()
        conn = None
    _local.connection = conn
    try:
        yield
    finally:
        del _local.connection
        if conn:
            conn.close()


def _identity(vault, namespace, key):
    return (VERSION, str(Path(vault).resolve()), namespace, str(key))


def lookup(vault, namespace, key, stamp):
    if stamp is None or not enabled():
        return None
    with batch():
        conn = _local.connection
        if conn is not None:
            try:
                row = conn.execute(
                    "SELECT value FROM cache WHERE version=? AND vault=? AND namespace=? AND key=? AND fingerprint=?",
                    (*_identity(vault, namespace, key), json.dumps(stamp, sort_keys=True))).fetchone()
                return (row[0] if namespace == "search_text" else json.loads(row[0])) if row else None
            except (sqlite3.Error, ValueError):
                logger.warning("Register index read failed; reading Markdown")
    return None


def lookup_files(vault, namespace, files):
    """Batch-read a bounded group of file entries by already observed stats."""
    if not files or not enabled():
        return {}
    stamps = {str(path.relative_to(vault)): json.dumps([stamp, None]) for path, stamp in files}
    with batch():
        conn = _local.connection
        if conn is None:
            return {}
        try:
            placeholders = ",".join("?" for _ in stamps)
            rows = conn.execute(
                f"SELECT key, fingerprint, value FROM cache WHERE version=? AND vault=? AND namespace=? AND key IN ({placeholders})",
                (VERSION, str(Path(vault).resolve()), namespace, *stamps))
            return {key: (value if namespace == "search_text" else json.loads(value))
                    for key, stamp, value in rows if stamp == stamps[key]}
        except (ValueError, sqlite3.Error):
            return {}



def has_file(vault, namespace, path, extra=None):
    """Warm-up checks only the key, not the potentially large cached payload."""
    before = fingerprint(path)
    if before is None or not enabled():
        return False
    with batch():
        conn = _local.connection
        if conn is None:
            return False
        try:
            row = conn.execute(
                "SELECT 1 FROM cache WHERE version=? AND vault=? AND namespace=? AND key=? AND fingerprint=?",
                (*_identity(vault, namespace, path.relative_to(vault)),
                 json.dumps([before, extra], sort_keys=True))).fetchone()
            return row is not None and fingerprint(path) == before
        except sqlite3.Error:
            return False



def save(vault, namespace, key, stamp, value):
    if stamp is None or value is None or not enabled():
        return
    try:
        payload = value if namespace == "search_text" else json.dumps(value, ensure_ascii=False)
    except (ValueError, TypeError):
        # YAML dates and other non-JSON metadata are read directly instead.
        return
    with batch():
        conn = _local.connection
        if conn is not None:
            try:
                conn.execute("INSERT OR REPLACE INTO cache VALUES (?, ?, ?, ?, ?, ?)",
                    (*_identity(vault, namespace, key), json.dumps(stamp, sort_keys=True), payload))
            except sqlite3.Error:
                logger.warning("Register index write failed; continuing without cache")


def file_value(vault, namespace, path, read, extra=None):
    """Cache only stable reads, and never cache failures."""
    if not enabled():
        return read()
    before = fingerprint(path)
    stamp = [before, extra] if before is not None else None
    key = str(path.relative_to(vault))
    hit = lookup(vault, namespace, key, stamp)
    if hit is not None and fingerprint(path) == before:
        return hit
    value = read()
    if before is not None and fingerprint(path) == before:
        save(vault, namespace, key, stamp, value)
    return value


def prune(vault):
    """Remove entries for disappeared files/projects; do not touch Markdown."""
    if not enabled():
        return
    with batch():
        conn = _local.connection
        if conn is None:
            return
        try:
            root = str(Path(vault).resolve())
            for namespace, key in conn.execute(
                    "SELECT namespace, key FROM cache WHERE version=? AND vault=?", (VERSION, root)).fetchall():
                if namespace == "publication":
                    exists = (Path(vault) / "projects" / key).is_dir() or (Path(vault) / "projects/archive" / key).is_dir()
                else:
                    exists = (Path(vault) / key).is_file()
                if not exists:
                    conn.execute("DELETE FROM cache WHERE version=? AND vault=? AND namespace=? AND key=?",
                                 (VERSION, root, namespace, key))
        except sqlite3.Error:
            logger.warning("Register index pruning failed")


def reset(vault):
    """Clear this vault's derived index; no file deletion and no new AI calls."""
    if enabled():
        with batch():
            conn = _local.connection
            if conn is None:
                return False
            try:
                conn.execute("DELETE FROM cache WHERE vault=?", (str(Path(vault).resolve()),))
            except sqlite3.Error:
                return False
    return True
