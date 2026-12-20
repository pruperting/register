"""Bounded literal search of active project files using a disposable text index."""
from datetime import date
import re
import stat as _stat
from itertools import islice
import register
import vault_index

EXTENSIONS = {".md", ".markdown", ".txt"}
MAX_FILE_BYTES = 1024 * 1024
MAX_FILES = 2500
MAX_RESULTS = 100


def available_projects():
    root = register.VAULT_PATH / "projects"
    if not root.is_dir():
        return []
    return sorted((p.name for p in root.iterdir()
                   if p.is_dir() and not p.is_symlink() and not p.name.startswith("_")
                   and p.name != "archive"), key=str.casefold)


def _documents(project_name="", kind="", modified_from="", modified_to=""):
    root = register.VAULT_PATH / "projects"
    examined = 0
    for name in available_projects():
        if project_name and name != project_name:
            continue
        project = root / name
        for path in sorted(project.rglob("*")):
            if examined >= MAX_FILES:
                return
            if path.suffix.lower() not in EXTENSIONS:
                continue
            if any(part.startswith(".") for part in path.relative_to(project).parts):
                continue
            if kind == "markdown" and path.suffix.lower() == ".txt":
                continue
            if kind == "text" and path.suffix.lower() != ".txt":
                continue
            try:
                stat = path.lstat()
                if not _stat.S_ISREG(stat.st_mode) or stat.st_size > MAX_FILE_BYTES:
                    continue
                if modified_from or modified_to:
                    day = date.fromtimestamp(stat.st_mtime).isoformat()
                    if (modified_from and day < modified_from) or (modified_to and day > modified_to):
                        continue
            except (OSError, ValueError, OverflowError):
                continue
            examined += 1
            yield name, path, vault_index.stat_fingerprint(stat)


def _content(path):
    def read():
        try:
            return path.read_text(encoding="utf-8")
        except (UnicodeError, OSError):
            return None
    return vault_index.file_value(register.VAULT_PATH, "search_text", path, read)


def warm_index():
    if vault_index.enabled():
        with vault_index.batch():
            for _, path, _ in _documents():
                if not vault_index.has_file(register.VAULT_PATH, "search_text", path):
                    _content(path)


def search(query: str, project="", kind="", modified_from="", modified_to=""):
    query = (query or "").strip()
    if not query or len(query) > 120:
        return []
    pattern = re.compile(re.escape(query), re.IGNORECASE)
    root = register.VAULT_PATH / "projects"
    results = []
    with vault_index.batch():
        docs = iter(_documents(project, kind, modified_from, modified_to))
        # Avoid one SQL round-trip per file. Bound memory even for large notes.
        while group := list(islice(docs, 64)):
            hits = vault_index.lookup_files(register.VAULT_PATH, "search_text",
                                            [(path, stamp) for _, path, stamp in group])
            for name, path, stamp in group:
                key = str(path.relative_to(register.VAULT_PATH))
                content = hits.get(key)
                if content is None:
                    content = _content(path)
                if content is None:
                    continue
                for match in pattern.finditer(content):
                    left = max(0, match.start() - 90)
                    right = min(len(content), match.end() + 90)
                    before = " ".join(content[left:match.start()].split())
                    matched = content[match.start():match.end()]
                    after = " ".join(content[match.end():right].split())
                    results.append({
                        "project": name,
                        "file": str(path.relative_to(root.parent)),
                        "line": content.count("\n", 0, match.start()) + 1,
                        "before": ("…" if left else "") + before,
                        "match": matched,
                        "after": after + ("…" if right < len(content) else ""),
                    })
                    if len(results) >= MAX_RESULTS:
                        return results
    return results
