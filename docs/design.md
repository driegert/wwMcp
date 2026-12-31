# wwMcp design

Decisions from the 2026-11-10 design session (Dave + Claude) and the
sessions since, by topic. wwMcp is a pure client of wwApi `/v1`; it reuses no
wwUtils code. The tools themselves: [tools.md](tools.md).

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
  Wiring: [pi/INSTALL.md](../pi/INSTALL.md).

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

Tier 2 tools have their own names so the pi guard matches on tool name alone.

## Vocabulary: archived

wwApi's verb and status are still `retire` / `retired`; tool names and
agent-facing text say "archive". List filters accept `status="archived"`;
the rows themselves still read `retired`.

## Questions

**Draft/live split.** Enforced by wwApi, not only here: both edit tools send
`expect_status` with the PATCH and wwApi refuses (409) if the row is in
another status, so an approve landing mid-edit cannot turn a draft edit into a
live one.

**Method on a question** (2026-11-11, wwApi schema v6). A concept question
may carry `sub_method`; null means general. It rides the existing question
tools, so there is no new tool and no guard change: on a draft it is free, on
an approved question it goes through `edit_live_question` because it changes
which bundles can draw the question. Key presence is the contract: absent
keeps, null (also `""` or `"general"`) clears. The allowed methods are read
from `GET /v1/methods` (what the `tf` kind applies to), never copied here.
The drafting model is never given a method.

**Archive, restore, delete** (2026-11-12, wwApi schema v7). `list_questions`
accepts `status="archived"`, and its compact rows carry `deletable` (a draft
with `ever_approved` false). One `archive_question` covers drafts and
approved rows: the guard is keyed on the tool name, and archiving an approved
row shrinks a pool. `delete_question_draft` is confirmed because it cannot be
undone, and a draft may be the instructor's own from the web page; it checks
the row first for a clear message and wwApi re-checks inside the write.
Editing or tagging an archived row is refused here with a pointer to
`restore_question`.

## Scenarios

**Lifecycle** (2026-11-18, wwApi v0.2-v0.5). Scenarios get the question
verbs: `archive_scenario`, `restore_scenario` (back as a draft; its parked
pools return on approve) and `delete_scenario_draft` (never-approved drafts;
checked here first, re-checked by wwApi). `tag_live` refuses an own scenario
that is not approved.

**Growth** (same date). `grow_scenario` raises `bank_seeds` to a new total in
the background (poll `scenario_status`); confirmed because students on
unfrozen seeds draw new numbers.

**No live edit.** There is no `edit_live_scenario`: wwApi only edits
draft/failed scenarios, so a scenario fix is unapprove -> edit -> approve
(seed block is stable across that).

## One-way ANOVA and framing

(2026-11-18, wwApi v0.5.) One-way ANOVA is the first single-framing method:
one `body`, no variants, so `authoring_guide` reports `framing`/`bodies` and
`preview_scenario` sends `variants` only for focus methods.

## Field kinds

Field kinds are not listed here. `authoring_guide` surfaces the spec's
`kind_shapes` lines as `value_shapes`; `logic.KIND_HELP` is the fallback for a
wwApi that does not send them. `kind_shapes` is used only when every value is
one non-blank line of bounded length; otherwise it is ignored whole, and it is
never passed through in `spec`. A kind with no line in either source makes
`authoring_guide` fail for that method until wwApi describes it or wwMcp is
updated.

## Computed problems

(2026-12-30.) wwApi's field spec carries `builder`: `"templates"` for a method
authored as fields, `"definition"` for computed problems (one JSON document
that an engine turns into many versions; its spec has no fields). A spec with
no `builder` is a field-built method on an older wwApi. Every test is on
`builder`, never on the method's name; `sub_method="computed"` is only the
default argument.

**Three new tools, the rest shared.** `preview_computed`,
`save_computed_draft` and `update_computed_draft` differ from the scenario
tools in what they take and show. A saved computed problem is a scenario, so
status, approve, grow, tag, archive, restore and delete are the existing
tools. `authoring_guide` returns the definition's schema. Each preview tool
refuses the other kind and names the right tool. `save_scenario_draft` and
`update_scenario_draft` are not gated; wwApi validates what they send.

**A definition travels as a file path.** wwApi takes it as JSON text inside a
JSON string and stores it byte for byte. A file avoids an agent escaping it by
hand, keeps it out of the context, and leaves the instructor a source copy.
The tool sends the file's exact text, and only if it is a JSON object of at
most 64 kB that has every key wwApi's schema requires, so a wrong path cannot
send another JSON file (a config with keys, say).

**A preview can fail with HTTP 200.** A definition that builds but whose own
check is false, or that wwApi would refuse to serve, comes back 200 with no
`payload`. wwMcp reports that as `ok=false`.

**Few versions.** wwApi refuses to approve a definition that makes under ten
versions unless told otherwise. `confirm_few_variants` is a plain flag, sent
only when true; the pi prompt shows it, so the instructor sees it on approval.
It needs no token: unlike `confirm_short`, the finding does not depend on
other people's problems and cannot change between the two calls.

**Tier.** The three tools are free: they change nothing students see. They
need a specially flagged key, and an ordinary labelled key gets 403, returned
with `for_instructor=true`. Give a flagged key to a development profile only.

**Writing rules.** wwApi serves no writing guide for definitions yet, only the
schema, which gives the shape and not the expression language. The guide says
so and points at an existing definition (`DEFINITION_NOTES`).

## Preview errors and the 429 resend

(wwApi v0.5.) `preview_hard_to_satisfy` and `preview_timeout` come back with
`for_instructor=true`, wwApi's message and advice: shown to the instructor,
never resent as is. `preview_busy` (429: wwApi runs one preview at a time,
and a spec-driven one can hold the slot for up to 20 s) is resent 4 times,
2 s apart (`logic.PREVIEW_BUSY_*`).

## Saved-problem impact check and confirm_token

(2026-11-18, wwApi v0.5.) The four tools that take content out of pools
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
control: the check and the write are two calls. `untag_live` is exempt (the
impact route only models removal from every pool).
