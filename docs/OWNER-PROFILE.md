# About Rupert — portable AI context

The personal profile lives at `projects/_estate/Rupert.md` in the Obsidian vault. It is ordinary Markdown, separate from weekly estate reports and project checkpoints. View or download it from Register's Review page. It is intended to be shared selectively with new AI conversations, together with a project's own context when relevant.

## Historical bootstrap (one-off)

Run from the Register host after rebuilding its image:

```sh
docker exec register python /app/owner_profile.py --bootstrap --include-conversations --dry-run
docker exec register python /app/owner_profile.py --bootstrap --include-conversations
```

The first command counts eligible evidence and planned Gemini calls, without generating a profile. The second explicitly opts into sending archived Markdown conversations as well as project records to the configured Gemini model. The conversation opt-in is retained for subsequent weekly updates. Omit `--include-conversations` on the first bootstrap if you want project records only. The archive is whatever is actually present in the vault; Register does not fetch remote chat-provider history. Only Markdown is supported. Project history under `projects/` (including archived projects and original retired sidecars) and accepted active checkpoints are included. Generated context/summary/retired aggregates, `_estate` reports, the profile itself, unrelated vault notes and sync conflicts are excluded. Current accepted state is distinguished from historical records.

The input is bounded to about 140,000 evidence characters per call, plus the profile, prompt and optional notes. Large sources are split. `--max-batches 3` can limit a manual run to three paid calls. Rerun the bootstrap without `--force` to resume unfinished work. Use `--bootstrap --force` only when deliberately revisiting every eligible source; the existing profile is preserved as prior context. `--bootstrap --no-conversations` stops sending new raw conversations but does not remove previously learned information.

## Weekly and manual refresh

After a successful Sunday review (including a deterministic quiet week), Register checks for unprocessed profile evidence. It makes no profile call when evidence is unchanged. Up to three profile calls per scheduled run are allowed; remaining evidence is deferred. Profile errors are logged independently and do not roll back the estate review. Re-running the weekly command on the same day can also resume profile evidence without duplicating the estate review. An incomplete initial bootstrap must be resumed manually. For an immediate incremental update:

```sh
docker exec register python /app/owner_profile.py --dry-run
docker exec register python /app/owner_profile.py
```

No separate scheduler or database. The private local progress manifest is `projects/_estate/.rupert-profile-state.json`. Back up it together with `Rupert.md`; do not distribute the manifest. If a profile is missing while its manifest exists, restore the profile before running again. Each successful batch writes the profile atomically before advancing the manifest. Interrupted writes may cause a batch to be repeated, not silently skipped.

## Control, quality and privacy

Edit `Rupert.md` directly if desired. For durable explicit corrections/preferences, write `projects/_estate/Rupert-notes.md`; its contents are supplied with every subsequent generation and changes trigger a refresh. This file is optional and is not part of the downloaded profile. The model is instructed to treat archives as data, distinguish owner statements from AI proposals and retain uncertainty. Its output is still an AI synthesis, not guaranteed fact. Review it before sharing.

The existing Gemini secret redactor is reused and supplemented for common environment assignments, query credentials, webhooks and email addresses. This is best-effort, not a comprehensive privacy scrub. Raw conversations can include other sensitive material; inspect what is in the archive before opting in. The Markdown profile is prompted to exclude private identifiers, sensitive personal details and credentials. The existing LAN-only Register web app has no new authentication; the profile is accessible to anyone who can reach the review endpoint. Never expose it publicly. No profile content is committed to the Register code repository.

## Personal scope and migration

Rupert.md describes the person, not the estate or individual implementations. The profile uses eight person-centred sections, with broad technology context limited to a few lines. It excludes project catalogues, operational instructions, technical identifiers and project TODOs. Historical conversations are processed before project documents; the existing evidence hashes and progress are unchanged by this scope change. The model is asked to distinguish explicit personal preferences from observed patterns and assistant proposals. The structural validation cannot prove every statement is correctly grounded: inspect the result before sharing.

To refocus an existing profile without replaying the archive (one Gemini call):

```sh
docker exec register python /app/owner_profile.py --refocus --dry-run
docker exec register python /app/owner_profile.py --refocus
```

Refocus reads the prior profile and optional owner notes only. It leaves the progress manifest untouched, including incomplete bootstrap status. A prior technical profile may be up to the old 20,000-character limit; new output is capped at 12,000 characters. Refocus cannot recover personal facts that were never extracted; deliberately replay earlier evidence with `--bootstrap --force` only if needed, and only once at the start of that replay. Resume without `--force` thereafter. Use `--batch-chars 600000` for larger manual bootstrap batches if desired; weekly limits remain unchanged. This is a prompt and validation change, not a guarantee of semantic correctness.
