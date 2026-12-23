"""Project register — Flask app."""
import logging
import re
import secrets
from markupsafe import Markup, escape
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from flask import Flask, render_template, request, jsonify, redirect, url_for, Response
from apscheduler.schedulers.background import BackgroundScheduler
import markdown as _markdown

import register
import context_compactor
import herald_status
import homer_sync
import checkpoints
import retired_knowledge
import obsidian_tasks
import project_search
import vault_index

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)

app = Flask(__name__)
app.secret_key = os.environ.get("SECRET_KEY", "dev-key")
VAULT_NAME = os.environ.get("OBSIDIAN_VAULT_NAME", "Obsidian")
COMPRESS_MAX_MB = int(os.environ.get("COMPRESS_MAX_MB", "20"))

# Owner instructions supplied to every AI context export.
# This is an export-only overlay, not canonical checkpoint evidence.
WORKSPACE_EXPORT_RULE = """WORKSPACE — mandatory owner instructions for all project changes
(Supplied by Register at export time; not part of the immutable checkpoint.)

- Before making changes, back up the existing setup into the project's backups/ directory.
- Keep backups/ excluded from Git and Docker build contexts because backups may contain .env and other sensitive configuration.
- Put downloaded update ZIPs, patches, helper scripts, extracted archives, temporary clones and test copies in a dedicated temporary working directory.
- Create that directory using: WORK="$(mktemp -d /tmp/<project>-work-XXXX)"
- Replace <project> with the actual project name.
- When providing downloadable ZIPs or patches, include instructions to transfer or move them into the temporary workspace before extraction or installation. Do not leave disposable copies in Downloads, the home directory or the deployment directory.
- Installation and update instructions must include cleanup after use, including on failure where safe.
- For shell command sequences, prefer automatic cleanup using: trap 'rm -rf -- "$WORK"' EXIT
- Keep the cleanup scoped to the temporary directory created for that operation. Never delete unrelated files or directories.
- Never leave temporary update ZIPs, patch scripts, *.patch, *.pre-*, *.bak-*, disposable clones or extracted working copies in the home or deployment directory.
- Preserve intentional backups in backups/, persistent project data, configuration, installed applications and files deliberately retained by the owner.
- Apply these instructions whenever generating code, patches, downloadable updates or commands for the owner to execute.
- These are standing owner requirements, not optional suggestions.

--- END REGISTER WORKSPACE RULE ---"""



@app.before_request
def _request_started():
    from flask import g
    g.register_started = time.perf_counter()


@app.after_request
def _request_timing(response):
    from flask import g
    elapsed = (time.perf_counter() - g.register_started) * 1000
    response.headers["Server-Timing"] = f"register;dur={elapsed:.1f}"
    if elapsed >= 500:
        logger.info("slow request %s %s %.0fms", request.method, request.endpoint, elapsed)
    return response


@app.template_filter("markdown")
def markdown_filter(text):
    return _markdown.markdown(text or "", extensions=["extra", "sane_lists"])


@app.template_global()
def obsidian_uri(rel_path: str) -> str:
    return f"obsidian://open?vault={quote(VAULT_NAME)}&file={quote(rel_path)}"


# ── background jobs ─────────────────────────────────────────────────
# Canonical generation reads handoffs only. Explicit legacy bootstrap may
# process larger reference material, so all generation still runs off-request.
_jobs: dict[str, dict] = {}
_lock = threading.Lock()


def _run(key, fn):
    try:
        result, state = fn(), "done"
    except Exception as e:
        logger.exception("job %s failed", key)
        result, state = {"reason": str(e)}, "error"
    with _lock:
        _jobs[key].update(state=state, result=result,
                          elapsed_s=round(time.time() - _jobs[key]["_t0"], 1))




