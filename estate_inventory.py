"""Local, derived inventory. Never write project metadata or checkpoint evidence."""
import hashlib
import ipaddress
import json
import logging
import os
import re
import secrets
import tempfile
import threading
from datetime import datetime
from urllib.parse import urlsplit

import register

MARK = "<!-- register-managed:estate-v1 -->"
STATE = ".register-estate-v1.json"
NOTE = "Register Estate Inventory.md"
LOCK = threading.RLock()
TOKEN = secrets.token_hex(24)
PRIVATE = tuple(map(ipaddress.ip_network, ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")))
FLAGS = ("Unsupported URL or embedded credentials omitted", "Shared endpoint", "Missing hardware",
         "Retired hardware assigned", "Dependency unavailable", "URL host differs from assignment")


def read(path):
    if path.is_symlink():
        raise ValueError("Symbolic link blocked")
    return path.read_text(encoding="utf-8") if path.exists() else ""


def write(path, text):
    if path.is_symlink():
        raise ValueError("Symbolic link blocked")
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8",
                                     prefix=".estate-", delete=False) as f:
        try:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(f.name, path)
        finally:
            if os.path.exists(f.name):
                os.unlink(f.name)


def address(value):
    value = value.strip().lower()
    if re.fullmatch(r"[0-9.]+", value):
        return str(ipaddress.IPv4Address(value))
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,127}", value):
        raise ValueError("Use a hostname or IPv4 address")
    return value


def endpoint(raw):
    # Keep the origin only. Paths, credentials, tokens and query strings stay out.
    try:
        u = urlsplit(raw)
        if u.scheme not in ("http", "https") or u.username is not None or not u.hostname:
            return "", ""
        host = address(u.hostname)
        return f"{u.scheme}://{host}" + (f":{u.port}" if u.port else ""), host
    except ValueError:
        return "", ""


def hints(folder):
    found = set()
    for path in (folder / register.context_name(folder.name), folder / register.summary_name(folder.name)):
        if path.is_symlink() or not path.is_file():
            continue
        with path.open(encoding="utf-8", errors="replace") as f:
            text = f.read(100000)
        if path.name.endswith("_CONTEXT.md"):
            match = re.search(r"(?ms)^STACK\s*\n(.*?)(?=^[A-Z][A-Z_ /-]+$|\Z)", text)
            text = match[1] if match else ""
        for token in re.findall(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])", text):
            try:
                ip = ipaddress.IPv4Address(token)
            except ValueError:
                continue
            if any(ip in net for net in PRIVATE):
                found.add(token)
    return sorted(found)[:12]


def collect(base, hosts, links):
    rows = {}
    for parent, archived in ((base, False), (base / "archive", True)):
        if parent.is_symlink():
            raise ValueError("Unsafe projects directory")
        if archived and not parent.exists():
            continue
        for folder in sorted(parent.iterdir(), key=lambda p:p.name.casefold()):
            name = folder.name
            if name in ("archive","_estate","_unprojected") or name.startswith(".") or not folder.is_dir():
                continue
            if folder.is_symlink() or name in rows or (folder / "_project.md").is_symlink():
                raise ValueError("Duplicate or linked project")
            meta = register.get_meta(name)
            if (folder / "_project.md").exists() and not meta["has_meta"]:
                raise ValueError("Unreadable project metadata")
            url, host = endpoint(meta["url"])
            flags = [FLAGS[0]] if meta["url"] and not url else []
            rows[name] = dict(archived=archived or meta["archived"], url=url, host=host,
                              group=meta["homer_group"], title=meta["homer_name"] or name,
                              hints=[] if archived else hints(folder), flags=flags,
                              machines=links.get(name, {}).get("machines", []),
                              deps=links.get(name, {}).get("deps", []))
    for name, r in rows.items():
        if r["archived"]:
            continue
        flags = r["flags"]
        if r["url"] and any(n!=name and not o["archived"] and o["url"]==r["url"] for n,o in rows.items()):
            flags.append(FLAGS[1])
        if any(h not in hosts for h in r["machines"]):
            flags.append(FLAGS[2])
        if any(hosts.get(h, {}).get("retired") for h in r["machines"]):
            flags.append(FLAGS[3])
        if any(d not in rows or rows[d]["archived"] for d in r["deps"]):
            flags.append(FLAGS[4])
        if r["machines"] and r["host"] and r["host"] not in r["machines"]:
            flags.append(FLAGS[5])
    return rows


