# Local SQLite index and faster pages

The Markdown vault is still the only authoritative store. Register now avoids
a full refresh of every project on each page view. Its local, disposable SQLite
index caches file membership, parsed generated views, validated publication
results, extracted OPEN/NEXT and daily note evidence, and bounded search text.

## Installation and location

Create the ignored `data/` directory in the deployment directory **as the
container's configured PUID/PGID** before rebuilding. Keep it private (0700).
Compose mounts it at `/data`; the default SQLite path is
`/data/register.db` (`~/dockers/register/data/register.db` on the host).
This includes SQLite WAL/SHM files while the database is open. Do not put
it in the vault or Syncthing, Git, or Docker build context. The index contains
copies of project text and task evidence, so treat it as private. It does not
store conversation archives outside active project search folders; the vault
is scanned for file claims, for which only selected metadata is indexed.

No external database, new Python dependency, AI call, migration of the vault,
or new backup requirement. `REGISTER_INDEX_PATH=` in .env disables SQLite
and the 30-second index job if you need to isolate a problem; the explicit
import and refresh buttons, live exports and scheduled nightly jobs remain.

## Freshness and authority

- On startup and every 30 seconds the existing scheduler scans the inventory,
  checks file fingerprints, and validates/publishes only projects with changed
  inputs or generated views. The first pass can take longer.
- Dashboards use the cached inventory; a freshly synced file may not appear
  until the next background pass. Project detail/tasks use cached validation
  for unchanged evidence. Status/favourite/rename/archive edits still
  invalidate inventory.
- Explicit checkpoint imports and context exports build a live inventory
  from Markdown, with full ancestry/sidecar validation, regardless of the
  SQLite cache. Handoff prompts still validate through the existing publisher.
  No checkpoint identities, source formats or retired-knowledge rules change.
- A fingerprint includes device, inode, size, nanosecond mtime and ctime.
  This catches ordinary atomic replacements, edits and preserved-mtime sync.
  An index version separates incompatible future cache formats.
- A missing, unwritable or corrupt database falls back to Markdown. It is not
  a second authority; do not hand-edit it to fix a checkpoint's ancestry.
- Search still uses literal, case-insensitive matching with original excerpts,
  current project paths, and the existing bounded file/result limits. Filters
  narrow by active project, Markdown/text file type, and modification date
  (filesystem date, not content date). Search reads indexed content rather
  than reparsing every unchanged document; this is not semantic or FTS search.

## How to use / repair

The existing Rescan action validates the live inventory immediately, in a
single batch. To reset the local index and rebuild the project view, with the
container running:

```bash
curl -fsS -X POST 'http://127.0.0.1:5557/api/refresh?rebuild=1'
```

Search and task entries are repopulated automatically. This does not erase the
vault or request Gemini. If SQLite itself is corrupt and cannot be reset,
stop Register, move its database files into a temporary working directory
(or remove the disposable database files after confirming the server is
stopped), then restart. Do not remove the vault.

## Measure performance

Every Flask response includes `Server-Timing: register;dur=...` in milliseconds.
Requests exceeding 500 ms are logged with the endpoint and duration. Compare
the new instance to a pre-update timing from the same machine, after warm-up.
For example:

```bash
for path in / /p/Register /tasks; do
  curl -s -o /dev/null -w "$path HTTP %{http_code} %{time_total}s\n" \
    "http://127.0.0.1:5557$path"
done
```

The first index build or a large concurrently synced update can temporarily
take longer. Actual performance will depend on the vault and host disk.