def _job_progress(key, message):
    logger.info("job %s: %s", key, message)
    with _lock:
        if key in _jobs:
            _jobs[key]["progress"] = message
            _jobs[key]["progress_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

def _start(key, fn):
    with _lock:
        cur = _jobs.get(key)
        if cur and cur["state"] == "running":
            return jsonify({"state": "running", "key": key,
                            "started_at": cur["started_at"]}), 409
        _jobs[key] = {"state": "running", "key": key, "_t0": time.time(),
                      "started_at": datetime.now(timezone.utc)
                      .isoformat(timespec="seconds"), "result": None,
                      "progress": "queued"}
    threading.Thread(target=_run, args=(key, fn), daemon=True).start()
    return jsonify({"state": "running", "key": key}), 202


@app.route("/api/jobs")
def jobs():
    with _lock:
        return jsonify({k: dict(v) for k, v in _jobs.items()})


@app.route("/api/jobs/<path:key>")
def job(key):
    with _lock:
        j = _jobs.get(key)
    return (jsonify(dict(j)), 200) if j else (jsonify({"state": "unknown"}), 404)


# ── pages ───────────────────────────────────────────────────────────
@app.route("/")
def index():
    projects = register.project_list()
    active = [p for p in projects if not p["archived"]]
    archived = [p for p in projects if p["archived"]]
    favourites = [p for p in active if p.get("favourite", False)]
    regular = [p for p in active if not p.get("favourite", False)]
    counts: dict[str, int] = {}
    for p in active:
        counts[p["status"] or "unset"] = counts.get(p["status"] or "unset", 0) + 1
    needs_handoff = [p for p in active if p["file_count"] and not p["handoff_count"]]
    return render_template("index.html", active=active, archived=archived,
                           favourites=favourites, regular=regular,
                           checkpoint_max=checkpoints.HARD_MAX_TOKENS,
                           counts=counts, statuses=register.STATUSES,
                           needs_handoff=needs_handoff,
                           unfiled=register.unfiled_groups(),
                           badly_named=[p for p in active if not p["name_ok"]])


@app.route("/tasks")
def tasks_page():
    return render_template("tasks.html", data=obsidian_tasks.dashboard())


@app.route("/api/tasks")
def api_tasks():
    return jsonify(obsidian_tasks.dashboard())


@app.route("/api/obsidian/project-index")
def api_obsidian_project_index():
    return Response(obsidian_tasks.project_index(), mimetype="text/markdown")


@app.route("/search")
def search_page():
    query = request.args.get("q", "")
    filters = {key: request.args.get(key, "") for key in
               ("project", "kind", "modified_from", "modified_to")}
    results = project_search.search(query, **filters)
    return render_template("search.html", query=query, results=results,
                           projects=project_search.available_projects(), filters=filters)


@app.route("/api/search")
def api_search():
    query = request.args.get("q", "")
    filters = {key: request.args.get(key, "") for key in
               ("project", "kind", "modified_from", "modified_to")}
    return jsonify({"query": query, "results": project_search.search(query, **filters)})


_review_token = secrets.token_hex(24)
_review_lock = threading.Lock()
_review_status = ("idle", "")


def _review_parts(raw):
    meta, inventory, sections = {}, [], []
    if raw.startswith("---\n"):
        header, sep, raw = raw[4:].partition("\n---\n")
        if not sep:
            return {}, [], [("Report", ["Could not parse report metadata."])]
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key in ("generated_by", "projects_reviewed"):
                meta[key] = value.strip()
    in_inventory = False
    for line in raw.strip().splitlines():
        line = line.strip()
        if not line:
            in_inventory = False
        elif line == "## Review inventory":
            in_inventory = True
        elif line.startswith(("# ", "## ", "### ")):
            in_inventory = False
            sections.append((line.lstrip("# "), []))
        elif in_inventory:
            inventory.append(line)
        else:
            if not sections:
                sections.append(("Overview", []))
            sections[-1][1].append(line)
    return meta, inventory, sections


@app.template_filter("review_inline")
def review_inline(line):
    # Only allow fixed formatting tags. Report content is untrusted.
    safe = str(escape(line))
    safe = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe)
    return Markup(re.sub(r"`([^`]+)`", r"<code>\1</code>", safe))


@app.route("/review")
def review_page():
    root = register.VAULT_PATH / "projects" / "_estate"
    reviews = sorted((p for p in root.glob("review-????-??-??.md")
                      if re.fullmatch(r"review-\d{4}-\d{2}-\d{2}\.md", p.name)
                      and not p.is_symlink() and p.is_file()), reverse=True)
    latest = reviews[0] if reviews else None
    selected = next((p for p in reviews if p.name == request.args.get("file")), latest)
    try:
        raw = selected.read_text(encoding="utf-8") if selected else ""
    except (OSError, UnicodeError):
        raw = "Could not read this review."
    meta, inventory, sections = _review_parts(raw)
    return Response(render_template("review.html", latest=latest, selected=selected,
        meta=meta, inventory=inventory, sections=sections, reviews=reviews,
        today=datetime.now().date().isoformat(), status=_review_status,
        token=_review_token, profile_exists=(root / "Rupert.md").is_file()),
        headers={"Cache-Control": "no-store"})


