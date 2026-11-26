# wwMcp plan

Decisions from the 2026-11-10 design session (Dave + Claude). wwMcp is an MCP
server that lets a pi agent author wwApi content: concept questions and base
scenarios. It is a pure client of wwApi `/v1`; it reuses no wwUtils code.

## Shape

- **Own project**, sibling of `wwApi` and `wwUtils`. Python, `uv`, FastMCP,
  stdio.
- **Orchestrator model.** The pi main agent always holds the plan and the
  context. Who writes a batch is its choice, per batch:
  - itself (writes fields, calls the save tools);
  - the server's drafting LLM (the `server_draft_*` tools);
  - a pi subagent on a local model (delegation stays on the pi side; the MCP
    server knows nothing about it).
  Every path goes through wwApi's validators.
- **Bound at launch.** One process talks to one wwApi. Profiles (base URL +
  labelled key) live in `~/.config/wwmcp/config.json`, outside git;
  `WWMCP_PROFILE` picks one (else the file's `default_profile`). An unlabelled
  key refuses to start. Prod is the eventual default; dev while building.
- **Not visible to ordinary pi sessions.** `wwapi` goes in pi's
  `mcp-servers.json` but not in `AGENT_SERVERS.main`; a `wwapi` profile in
  `mcp-scope.ts` plus a `pi-wwapi [dev|prod]` launcher is the explicit start.
  One server name for both targets: the launcher exports `WWMCP_PROFILE`, the
  catalog entry passes it through, and the check subagent inherits it. The
  target is shown by `whoami` and in every tier 2 confirm prompt (not in the
  tool name, as first sketched: two names would need two subagent files).

## Writing rules

The house rules live in wwApi's drafting prompts and are pulled from the
server, never copied here.

- Concept questions: `GET /v1/draft/questions/prompt?format=` (exists).
- Scenarios: `GET /v1/draft/chat/prompt?sub_method=` (added to wwApi for this
  project, mirroring the questions one). Against an older wwApi the guide
  says the rules were unavailable.
- `authoring_guide` returns field spec + prompt verbatim under a short preface
  (the prompt's reply-format lines do not apply to a tool-using agent).

## Tiers

1. **Free:** read, guide, preview, save and edit drafts, server-draft,
   restoring an archived question or scenario.
2. **Confirmed** (pi extension prompts; fails closed with no UI): approve,
   unapprove, live question edits, live tagging, archiving a question or
   scenario, deleting a question or scenario draft (no student impact, but no
   undo), and growing a scenario (changes what unfrozen seeds draw).

## Tools (phase 1)

| Tier | Tool | wwApi |
|---|---|---|
| free | `whoami` | `GET /v1/whoami` + profile, base URL |
| free | `authoring_guide` | scenario-fields spec + drafting prompt |
| free | `list_pools` | `GET /v1/tags` |
| free | `list_questions` | `GET /v1/questions` (tag/format/status filters, compact mode) |
| free | `list_scenarios` | `GET /v1/scenarios` (method/status filters) |
| free | `scenario_status` | `GET /v1/scenarios/status` |
| free | `preview_scenario` | `POST /v1/draft/preview` (variants for focus methods only) |
| free | `save_question_drafts` | `POST /v1/questions` (batch, all-or-nothing) |
| free | `save_scenario_draft` | `POST /v1/scenarios` |
| free | `update_question_draft` | `PATCH /v1/questions/<id>`, drafts only |
| free | `update_scenario_draft` | `PATCH /v1/scenarios` (server: draft/failed only) |
| free | `restore_question` | `POST /v1/questions/<id>/restore` (archived -> draft) |
| free | `restore_scenario` | `POST /v1/scenarios/<id>/restore` (archived -> draft; pools return on approve) |
| free | `server_draft_questions` | `POST /v1/draft/questions`; reads the source file itself |
| free | `server_draft_scenario` | `POST /v1/draft/chat` |
| confirmed | `approve_question`, `unapprove_question` | question approve routes |
| confirmed | `approve_scenario`, `unapprove_scenario` | scenario approve routes |
| confirmed | `edit_live_question` | same PATCH, approved rows only (no format/tags) |
| confirmed | `tag_live`, `untag_live` | `POST` / `DELETE /v1/tags` |
| confirmed | `archive_question` | `POST /v1/questions/<id>/retire` (draft or approved) |
| confirmed | `delete_question_draft` | `DELETE /v1/questions/<id>` (never-approved drafts only) |
| confirmed | `archive_scenario` | `POST /v1/scenarios/retire` (not while generating) |
| confirmed | `delete_scenario_draft` | `DELETE /v1/scenarios/<id>` (never-approved drafts only) |
| confirmed | `grow_scenario` | `POST /v1/scenarios/<id>/grow` (approved; `total` seeds, background) |

Tier 2 tools have their own names so the pi guard matches on tool name alone.
The draft/live split on questions is enforced by wwApi, not only here: both
edit tools send `expect_status` with the PATCH and wwApi refuses (409) if the
row is in another status, so an approve landing mid-edit cannot turn a draft
edit into a live one.
**Method on a question** (added 2026-11-11, wwApi schema v6). A concept
question may carry `sub_method`; null means general. It rides the existing
question tools, so there is no new tool and no guard change: on a draft it is
free, on an approved question it goes through `edit_live_question` because it
changes which bundles can draw the question. Key presence is the contract:
absent keeps, null (also `""` or `"general"`) clears. The allowed methods are
read from `GET /v1/methods` (what the `tf` kind applies to), never copied
here. The drafting model is never given a method. Not built: a tool over
`POST /v1/problem-check` for concept pool sizes.

**Archive, restore, delete** (added 2026-11-12, wwApi schema v7; questions
only). wwApi's verb and status are still `retire` / `retired`; tool names and
agent-facing text say "archive". `list_questions` accepts
`status="archived"`, and its compact rows carry `deletable` (a draft with
`ever_approved` false). One `archive_question` covers drafts and approved
rows: the guard is keyed on the tool name, and archiving an approved row
shrinks a pool. `delete_question_draft` is confirmed because it cannot be
undone, and a draft may be the instructor's own from the web page; it checks
the row first for a clear message and wwApi re-checks inside the write.
Editing or tagging an archived row is refused here with a pointer to
`restore_question`.

**Scenario lifecycle, growth, one-way ANOVA** (added 2026-11-18, wwApi
v0.2-v0.5). Scenarios get the question verbs: `archive_scenario`,
`restore_scenario` (back as a draft; its parked pools return on approve) and
`delete_scenario_draft` (never-approved drafts; checked here first, re-checked
by wwApi). `grow_scenario` raises `bank_seeds` to a new total in the
background (poll `scenario_status`); confirmed because students on unfrozen
seeds draw new numbers. `tag_live` refuses an own scenario that is not
approved. Saved problems: the four tools that take content out of pools
(`archive_question`, `unapprove_question`, `unapprove_scenario`,
`archive_scenario`) first ask `POST /v1/problems/impact` and refuse when a
saved problem would go short, wwApi could not assess one, or other
instructors' problems use the pool, or when the check fails or its reply
cannot be read. The refusal carries `confirm_token`, the first 10 hex of a
sha256 over the tool, the target id and the blocking findings (or "unknown").
The agent shows the refusal to the instructor and resends with
`confirm_short="<token>"`, which the guard puts at the top of the prompt; the
write goes ahead only if that token matches a fresh check, so it cannot be set
before a refusal was returned and does not cover findings that changed. This
is still a convention held by the agent rules and the pi prompt, not a server
control: the check and the write are two calls. `untag_live` is exempt (the impact route
only models removal from every pool). One-way ANOVA is the first
single-framing method: one `body`, no variants, so `authoring_guide` reports
`framing`/`bodies` and `preview_scenario` sends `variants` only for focus
methods. Field kinds are not listed here beyond `logic.KIND_HELP` (guidance);
an unknown kind makes `authoring_guide` fail for that method until wwMcp is
updated.

There is no `edit_live_scenario`: wwApi only edits draft/failed scenarios, so a
scenario fix is unapprove -> edit -> approve (seed block is stable across that).

## Working rules for the orchestrator

- **Review, then save.** A question or scenario can be deleted only while it
  is a never-approved draft, so a saved reject is clutter or a confirm
  prompt. Candidates stay in chat (or a local `.md` for big batches) until
  Dave accepts them. Scenarios are shown as rendered previews: every framing
  for a focus method, the one text for a single-framing method.
- **Saved-problem shortfall.** `confirm_short` is the refusal's
  `confirm_token`, sent only after the instructor has seen that refusal's
  findings (or been told the impact is unknown).
- **Read before drafting.** `list_pools` first; reuse an existing tag spelling.
  A new tag needs Dave's confirmation in chat. Before drafting into an existing
  tag, check the pool for repeats.
- **Pool check subagent** (one-shot, `gemma4-12b:off`, read-only allowlist of
  the two list tools): given candidates + tag, returns per candidate new /
  overlaps `<id>` with the stem quoted / related. It reports, never drops.
  T/F negations count as overlap.

## Testing

- Unit tests only for logic that lives here (config, filters, draft-vs-live
  refusals, source-file size limit). No per-endpoint mocks: they cannot see
  drift.
- `scripts/smoke.py` calls every tool against dev with the `mcptest` key,
  tagging writes `test`. This is the drift catcher.
- Dave's live pi sessions against dev.
- `pi/test-wwapi-guard.ts` drives the guard with a fake pi API (no model).
- Cleanup: `scripts/cleanup_owner.py` removes one owner's rows from a
  workspace SQLite. Dave runs it. The smoke test deletes its never-approved
  drafts and leaves one archived question and one archived scenario.

## Check first next session

Left over from the math-notation render test (2026-11-11). None needs a
wwMcp change. The test problem, on the WeBWorK dev server (six approved
questions, owner `mcptest`, tag `mathtest`, `q_mcptest_0030`-`0035`):

```perl
DOCUMENT();
loadMacros("PGstandard.pl", "wwapi.pl");
wwapi_problem("single_mean", kind => "state_hypotheses,tf,mc",
              tf => 4, mc => 2,
              concept_user => "mcptest", concept_tag => "mathtest");
ENDDOCUMENT();
```

- **Unicode fix not confirmed.** `wwapi.pl` 2026-11-11d should fix garbled
  non-ASCII text. Re-run the problem: the stems labelled `math test 2` and
  `math test 6` (and test 6's choices) should show real symbols (μ, α, √),
  not `Î¼`, `Î±`, `â`.
- **Hardcopy never checked.** The PDF view takes a different escape path
  (`_wwapi_tex_escape`); look at tests 1, 3, 4 and 5 (the LaTeX ones) there.
- **`q_dave_0064`** (approved, tag `ch7`, on dev) still reads
  `H0: mu = 50 against Ha: mu != 50`. It should use `\(H_0: \mu = 50\)` and
  `\(H_A: \mu \neq 50\)`. Owned by `dave`, so the `mcptest` key cannot edit
  it: fix it on the Concept questions page or with a `dave` profile.

## Later phases

- Practice-question scaffolds (draft via server, save onto the scenario,
  review gate, per-kind preview): `/v1/draft/scaffolds`, 409
  `scaffolds_need_review`, mark reviewed.
- Pool routes (`/v1/pools*`, `/v1/scenarios/<id>/pools`), saved-problems CRUD
  (`/v1/problems*`) and `/v1/library`.
- wwApi v0.5.x kinds (`labelled_props`, per-method `select`, generated
  hypotheses, two-way ANOVA preview plot): one `KIND_HELP` entry per new kind.
- RPC librarian: a long-lived `pi --mode rpc` pool reader behind an
  `ask_librarian` tool, once pools or sessions outgrow the one-shot check.
- In-session activation (hidden server + a menu toggle) if `mcp-menu` returns.
- Hermetic wwApi for the smoke test (own db copy, own port).
- Digest mode for the pool subagent (coverage map before drafting).
