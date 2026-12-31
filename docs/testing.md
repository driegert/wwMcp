# Testing

Commands: [README.md](../README.md#tests).

## Unit tests (`uv run pytest`, no network)

Unit tests only for logic that lives here (config, filters, draft-vs-live
refusals, source-file size limit). No per-endpoint mocks: they cannot see
drift. `tests/test_logic.py` covers the pure functions in `logic.py`
(including field kinds, preview trimming, the impact summary and token);
`tests/test_tools.py` drives the tools against a fake client to check the
payload wwMcp composes and its refusals, never wwApi's behaviour.

## Guard test

`pi/test-wwapi-guard.ts` drives the guard with a fake pi API (no model).

## Smoke test (`scripts/smoke.py`)

Calls every tool against dev with the `mcptest` key, tagging writes `test`.
This is the drift catcher. It refuses to run unless `whoami` is the smoke
owner (`mcptest`, or `--owner`), and run only when Dave says so: it writes.

What it covers now (about 95 checks, passing against wwApi dev on
2026-11-26): the tool list equals `EXPECTED_TOOLS`; guides for both question
formats and `single_mean`; the question lifecycle (rejected batch saves
nothing, draft edits and `sub_method` set/keep/clear, live edits, tagging,
approve/unapprove, delete, archive/restore, refusals on the wrong status);
the scenario lifecycle (preview with six variants, save, edit, approve and
poll, tag/untag, growth, unapprove, archive/restore); one-way ANOVA (single
framing, `labels` kind, preview, save and delete), skipped with a NOTE if
the wwApi does not list it; local `server_draft_questions` refusals.
Computed problems: guide, preview, save, update and delete of a never-approved
draft; with a key that may not write them, only that the refusal is clear.
`--llm` also calls both `server_draft_*` tools (costs tokens).

What it leaves behind: each run leaves one archived question and one
archived scenario (both were approved, so neither can be deleted) and
deletes its never-approved drafts.

Dave's live pi sessions against dev are the last layer.

## Cleanup

`scripts/cleanup_owner.py` removes one owner's rows from a workspace SQLite.
Dave runs it. Dry run by default; `--apply` backs the database up first;
`--reset-counters` restarts the owner's ids (throwaway owners only).