def render(data):
    def clean(s):
        return re.sub(r"([\\`*_\[\]<>|!#])", r"\\\1", " ".join(s.split()))
    lines = [MARK, "# Register estate inventory", "",
             "Generated by Register. Edit hardware and relationships on the estate page.",
             "URLs show origins only. Assignments are confirmed manually. Addresses in project text are suggestions.", "",
             "## Hardware"]
    for key, h in sorted(data["hosts"].items()):
        lines.append("- " + clean(" · ".join(filter(None,[h["label"], key, h["os"], h["spec"],
                             "retired" if h["retired"] else "listed"]))))
    for archived, label in ((False,"Active projects and services"),(True,"Archived projects")):
        lines.extend(["","## "+label])
        for name, r in sorted(data["rows"].items()):
            if r["archived"] != archived:
                continue
            parts = [name, r["title"] if r["title"]!=name else "", r["url"], r["group"]]
            for field, prefix in (("machines","Runs on "),("deps","Depends on "),("flags","Check ")):
                if r[field]:
                    parts.append(prefix+", ".join(r[field]))
            lines.append("- "+clean(" · ".join(filter(None,parts))))
    lines.extend(["","## Recent changes"]+["- "+clean(e) for e in data["history"]])
    return "\n".join(lines)+"\n"


def revision(raw):
    return hashlib.sha256(raw.encode()).hexdigest()


def sync(form=None):
    with LOCK:
        base = register.VAULT_PATH / "projects"
        root = base / "_estate"
        if base.is_symlink() or root.is_symlink() or not base.is_dir():
            raise ValueError("Check vault path")
        path, note = root / STATE, root / NOTE
        raw, previous = read(path), read(note)
        if note.exists() and not previous.startswith(MARK+"\n"):
            raise ValueError("Unmanaged inventory note")
        if previous and not path.exists():
            raise ValueError("Missing inventory state. Restore the JSON file before continuing.")
        old = json.loads(raw) if path.exists() else dict(version=1, hosts={}, links={}, rows={}, history=[])
        if old["version"]!=1:
            raise ValueError("Unknown state version")
        if previous and previous != render(old) and revision(previous) != old.get("prior_note_hash"):
            raise ValueError("Inventory note edited outside Register. Preserve edits then move the note aside.")
        hosts, links = old["hosts"].copy(), old["links"].copy()
        if form is not None and form["rev"]!=revision(raw):
            raise ValueError("Inventory changed. Reload before saving.")
        if form is not None and form["action"]=="hardware":
            key = address(form["address"])
            h = {k:" ".join(form.get(k,"").split()) for k in ("label","os","spec")}
            if not h["label"] or any(len(v)>180 for v in h.values()):
                raise ValueError("Supply a name and keep fields under 180 characters")
            if form.get("original","") != (key if key in hosts else ""):
                raise ValueError("Edit existing hardware using its own row")
            hosts[key] = dict(h, retired=form.get("retired")=="on")
        rows = collect(base, hosts, links)
        if not rows and old["rows"]:
            raise ValueError("Empty scan. Previous inventory retained.")
        if form is not None and form["action"]=="links":
            name = form["project"]
            machines, deps = sorted(set(form.getlist("machines"))), sorted(set(form.getlist("deps")))
            if name not in rows or set(machines)-hosts.keys() or set(deps)-rows.keys() or name in deps:
                raise ValueError("Unknown or self reference")
            links[name] = dict(machines=machines, deps=deps)
            rows = collect(base, hosts, links)
        events = []
        for key,h in hosts.items():
            if old["hosts"].get(key)!=h:
                events.append(("Hardware added · " if key not in old["hosts"] else "Hardware updated · ")+key)
        if not raw:
            events.append(f"Baseline · {len(rows)} projects")
        else:
            for name in sorted(set(old["rows"])|set(rows)):
                before, after = old["rows"].get(name), rows.get(name)
                if before==after:
                    continue
                if after is None:
                    message = "Missing from scan"
                elif before is None:
                    message = "Added to inventory"
                elif before["archived"]!=after["archived"]:
                    message = "Archived" if after["archived"] else "Restored"
                else:
                    message = "Updated " + ", ".join(k for k in after if after[k]!=before.get(k))
                events.append(name+" · "+message)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        data = dict(version=1, hosts=hosts, links=links, rows=rows,
                    history=([stamp+" · "+e for e in events]+old["history"])[:100])
        md = render(data)
        data["prior_note_hash"] = revision(previous) if previous != md else old.get("prior_note_hash","")
        body = json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2)+"\n"
        root.mkdir(exist_ok=True)
        if read(path)!=raw or read(note)!=previous:
            raise ValueError("Concurrent inventory edit")
        if raw!=body:
            write(path, body)
        if previous!=md:
            write(note, md)
        return dict(data, rev=revision(body))