@app.post("/review/run")
def run_review():
    if not secrets.compare_digest(request.form.get("token", "").encode(), _review_token.encode()):
        return "Reload the review page and try again.", 403
    if _reserve_review():
        try:
            threading.Thread(target=_perform_review, daemon=True).start()
        except Exception:
            _review_lock.release()
            raise
    return redirect(url_for("review_page"), code=303)


@app.route("/api/profile")
def owner_profile_download():
    """Portable profile only: never expose its internal progress manifest."""
    from owner_profile import paths
    path, _, _ = paths(register.VAULT_PATH)
    try:
        payload = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return jsonify({"status": "error", "reason": "profile not bootstrapped"}), 404
    except (OSError, UnicodeError):
        return jsonify({"status": "error", "reason": "profile could not be read"}), 500
    headers = {"Cache-Control": "no-store"}
    if request.args.get("download") == "1":
        headers["Content-Disposition"] = 'attachment; filename="Rupert.md"'
    return Response(payload, mimetype="text/plain", headers=headers)


@app.route("/archive")
def archive_page():
    projects = [p for p in register.project_list() if p["archived"]]
    return render_template("archive.html", projects=projects)


@app.route("/p/<name>")
def detail(name):
    p = register.project(name)
    if not p:
        return redirect(url_for("index"))
    result = checkpoints.display_result(p)
    p = register.project(name)
    if not p:
        return redirect(url_for("index"))
    p = {**p, "checkpoint_result": result, **register.context_info(name)}
    return render_template("detail.html", p=p, statuses=register.STATUSES,
                           homer_enabled=homer_sync.enabled(),
                           checkpoint_max=checkpoints.HARD_MAX_TOKENS,
                           checkpoint_warning=checkpoints.WARNING_TOKENS,
                           checkpoint_target=min(13000, checkpoints.HARD_MAX_TOKENS - 2000))



@app.route("/help")
def help_page():
    return render_template("help.html")


@app.route("/compress")
def compress_page():
    return render_template(
        "compress.html",
        backend="deterministic",
        model="none",
        max_mb=COMPRESS_MAX_MB,
    )


# ── api ─────────────────────────────────────────────────────────────

@app.route("/api/compress", methods=["POST"])
def api_compress():
    files = request.files.getlist("files")
    if not files:
        return jsonify({"status": "error", "reason": "select at least one file"}), 400
    allowed = {".md", ".markdown", ".txt"}
    docs, total = [], 0
    limit = COMPRESS_MAX_MB * 1024 * 1024
    for f in files:
        suffix = Path(f.filename or "").suffix.lower()
        if suffix not in allowed:
            return jsonify({"status": "error", "reason": f"unsupported file type: {f.filename}"}), 400
        raw = f.read()
        total += len(raw)
        if total > limit:
            return jsonify({"status": "error", "reason": f"uploads exceed {COMPRESS_MAX_MB} MB limit"}), 413
        docs.append((Path(f.filename or "document.md").name, raw.decode("utf-8", errors="replace")))
    key = f"compress:{time.time_ns()}"
    logger.info("local lexical compaction key=%s files=%s bytes=%s", key, len(docs), total)
    return _start(key, lambda: context_compactor.compress_documents(
        docs, progress=lambda msg: _job_progress(key, msg)))


@app.route("/api/summary/<name>", methods=["POST"])
def api_summary(name):
    return _start(f"checkpoint:{name}", lambda: register.refresh_project(name))

@app.route("/api/runbook/<name>", methods=["POST"])
def api_runbook(name):
    return jsonify(register.generate_runbook(name)), 410


@app.route("/api/bootstrap/<name>", methods=["POST"])
def api_bootstrap(name):
    return _start(f"bootstrap:{name}", lambda: register.bootstrap_handoff(name))


@app.route("/api/consolidate/<name>", methods=["POST"])
def api_consolidate(name):
    return _start(f"consolidate:{name}", lambda: register.consolidate_handoffs(name))


