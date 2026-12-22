"""Publish chosen Register projects as tiles in Homer's config.yml.

The vault stays authoritative: a project gets a tile when its _project.md has
both `url` and `homer_group`. Only text between Register's own marker comments
is ever changed, so hand-written tiles, comments and secrets are left alone.
"""
import json
import logging
import os
import re
import threading
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import yaml

import register

logger = logging.getLogger(__name__)
CONFIG_PATH = Path(os.environ.get("HOMER_CONFIG_PATH", "/homer/assets/config.yml"))
# Not under assets/: Homer serves that folder over HTTP and the config holds an API key.
BACKUP_DIR = Path(os.environ.get("HOMER_BACKUP_DIR", "/homer/backups"))
KEEP_BACKUPS = 10
DEFAULT_ICON = "fas fa-cube"
FIELDS = ("url", "description", "homer_group", "homer_name", "homer_icon", "homer_tag")
_BLOCK = re.compile(
    r"^[ \t]*# register:begin (?P<name>[^\r\n]+)\r?\n.*?^[ \t]*# register:end (?P=name)[ \t]*(?:\r?\n|\Z)",
    re.M | re.S)
_LAN_URL = re.compile(
    r"https?://(?:192\.168\.\d+\.\d+|10\.\d+\.\d+\.\d+|172\.(?:1[6-9]|2\d|3[01])\.\d+\.\d+)"
    r"(?::\d+)?(?:/[^\s`)\]>\"'*|,;]*)?")
_lock = threading.Lock()


class HomerError(ValueError):
    pass


def enabled() -> bool:
    return CONFIG_PATH.is_file()


def valid_url(url: str) -> bool:
    try:
        parts = urlsplit(url)
        parts.port
    except ValueError:
        return False
    return (parts.scheme in ("http", "https") and bool(parts.hostname)
            and not parts.username and not parts.password
            and not re.search(r"\s", url))


def _key(url) -> str:
    return str(url or "").strip().rstrip("/").casefold()


def _read() -> str:
    with CONFIG_PATH.open(encoding="utf-8", newline="") as f:
        return f.read()


def _strip(text: str) -> str:
    text = _BLOCK.sub("", text)
    if re.search(r"^[ \t]*# register:(begin|end)\b", text, re.M):
        raise HomerError("a Register marker comment in Homer's config is damaged; fix or remove it")
    return text


def _load(text: str) -> dict:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise HomerError("Homer's config.yml is not valid YAML") from e
    if not isinstance(data, dict) or not isinstance(data.get("services"), list):
        raise HomerError("Homer's config.yml has no services list")
    return data


def _child(node, key):
    if isinstance(node, yaml.MappingNode):
        for k, v in node.value:
            if k.value == key:
                return k, v
    return None, None


def _last_line(node) -> int:
    """Last line holding real content; block end marks overrun into comments."""
    if isinstance(node, yaml.ScalarNode) or not node.value or node.flow_style:
        mark = node.end_mark
        return mark.line - 1 if mark.column == 0 and mark.line > node.start_mark.line else mark.line
    tail = node.value[-1]
    return _last_line(tail[1] if isinstance(tail, tuple) else tail)


def _slots(text: str) -> dict:
    """Group name -> (line to insert after, indent for a new item)."""
    _, services = _child(yaml.compose(text, Loader=yaml.SafeLoader), "services")
    out = {}
    for group in services.value:
        _, name = _child(group, "name")
        key, items = _child(group, "items")
        if name is None or items is None or name.value in out:
            continue
        if isinstance(items, yaml.SequenceNode) and items.value and not items.flow_style:
            out[name.value] = (_last_line(items), items.start_mark.column)
        elif isinstance(items, yaml.ScalarNode) and items.value == "":
            out[name.value] = (key.start_mark.line, key.start_mark.column + 2)
    return out


def _tile(meta: dict, name: str) -> dict:
    tile = {"name": meta["homer_name"] or name, "icon": meta["homer_icon"] or DEFAULT_ICON}
    if meta["description"]:
        tile["subtitle"] = meta["description"]
    if meta["homer_tag"]:
        tile["tag"] = meta["homer_tag"]
    tile.update(url=meta["url"], target="_blank")
    return tile


