# Homer tiles

Open a project, click **Homer tile**, check the URL, description and group, then
**save to Homer**. Refresh Homer to see it. Blank fields are pre-filled from the
project's summary where possible.

- Setup: set `HOMER_HOST_PATH` in `.env` to Homer's folder (the one containing
  `assets/config.yml`), then recreate the container.
- The details live in the project's `_project.md`: `url`, `description`,
  `homer_group`, and optional `homer_name`, `homer_icon`, `homer_tag`.
- Register only edits text between its own `# register:begin` / `# register:end`
  comments. Change those tiles in Register; edit all others by hand as before.
- Every 5 minutes it also picks up renames, archiving (which removes the tile)
  and edits made in Obsidian. It writes only when something changed.
- A URL that already has a hand-written tile is refused. To hand it over,
  delete the hand-written tile first.
- New groups are created by hand in `config.yml`; an empty `items:` is fine.
- The last 10 previous configs are kept in Homer's `backups/` folder.