@app.route('/api/retired/<name>')
def api_retired(name):
    # Historical recovery only; never part of default project context.
    try:
        payload = retired_knowledge.export(name)
    except ValueError as exc:
        return jsonify({'status': 'error', 'reason': str(exc)}), 404
    headers = {}
    if request.args.get('download') == '1':
        headers['Content-Disposition'] = (
            f'attachment; filename="{retired_knowledge.archive_name(name)}"')
    return Response(payload, mimetype='text/markdown', headers=headers)


@app.route("/api/context/<name>", methods=["GET", "POST"])
def api_context(name):
    if request.method == "POST":
        return _start(f"checkpoint:{name}", lambda: register.refresh_project(name))
    # export_context performs the live validation and publication once.
    headers = {}
    if request.args.get("download") == "1":
        headers["Content-Disposition"] = f'attachment; filename="{register.context_name(name)}"'
    try:
        text = checkpoints.export_context(name, compact=request.args.get("compact") == "1")
        text = obsidian_tasks.context_overlay(name, text)
        first, separator, rest = text.partition("\n")
        text = (
            first + separator + "\n"
            + WORKSPACE_EXPORT_RULE + "\n\n"
            + rest
        )
    except ValueError as e:
        code = 404 if str(e) in ("no checkpoint available; bootstrap first", "project not found") else 409
        return jsonify({"status": "error", "reason": str(e), "ai_calls": 0}), code
    return Response(text, mimetype="text/plain", headers=headers)


@app.route("/api/status/<name>", methods=["POST"])
def api_status(name):
    r = register.set_status(name, (request.json or {}).get("status", ""))
    return jsonify(r), (200 if r["status"] == "ok" else 400)


@app.route("/api/favourite/<name>", methods=["POST"])
def api_favourite(name):
    data = request.get_json(silent=True)
    value = data.get("favourite") if isinstance(data, dict) else None
    if not isinstance(value, bool):
        return jsonify({"status": "error", "reason": "favourite must be true or false"}), 400
    r = register.set_favourite(name, value)
    code = 200 if r["status"] == "ok" else (404 if r.get("reason") == "project not found" else 400)
    return jsonify(r), code


@app.route("/api/homer/<name>", methods=["GET", "POST", "DELETE"])
def api_homer(name):
    p = register.project(name)
    if not p:
        return jsonify({"status": "error", "reason": "project not found"}), 404
    try:
        if request.method == "GET":
            return jsonify(homer_sync.form(name))
        if request.method == "DELETE":
            return jsonify(homer_sync.remove(name))
        if p["archived"]:
            raise homer_sync.HomerError("unarchive the project first")
        data = request.get_json(silent=True)
        return jsonify(homer_sync.save(name, data if isinstance(data, dict) else {}))
    except homer_sync.HomerError as e:
        return jsonify({"status": "error", "reason": str(e)}), 400
    except OSError as e:
        logger.exception("Homer update failed")
        return jsonify({"status": "error", "reason": f"cannot update Homer: {e.strerror}"}), 500


@app.route("/api/archive/<name>", methods=["POST"])
def api_archive(name):
    r = register.set_archived(name, (request.json or {}).get("archived", True))
    return jsonify(r), (200 if r["status"] == "ok" else 500)


@app.route("/api/repo/<name>", methods=["POST"])
def api_repo(name):
    r = register.set_repo(name, (request.json or {}).get("repo", ""))
    return jsonify(r), (200 if r["status"] == "ok" else 500)


@app.route("/api/rename/<name>", methods=["POST"])
def api_rename(name):
    new = (request.json or {}).get("new", "")
    return _start(f"rename:{name}", lambda: register.rename(name, new))


@app.route("/api/merge", methods=["POST"])
def api_merge():
    d = request.json or {}
    target = d.get("target", "")
    return _start(f"merge:{target}",
                  lambda: register.merge(d.get("sources") or [], target))


@app.route("/api/unfiled")
def api_unfiled():
    return jsonify(register.unfiled_groups())


@app.route("/api/file", methods=["POST"])
def api_file():
    """Resolve an unfiled claim: assign its files to an existing project,
    or promote the claim into a new one. Body:
    {"claimed": "...", "target": "...", "create": false}"""
    d = request.json or {}
    r = register.file_claim(d.get("claimed", ""), d.get("target", ""),
                            bool(d.get("create", False)))
    return jsonify(r), (200 if r.get("status") == "ok" else 400)