def render(text: str, wanted: dict) -> tuple[str, dict]:
    """Return new config text and {project: reason} for anything left out."""
    base = _strip(text)
    before = _load(base)
    slots = _slots(base)
    taken = {_key(i.get("url")): str(i.get("name", "")) for g in before["services"]
             for i in (g.get("items") or []) if i.get("url")}
    skipped, inserts = {}, {}
    expected = {g.get("name"): list(g.get("items") or []) for g in before["services"]}
    nl = "\r\n" if "\r\n" in base else "\n"
    for name in sorted(wanted, key=str.casefold):
        meta = wanted[name]
        group = meta["homer_group"]
        if not valid_url(meta["url"]):
            skipped[name] = "needs a full http:// or https:// URL without a password in it"
        elif group not in slots:
            skipped[name] = f"Homer has no usable group called '{group}'"
        elif _key(meta["url"]) in taken:
            skipped[name] = f"Homer already has a tile for this URL ('{taken[_key(meta['url'])]}')"
        else:
            tile = _tile(meta, name)
            taken[_key(meta["url"])] = tile["name"]
            line, col = slots[group]
            pad = " " * col
            body = [f"{pad}# register:begin {name}"]
            for i, (k, v) in enumerate(tile.items()):
                body.append(f"{pad}{'- ' if i == 0 else '  '}{k}: {json.dumps(v, ensure_ascii=False)}")
            body.append(f"{pad}# register:end {name}")
            inserts.setdefault(line, []).extend(body)
            expected[group].append(tile)
    lines = base.splitlines(keepends=True) if nl == "\r\n" else re.findall(r"[^\n]*\n|[^\n]+$", base)
    for line in sorted(inserts, reverse=True):
        if not lines[line].endswith("\n"):
            lines[line] += nl
        lines[line + 1:line + 1] = [row + nl for row in inserts[line]]
    new = "".join(lines)
    # Refuse to write unless the only difference is the tiles we meant to add.
    after = _load(new)
    got = {g.get("name"): list(g.get("items") or []) for g in after["services"]}

    def rest(data):
        return ({k: v for k, v in data.items() if k != "services"},
                [{k: v for k, v in g.items() if k != "items"} for g in data["services"]])
    if got != expected or rest(after) != rest(before):
        raise HomerError("the edited Homer config did not verify; nothing was changed")
    return new, skipped


def _wanted(override: dict | None = None) -> dict:
    projects = [p["name"] for p in register.project_list() if not p["archived"]]
    if not projects:
        raise HomerError("no active projects found; leaving Homer alone")
    out = {}
    for name in projects:
        meta = register.get_meta(name)
        if not meta["has_meta"] and (register.project_dir(name) / "_project.md").exists():
            raise HomerError(f"cannot read {name}'s _project.md; leaving Homer alone")
        if override and name in override:
            meta = {**meta, **override[name]}
        if meta["url"] and meta["homer_group"]:
            out[name] = meta
    return out


def _backup(text: str) -> None:
    BACKUP_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = BACKUP_DIR / f"config-register-{datetime.now():%Y%m%d-%H%M%S-%f}.yml"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
        f.write(text)
    for old in sorted(BACKUP_DIR.glob("config-register-*.yml"))[:-KEEP_BACKUPS]:
        old.unlink()


def sync() -> dict:
    """Bring Homer into line with the vault. Writes only when something changed."""
    if not enabled():
        return {"status": "disabled", "skipped": {}}
    with _lock:
        text = _read()
        new, skipped = render(text, _wanted())
        if new != text:
            if not os.access(CONFIG_PATH, os.W_OK):
                raise HomerError("Register has no permission to write Homer's config.yml")
            _backup(text)
            # In place, not a rename: keeps ownership and single-file bind mounts working.
            with CONFIG_PATH.open("w", encoding="utf-8", newline="") as f:
                f.write(new)
            logger.info("Homer config updated")
    for name, reason in skipped.items():
        logger.warning("Homer tile for %s skipped: %s", name, reason)
    return {"status": "ok", "changed": new != text, "skipped": skipped}


def save(name: str, data: dict) -> dict:
    """Check the tile against Homer first, then store it in the vault and publish."""
    if not enabled():
        raise HomerError("Homer is not connected; set HOMER_HOST_PATH in .env")
    fields = {}
    for field in FIELDS:
        value = data.get(field, "")
        if not isinstance(value, str) or len(value) > 500:
            raise HomerError(f"{field} must be short text")
        fields[field] = " ".join(value.split())
    if fields["homer_name"] == name:
        fields["homer_name"] = ""  # follow later project renames
    if not fields["url"] or not fields["homer_group"]:
        raise HomerError("a URL and a Homer group are both needed")
    _, skipped = render(_read(), _wanted({name: fields}))
    if name in skipped:
        raise HomerError(skipped[name])
    result = register._write_meta(name, **fields)
    return result if result["status"] != "ok" else sync()


def remove(name: str) -> dict:
    """Drop the tile but keep the project's URL and description."""
    result = register._write_meta(name, homer_group="")
    return result if result["status"] != "ok" else sync()


def form(name: str) -> dict:
    """Current values, with suggestions from the project's own summary for blanks."""
    if not enabled():
        return {"status": "disabled"}
    text = _strip(_read())
    config = _load(text)
    meta = register.get_meta(name)
    summary = register.summary_info(name)["summary"]
    values = {f: meta[f] for f in FIELDS}
    if not values["url"]:
        found = _LAN_URL.search(summary)
        values["url"] = found.group(0).rstrip(".:") if found else ""
    values["homer_name"] = values["homer_name"] or name
    values["homer_icon"] = values["homer_icon"] or DEFAULT_ICON
    if not values["homer_tag"] and valid_url(values["url"]):
        host = urlsplit(values["url"]).hostname
        tags = Counter(i["tag"] for g in config["services"] for i in (g.get("items") or [])
                       if i.get("tag") and valid_url(str(i.get("url", "")))
                       and urlsplit(str(i["url"])).hostname == host)
        values["homer_tag"] = tags.most_common(1)[0][0] if tags else ""
    return {"status": "ok", "listed": bool(meta["url"] and meta["homer_group"]),
            "groups": list(_slots(text)), "values": values}