# Linux inotify on the local Docker bind mount. No polling or extra dependencies.
import ctypes
import select
import struct
import time

_EVENT = struct.Struct("iIII")
_CLOSE_WRITE, _MOVED_FROM, _MOVED_TO = 8, 64, 128
_CREATE, _DELETE, _DELETE_SELF, _MOVE_SELF = 256, 512, 1024, 2048
_OVERFLOW, _IGNORED, _ISDIR = 16384, 32768, 0x40000000
_MASK = _CLOSE_WRITE | _MOVED_FROM | _MOVED_TO | _CREATE | _DELETE | _DELETE_SELF | _MOVE_SELF
watch_error = ""
refresh_error = ""


def _watch_set(vault):
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC | os.O_NONBLOCK)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1 failed")
    targets = {}

    def add(path, kind):
        if path.is_symlink() or not path.is_dir():
            return
        wd = libc.inotify_add_watch(fd, os.fsencode(path), _MASK)
        if wd < 0:
            if not path.exists():
                return
            raise OSError(ctypes.get_errno(), "inotify_add_watch failed")
        targets[wd] = (kind, path.name)

    try:
        add(vault, "vault")
        base = vault / "projects"
        for parent in (base, base / "archive"):
            if base.is_symlink() or parent.is_symlink() or not parent.is_dir():
                continue
            add(parent, "list")
            for folder in parent.iterdir():
                if folder.name not in ("archive","_estate","_unprojected") and not folder.name.startswith("."):
                    add(folder, "project")
        if not targets:
            raise ValueError("No vault to watch")
        return fd, targets
    except Exception:
        os.close(fd)
        raise


def _relevant(buf, targets):
    pos = 0
    while pos < len(buf):
        wd, mask, _, length = _EVENT.unpack_from(buf, pos)
        pos += _EVENT.size
        name = os.fsdecode(buf[pos:pos+length].split(b"\0", 1)[0])
        pos += length
        if mask & (_OVERFLOW | _IGNORED | _DELETE_SELF | _MOVE_SELF):
            return True
        kind, project = targets.get(wd, ("", ""))
        if kind == "vault" and name == "projects":
            return True
        if kind == "list" and mask & _ISDIR and name not in ("_estate", "_unprojected") and not name.startswith("."):
            return True
        if kind == "project" and mask & (_MASK ^ _CREATE) and name in (
                "_project.md", register.context_name(project), register.summary_name(project)):
            return True
    return False