@app.route("/api/create", methods=["POST"])
def api_create():
    r = register.create_project((request.json or {}).get("name", ""))
    return jsonify(r), (200 if r["status"] == "ok" else 400)


@app.route("/api/refresh", methods=["POST"])
def api_refresh():
    if request.args.get("rebuild") == "1":
        if not vault_index.reset(register.VAULT_PATH):
            return jsonify({"status": "error", "reason": "could not reset local index"}), 503
    results = checkpoints.refresh_inventory(force=True)
    return jsonify({"status": "ok", "projects": len(register.all_projects()), "checkpoints": results})


# ── handoff prompt ──────────────────────────────────────────────────
# Serves the end-of-session prompt with the CURRENT project slugs baked
# in. The two failure modes we actually hit — a model inventing a slug
# (which spawned nine homelab-* projects) and drifting capitalisation
# (which collided on the Windows Syncthing peer) — both came from the
# model guessing. Give it the real list and it can't.
_PROMPT_DIR = Path(__file__).parent


def _slug_list() -> str:
    active = [p["name"] for p in register.project_list() if not p["archived"]]
    return "\n".join(f"  {n}" for n in active) or "  (no projects yet)"


def _prompt_text(kind: str = "handoff", project: str | None = None) -> str:
    """Provide a complete-replacement conversation handoff or legacy debrief."""
    fname = "debrief_prompt.md" if kind == "debrief" else "handoff_prompt.md"
    try:
        template = (_PROMPT_DIR / fname).read_text(encoding="utf-8")
    except OSError:
        return f"{fname} is missing from the container."

    if kind == "handoff":
        created_at = datetime.now(timezone.utc).isoformat(
            timespec="microseconds").replace("+00:00", "Z")
        template = template.replace("<CREATED_AT>", created_at)
        template = (template
            .replace("<HANDOFF_TARGET_TOKENS>", str(min(13000, checkpoints.HARD_MAX_TOKENS - 2000)))
            .replace("<HANDOFF_WARN_TOKENS>", str(checkpoints.WARNING_TOKENS))
            .replace("<HANDOFF_HARD_MAX_TOKENS>", str(checkpoints.HARD_MAX_TOKENS)))

    if kind == "debrief":
        p = register.project(project) if project else None
        name = p["name"] if p else (project or "<project slug>")
        repo = (p.get("repo") if p else "") or \
            "(no repo recorded — set one on the project page)"
        return template.replace("<PROJECT>", name).replace("<REPO>", repo)


    if project:
        p = register.project(project)
        if p:
            name = p["name"]
            repo = (
                p.get("repo")
                or "(no repo recorded — set one on the project page)"
            )
            checkpoint = register.handoff_prompt_context(name)
            try:
                parent = checkpoints.identity(name)
            except ValueError as e:
                try:
                    parent, conflicting_ids, material = checkpoints.resolution(name)
                    checkpoint = register.context_info(name).get("context", "(No accepted snapshot yet.)")
                    checkpoint += "\n\nEXPLICIT RECONCILIATION REQUIRED: compare every version below; never select one merely by timestamp.\n" + material
                    template = template.replace("<RECONCILES>", "reconciles: " + json.dumps(conflicting_ids))
                except ValueError as recovery_error:
                    return "Checkpoint import failed: " + str(e) + ". " + str(recovery_error)
            template = template.replace("<RECONCILES>", "")
            template = template.replace("<BASED_ON>", parent)
            selection_rule = (
                f"This prompt is already scoped to the exact Register project "
                f"`{name}`. Use exactly `{name}` in the `project:` field. "
                "Do not invent, abbreviate, rename, or change its capitalisation."
            )
            return (
                template
                .replace("<PROJECT>", name)
                .replace("<REPO>", repo)
                .replace("<PROJECT_SELECTION_RULE>", selection_rule)
                .replace("<CURRENT_CHECKPOINT>", obsidian_tasks.context_overlay(name, checkpoint))
                .replace("<SLUG_LIST>", f"  {name}")
            )

    selection_rule = (
        "Choose the project value by copying one exact slug from the list at "
        "the end of this prompt, including its capitalisation. Do not invent "
        "a new slug, abbreviate one, or coin a variant. If none fits, use the "
        "literal value `NEW` and say so in one line at the very end."
    )
    return (
        template
        .replace("<PROJECT>", "<SLUG>")
        .replace("<REPO>", "(not project-scoped)")
        .replace("<PROJECT_SELECTION_RULE>", selection_rule)
        .replace(
            "<CURRENT_CHECKPOINT>",
            "(No project-specific checkpoint supplied. Use the full "
            "conversation and choose a project from the slug list below.)",
        )
        .replace("<SLUG_LIST>", _slug_list())
        .replace("<BASED_ON>", "ROOT")
        .replace("<RECONCILES>", "")
    )



@app.route("/prompt")
@app.route("/prompt/<kind>")
def prompt_page(kind: str = "handoff"):
    """Plain text so it can be curled, piped, or selected and copied.
    /prompt                         generic session handoff with current slugs
    /prompt?project=Name            project-specific handoff with prior CTX
    /prompt/debrief?project=Name    full project debrief, scoped to one
    """
    if kind not in ("handoff", "debrief"):
        kind = "handoff"
    text = _prompt_text(kind, request.args.get("project"))
    return text, 200, {"Content-Type": "text/plain; charset=utf-8"}


@app.route("/api/stats")
def api_stats():
    ps = register.project_list()
    return jsonify({
        "projects": len(ps),
        "active": len([p for p in ps if not p["archived"]]),
        "with_summary": len([p for p in ps if p["has_summary"]]),
        "with_context": len([p for p in ps if p.get("has_context")]),
        "files": sum(p["file_count"] for p in ps),
        "handoffs": sum(p["handoff_count"] for p in ps),
        "summary_backend": "conversation-checkpoint",
    })


# ── scheduled refresh ───────────────────────────────────────────────
# Import/repair checkpoints; bounded one-time Gemini bootstrap for missing heads.


def scheduled_vault_index():
    try:
        checkpoints.refresh_inventory()
        # Warm only bounded active-project search content and daily task data.
        project_search.warm_index()
        obsidian_tasks.scan()
    except Exception:
        logger.exception("Register index refresh failed; explicit imports still read Markdown")



def scheduled_refresh():
    result = checkpoints.nightly_refresh(
        max_bootstraps=int(os.environ.get('NIGHTLY_BOOTSTRAP_MAX', '5')),
        auto_bootstrap=_enabled('NIGHTLY_BOOTSTRAP'))
    logger.info("nightly checkpoint scan complete: %s", json.dumps(result))


def _reserve_review():
    global _review_status
    if not _review_lock.acquire(blocking=False):
        return False
    _review_status = ("running", datetime.now().strftime("Started %d %b at %H:%M"))
    return True


def scheduled_synthesis():
    if _reserve_review():
        _perform_review(scheduled=True)


def _perform_review(scheduled=False):
    global _review_status
    try:
        stamp = datetime.now().strftime("%Y-%m-%d")
        target = register.VAULT_PATH / "projects" / "_estate" / f"review-{stamp}.md"
        if target.exists() and not scheduled:
            _review_status = ("saved", f"{stamp} · Already saved. No duplicate call.")
            return
        script = Path(__file__).with_name("synthesise.py")
        cmd = [sys.executable, str(script), "--vault", str(register.VAULT_PATH)]
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
        for line in proc.stderr.splitlines():
            if line.startswith(("Owner profile:", "Owner profile update failed")):
                logger.info("%s", line)
        if proc.returncode:
            hints = [("GEMINI_API_KEY not set", "Missing Gemini API key"),
                     ("429", "Gemini quota or rate limit"),
                     ("403", "Access denied"), ("404", "Check the configured model"),
                     ("Invalid weekly review sections", "Unexpected review headings or empty sections"),
                     ("did not finish normally", "Incomplete Gemini response"),
                     ("no accepted checkpoints", "No accepted checkpoints"),
                     ("PermissionError", "Check vault permissions")]
            reason = next((msg for marker, msg in hints if marker in proc.stderr),
                          f"Exit code {proc.returncode}")
            logger.error("weekly synthesis exited %d: %s", proc.returncode, reason)
            _review_status = ("failed", f"{stamp} · {reason}")
        elif target.is_file():
            logger.info("weekly synthesis complete")
            _review_status = ("saved", f"{stamp} · Review saved")
        else:
            _review_status = ("failed", f"{stamp} · No report found after run")
    except subprocess.TimeoutExpired:
        _review_status = ("failed", "Timed out after one hour")
        logger.error("weekly synthesis timed out")
    except Exception:
        logger.exception("weekly synthesis failed to start")
        _review_status = ("failed", "Check Register logs for details")
    finally:
        _review_lock.release()