def _refresh():
    global refresh_error
    for delay in (0, 1, 3):
        if delay:
            time.sleep(delay)
        try:
            sync()
            refresh_error = ""
            return
        except Exception:
            if delay == 3:
                refresh_error = "Refresh failed. Displaying the last saved inventory. Check Register logs."
                logging.exception("Estate refresh failed")


def _watch(vault):
    global watch_error
    try:
        while True:
            fd, targets = _watch_set(vault)
            try:
                # Arm before collecting so edits during the scan remain queued.
                _refresh()
                events = select.poll()
                events.register(fd, select.POLLIN)
                while True:
                    events.poll()
                    if _relevant(os.read(fd, 65536), targets):
                        # Coalesce related writes, then rebuild watches for moves/new projects.
                        time.sleep(0.6)
                        break
            finally:
                os.close(fd)
    except Exception:
        watch_error = "Automatic updates unavailable. Use Refresh and check Register logs."
        logging.exception("Estate change listener stopped")
        _refresh()


def start_watcher():
    threading.Thread(target=_watch, args=(register.VAULT_PATH,), name="estate-events", daemon=True).start()


def snapshot():
    with LOCK:
        root = register.VAULT_PATH / "projects" / "_estate"
        if root.is_symlink() or root.parent.is_symlink():
            raise ValueError("Invalid estate path")
        raw = read(root / STATE)
        if not raw:
            return sync()
        return dict(json.loads(raw), rev=revision(raw))


def weekly_flags(vault, changed):
    # Only allow fixed labels for already included project names. No host details.
    try:
        root = vault / "projects" / "_estate"
        if root.is_symlink():
            return ""
        rows = json.loads(read(root / STATE) or "{}").get("rows", {})
        notes = []
        for name in changed:
            flags = [f for f in FLAGS if f in rows.get(name,{}).get("flags",[])]
            if flags:
                notes.append(name+" · "+", ".join(flags))
        return ("\nLocal inventory checks (possible documentation issues only, not evidence of outages or changes; proxies may explain differences)\n"+
                "\n".join(notes)[:2400]+"\n") if notes else ""
    except Exception:
        return ""


def install(app):
    from flask import render_template, request, redirect, url_for, Response

    @app.route("/estate", methods=["GET","POST"])
    def estate_page():
        form = request.form if request.method=="POST" else None
        if form is not None and not secrets.compare_digest(form.get("token","").encode(), TOKEN.encode()):
            return "Reload the inventory and try again.", 403
        global refresh_error
        try:
            if form is None:
                data = snapshot()
            elif form.get("action")=="refresh":
                sync()
                refresh_error = ""
                return redirect(url_for("estate_page"), code=303)
            else:
                data = sync(form)
                refresh_error = ""
        except Exception as exc:
            logging.exception("Estate inventory unavailable")
            msg = str(exc) if type(exc) is ValueError and form is not None else "Check the Register logs and vault permissions."
            return Response("Estate inventory could not refresh. "+msg, status=409, mimetype="text/plain")
        if form is not None:
            return redirect(url_for("estate_page", saved=1), code=303)
        rows = data["rows"]
        active = {n:r for n,r in rows.items() if not r["archived"]}
        candidates = {}
        for n,r in active.items():
            for key in set(r["hints"]+([r["host"]] if r["host"] else [])):
                if key not in data["hosts"]:
                    candidates.setdefault(key, []).append(n)
        endpoints = {}
        for n,r in active.items():
            if r["host"]:
                endpoints.setdefault(r["host"], []).append(n)
        return Response(render_template("estate.html", **data, active=active, endpoints=endpoints,
                        warning=watch_error or refresh_error, candidates=candidates, token=TOKEN, saved=request.args.get("saved")),
                        headers={"Cache-Control":"no-store"})