def scheduled_project_index():
    try:
        logger.info("Obsidian project index sync: %s", obsidian_tasks.sync_project_notes())
    except OSError:
        logger.exception("Obsidian project index sync failed")


def scheduled_homer_sync():
    """Pick up archives, renames and edits made directly in Obsidian."""
    try:
        homer_sync.sync()
    except (homer_sync.HomerError, OSError) as e:
        logger.error("Homer sync failed: %s", e)


def scheduled_herald_export():
    """Publish the once-daily Register delta after refresh/synthesis jobs."""
    try:
        herald_status.export_status()
    except Exception:
        logger.exception("Herald status export failed")


def _enabled(name: str, default: str = "true") -> bool:
    return os.environ.get(name, default).lower() == "true"


_sched = BackgroundScheduler(timezone=os.environ.get("TZ", "Europe/London"))
_sched_jobs = 0
import estate_inventory
estate_inventory.install(app)
estate_inventory.start_watcher()

if _enabled("AUTO_SUMMARY", os.environ.get("WEEKLY_REFRESH", "true")):
    _hour = int(os.environ.get("AUTO_SUMMARY_HOUR", "3"))
    _sched.add_job(scheduled_refresh, "cron", hour=_hour, minute=0,
                   id="auto_summary", coalesce=True, max_instances=1)
    _sched_jobs += 1
    logger.info("checkpoint scan scheduled (daily %02d:00; missing bootstrap=%s, max %s Gemini attempts)",
                _hour, _enabled('NIGHTLY_BOOTSTRAP'), os.environ.get('NIGHTLY_BOOTSTRAP_MAX', '5'))

if _enabled("WEEKLY_SYNTHESIS", os.environ.get("MONTHLY_SYNTHESIS", "true")):
    _syn_hour = int(os.environ.get("WEEKLY_SYNTHESIS_HOUR", "4"))
    _syn_day = os.environ.get("WEEKLY_SYNTHESIS_DAY", "sun")
    _sched.add_job(scheduled_synthesis, "cron", day_of_week=_syn_day, hour=_syn_hour, minute=0,
                   id="weekly_synthesis", coalesce=True, max_instances=1)
    _sched_jobs += 1
    logger.info("weekly synthesis scheduled (%s at %02d:00)", _syn_day, _syn_hour)

if _enabled("HERALD_STATUS_EXPORT", "true"):
    _hs_hour = int(os.environ.get("HERALD_STATUS_HOUR", "6"))
    _hs_minute = int(os.environ.get("HERALD_STATUS_MINUTE", "15"))
    _sched.add_job(scheduled_herald_export, "cron", hour=_hs_hour, minute=_hs_minute,
                   id="herald_status", coalesce=True, max_instances=1)
    _sched_jobs += 1
    logger.info("Herald status export scheduled (daily %02d:%02d)",
                _hs_hour, _hs_minute)

_sched.add_job(scheduled_project_index, "cron", hour="6,18", minute=0,
               id="obsidian_index", coalesce=True, max_instances=1)
_sched_jobs += 1
if homer_sync.enabled():
    _sched.add_job(scheduled_homer_sync, "interval", minutes=5,
                   next_run_time=datetime.now(timezone.utc),
                   id="homer_sync", coalesce=True, max_instances=1)
    _sched_jobs += 1
if vault_index.enabled():
    _sched.add_job(scheduled_vault_index, "interval", seconds=30,
                   next_run_time=datetime.now(timezone.utc),
                   id="vault_index", coalesce=True, max_instances=1)
    _sched_jobs += 1

if _sched_jobs:
    _sched.start()
try:
    scheduled_project_index()
except Exception:
    logger.exception("Initial Obsidian index sync failed")

logger.info("register ready: vault=%s checkpoints=conversation-authored; imports use no AI; missing checkpoints may bootstrap nightly",
            register.VAULT_PATH)
