"""wwMcp: MCP tools for authoring wwApi content (concept questions, base
scenarios and computed problems). A thin client of wwApi /v1; see docs/design.md for the design.

Tiers: FREE tools read, preview, and work on drafts. CONFIRMED tools change
what students are served or draw, or cannot be undone (delete); the pi guard extension
prompts the instructor on each call, keyed on the tool names in
CONFIRMED_TOOLS."""

from __future__ import annotations

import sys
import time
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import logic
from .client import LLM_TIMEOUT, WwApi
from .config import ConfigError, load_profile

CONFIRMED_TOOLS = (
    "approve_question", "unapprove_question",
    "approve_scenario", "unapprove_scenario",
    "edit_live_question", "tag_live", "untag_live",
    "archive_question", "delete_question_draft",
    "archive_scenario", "delete_scenario_draft", "grow_scenario",
)

INSTRUCTIONS = """\
Author wwApi content for an instructor: concept questions (true/false,
multiple choice), base scenarios for randomized statistics questions, and
computed problems (one JSON definition that makes many versions of a problem).

Working rules:
1. Call authoring_guide before writing anything; it carries the house rules.
2. Call list_pools first and reuse an existing tag spelling exactly. A new tag
   needs the instructor's agreement in chat.
3. Review, then save. Show candidates to the instructor (scenarios as
   preview_scenario output: every framing for a focus method, the one text
   for a single-framing method) and save only what they accept. A question or
   scenario can be deleted only while it is a draft that was never approved
   (delete_question_draft, delete_scenario_draft); after that it can only be
   archived (archive_question, archive_scenario), which restore_question /
   restore_scenario undo.
4. approve_*, unapprove_*, edit_live_question, tag_live, untag_live,
   archive_question, archive_scenario and grow_scenario change what students
   see, and delete_question_draft / delete_scenario_draft cannot be undone.
   Only call them when the instructor asks.
5. unapprove_* and archive_* first check which saved problems the removal
   would leave short (best effort: the check and the write are two calls). If
   refused for that, show the instructor the refusal's findings (or that the
   impact is unknown). Only if they still want it, call again with
   confirm_short set to that refusal's confirm_token. Never invent a token: a
   wrong or stale one is refused again with the current findings.
6. A failed call returns ok=false with wwApi's message and any `issues`; fix
   those and retry rather than rephrasing blindly. A failure with
   for_instructor=true is shown to the instructor, not retried as is.
7. A computed problem is a scenario too: preview_computed, save_computed_draft
   and update_computed_draft take the path of a .json definition file; every
   other scenario tool (status, approve, grow, tag, archive) works on it by
   scenario_id. Preview at least three seeds and check the arithmetic of each
   before showing it. The definition file stays the instructor's source copy.
"""

GUIDE_PREFACE = (
    "These are the house rules wwApi's own drafting model is given. Follow "
    "the content rules. Ignore the lines about reply format ('Reply with JSON "
    "only', 'return the COMPLETE updated field set'): you submit through "
    "tools, not by replying with JSON."
)

QUESTION_SHAPE = {
    "true_false": {
        "format": "tf", "text": "<one declarative statement>",
        "is_true": True, "tags": ["<pool tag>"],
    },
    "multiple_choice": {
        "format": "mc", "text": "<stem>",
        "choices": [
            {"text": "<correct choice>", "correct": True},
            {"text": "<distractor>", "correct": False},
        ],
        "tags": ["<pool tag>"],
    },
    "notes": [
        "multiple choice: 3-5 choices, exactly one correct",
        "tags: lowercase, ^[a-z0-9][a-z0-9_-]{0,63}$; a question with no tag "
        "is never served, even once approved",
        "webwork: optional boolean, default true",
        "sub_method: optional. Leave it out (or null) for a general question, "
        "which any practice bundle may draw. A method name restricts the "
        "question to bundles that draw that method; see `methods`. The "
        "instructor decides this, so do not set one unless they asked",
    ],
}

DEFINITION_NOTES = [
    "Write the definition as a .json file and give its absolute path to "
    "preview_computed, save_computed_draft and update_computed_draft.",
    "The schema gives the shape only. wwApi checks the rest and names each "
    "problem in `issues`, or in `where` and `reason`.",
    "Work from a definition that already works: ask the instructor for one, or "
    "read one of theirs with list_scenarios (sub_method, include_fields=true).",
    "Put an independent check of every answer in `checks`: a wrong key is "
    "wrong for every student.",
]

PRACTICE_NOTE = (
    'Practice fields (group "scaffolds", ids in practice_fields) are optional '
    "and all-or-none; wwMcp has no practice-question workflow yet, so leave "
    "them out unless the instructor asks."
)

mcp = MCPServer("wwapi", instructions=INSTRUCTIONS, log_level="WARNING")
_api: WwApi | None = None
_sleep = time.sleep  # tests patch this


def api() -> WwApi:
    global _api
    if _api is None:
        _api = WwApi(load_profile())
    return _api


def _fail(message: str, **extra: Any) -> dict[str, Any]:
    return {"ok": False, "error": message, **extra}


def _bad_id(*ids: str) -> dict[str, Any] | None:
    """Ids go into URL paths; refuse anything that is not a plain wwApi id."""
    for i in ids:
        if not logic.valid_id(i):
            return _fail(f"not a valid id: {i!r}")
    return None


def _edit_question(
    question_id: str, changes: dict[str, Any], *, expect: str, other_tool: str,
) -> dict[str, Any]:
    """Shared body of update_question_draft / edit_live_question. `expect` is
    the status the row must have. It is checked here for a clear message and
    AGAIN by wwApi (expect_status) inside the write, so an approve that lands
    between the two cannot turn a draft edit into a live one."""
    if (bad := _bad_id(question_id)):
        return bad
    if not isinstance(changes, dict) or not changes:
        return _fail("changes is empty")
    if "format" in changes:
        return _fail("format cannot be changed; create a new question instead")
    # A misspelt key (`submethod`) would otherwise be dropped by the allowlist
    # and the edit reported as a success that changed less than was asked.
    unknown = sorted(k for k in changes if k not in logic.CHANGE_KEYS)
    if unknown:
        return _fail(
            f"changes holds keys that cannot be edited: {', '.join(map(str, unknown))}. "
            f"Editable: {', '.join(k for k in logic.CHANGE_KEYS if k != 'format')}. "
            "Nothing was changed."
        )
    if expect == "approved" and "tags" in changes:
        return _fail("tags cannot change here; use tag_live / untag_live")
    row, err = _question_row(question_id)
    if err:
        return err
    gate = logic.draft_gate if expect == "draft" else logic.live_gate
    refusal = gate(row, question_id, other_tool)
    if refusal:
        return _fail(refusal)
    try:
        patch = logic.to_wire_question(changes, fmt=row["format"])
    except ValueError as e:
        return _fail(str(e))
    patch.pop("format", None)
    patch["expect_status"] = expect
    return api().patch(f"/v1/questions/{question_id}", json=patch)


def _question_row(question_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(row, error_response). row is None when the id is not the caller's."""
    r = api().get("/v1/questions")
    if not r["ok"]:
        return None, r
    rows = logic.filter_questions(r.get("questions") or [], question_id=question_id)
    return (rows[0] if rows else None), None


def _scenario_rows(owner: str = "mine") -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
    r = api().get("/v1/scenarios")
    if not r["ok"]:
        return [], r
    rows = list(r.get("mine") or [])
    if owner == "all":
        seen = {x.get("scenario_id") for x in rows}
        rows += [x for x in (r.get("approved") or []) if x.get("scenario_id") not in seen]
    return rows, None


def _scenario_row(scenario_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(row, error_response). row is None when the id is not the caller's."""
    rows, err = _scenario_rows("mine")
    if err:
        return None, err
    hit = logic.filter_scenarios(rows, scenario_id=scenario_id)
    return (hit[0] if hit else None), None


def _impact_gate(
    *, questions: list[str] = (), scenarios: list[str] = (),
    tool: str, confirm_short: str,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(summary, refusal). Asks wwApi what removing these from every pool does
    to saved problems. A blocking result, or a check that failed or could not
    be read, refuses with a `confirm_token` digest of those findings; the write
    goes ahead only when nothing blocks or confirm_short equals the token of
    THIS check, so an override cannot be set before a refusal was shown and
    does not carry over to findings that changed. summary is None when the
    check failed (and the caller confirmed anyway). Best effort: the check and
    the write are two calls, and the pi prompt is what makes confirm_short an
    instructor's word."""
    body = {}
    if questions:
        body["remove_questions"] = list(questions)
    if scenarios:
        body["remove_scenarios"] = list(scenarios)
    ids = [*questions, *scenarios]
    r = api().post("/v1/problems/impact", json=body)
    error = r.get("error") if not r["ok"] else logic.impact_malformed(r)
    summary = None if error else logic.impact_summary(r)
    if summary is not None and not summary["blocking"]:
        return summary, None
    token = logic.impact_token(tool, ids, summary)
    if confirm_short and confirm_short == token:
        return summary, None
    note = logic.TOKEN_MISMATCH if confirm_short else ""
    if summary is None:
        return None, _fail(
            logic.impact_unknown_refusal(tool, error, token, note),
            impact_unknown=True, confirm_token=token,
        )
    return summary, _fail(
        logic.impact_refusal(summary, tool, token, note),
        impact=summary, confirm_token=token,
    )


def _with_impact(reply: dict[str, Any], summary: dict[str, Any] | None) -> dict[str, Any]:
    """Attach the impact check to a write that went through."""
    if not reply.get("ok"):
        return reply
    if summary is None:
        reply["impact_unknown"] = True
    elif any(summary[k] for k in ("short", "affected", "not_assessed", "other_instructors")):
        reply["impact"] = summary
    return reply


def _gated_write(
    path: str, *, tool: str, confirm_short: str,
    questions: list[str] = (), scenarios: list[str] = (), json: Any = None,
) -> dict[str, Any]:
    summary, refusal = _impact_gate(
        questions=questions, scenarios=scenarios, tool=tool, confirm_short=confirm_short,
    )
    if refusal:
        return refusal
    return _with_impact(api().post(path, json=json), summary)


def _preview_post(body: dict[str, Any]) -> dict[str, Any]:
    """POST a preview; resend a 429 preview_busy a few times (one preview runs
    at a time on wwApi). Hard-to-satisfy and timeouts are never resent."""
    r = api().post("/v1/draft/preview", json=body, timeout=LLM_TIMEOUT)
    for _ in range(logic.PREVIEW_BUSY_RETRIES):
        if not (r.get("http_status") == 429 and r.get("code") == "preview_busy"):
            break
        _sleep(logic.PREVIEW_BUSY_WAIT)
        r = api().post("/v1/draft/preview", json=body, timeout=LLM_TIMEOUT)
    return r


def _definition_schema(
    spec: dict[str, Any],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """(JSON Schema, error_response) of a definition method."""
    path = logic.schema_path(spec)
    if path is None:
        return None, _fail(
            f"wwApi gave no usable schema path for {spec.get('sub_method')}; update wwMcp",
            for_instructor=True,
        )
    schema = api().get(path)
    if not schema["ok"]:
        return None, schema
    # No list of required keys would let any JSON file through read_definition.
    if not (isinstance(schema.get("required"), list) and schema["required"]):
        return None, _fail("wwApi's definition schema names no required keys; update wwMcp",
                           for_instructor=True)
    return {k: v for k, v in schema.items() if k not in ("ok", "http_status")}, None


def _definition_guide(spec: dict[str, Any], sub_method: str) -> dict[str, Any]:
    """authoring_guide for a method written as one definition document."""
    schema, err = _definition_schema(spec)
    if err:
        return err
    return {
        "ok": True, "kind": "scenario", "sub_method": sub_method,
        "builder": logic.DEFINITION, "how_to_write": DEFINITION_NOTES,
        "schema": schema,
    }


def _read_definition_for(
    sub_method: str, definition_path: str,
) -> tuple[str | None, dict[str, Any] | None]:
    """(definition text, error_response): the method must be one that wwApi
    builds from a definition, and the file must look like one."""
    spec = api().get("/v1/scenario-fields", sub_method=sub_method)
    if not spec["ok"]:
        return None, spec
    if (refusal := logic.builder_refusal(spec, logic.DEFINITION)):
        return None, _fail(**refusal)
    schema, err = _definition_schema(spec)
    if err:
        return None, err
    text, err = logic.read_definition(definition_path, schema["required"])
    return text, (_fail(err) if err else None)


# --------------------------------------------------------------------------
# FREE: read and guidance


@mcp.tool()
def whoami() -> dict[str, Any]:
    """Which wwApi this server is bound to (profile, base URL) and the
    instructor label of its key. Check this before any write if unsure
    whether you are on dev or prod."""
    a = api()
    r = a.get("/v1/whoami")
    r["profile"] = a.profile.name
    r["base_url"] = a.profile.base_url
    return r


@mcp.tool()
def authoring_guide(kind: str, format: str = "", sub_method: str = "") -> dict[str, Any]:
    """The rules and field spec for writing one kind of content. Call before
    drafting, and pass the result to any subagent you delegate drafting to.

    kind="question": give format ("tf" or "mc"). Returns the house rules and
      the object shape save_question_drafts accepts.
    kind="scenario": give sub_method for that method's rules and ordered field
      spec (ids, kinds, limits, required placeholders), plus `framing` /
      `framing_note` (how many bodies a student reads), `value_shapes` (the
      JSON each field kind takes) and `flat_rule`. Omit sub_method to list the
      methods written as fields. sub_method="computed" (computed problems, not
      in that list) returns the JSON Schema of a definition instead."""
    a = api()
    if kind == "question":
        fmt = logic.canonical_format(format)
        if not fmt:
            return _fail("format must be tf (true_false) or mc (multiple_choice)")
        r = a.get("/v1/draft/questions/prompt", format=fmt)
        if not r["ok"]:
            return r
        out = {
            "ok": True, "kind": "question", "format": fmt,
            "how_to_read": GUIDE_PREFACE,
            "house_rules": r.get("system_prompt"),
            "shape": QUESTION_SHAPE[fmt],
            "shape_notes": QUESTION_SHAPE["notes"],
        }
        m = a.get("/v1/methods")
        methods = logic.concept_methods(m) if m["ok"] else None
        if methods is None:
            out["methods_unavailable"] = (
                "this wwApi did not list the methods a question can be pinned "
                "to. Save questions as general (no sub_method) and tell the "
                "instructor."
            )
        else:
            out["methods"] = methods
        return out
    if kind == "scenario":
        if not sub_method:
            return a.get("/v1/scenario-fields")
        spec = a.get("/v1/scenario-fields", sub_method=sub_method)
        if not spec["ok"]:
            return spec
        if logic.builder_of(spec) == logic.DEFINITION:
            return _definition_guide(spec, sub_method)
        if (refusal := logic.builder_refusal(spec, logic.TEMPLATES)):
            return _fail(**refusal)
        unknown = logic.unknown_kinds(spec)
        if unknown:
            kinds = ", ".join(sorted({str(u["kind"]) for u in unknown}))
            ids = ", ".join(str(u["id"]) for u in unknown)
            return _fail(
                f"no usable description of field kind(s) {kinds} (fields {ids}) from "
                f"wwApi or in this wwMcp; update wwApi or wwMcp before authoring {sub_method}",
                unknown_kinds=unknown,
                spec={k: v for k, v in spec.items() if k != "kind_shapes"},
            )
        try:
            framing = logic.preview_framing(spec)
        except ValueError as e:
            return _fail(str(e))
        out: dict[str, Any] = {
            "ok": True, "kind": "scenario", "sub_method": sub_method,
            "how_to_read": GUIDE_PREFACE,
        }
        for k in ("framing", "bodies", "practice_fields", "spec_driven"):
            if k in spec:
                out[k] = spec[k]
        out["framing_note"] = logic.framing_note(framing, spec.get("bodies"))
        present = {f.get("kind") for f in spec.get("fields") or [] if isinstance(f, dict)}
        out["value_shapes"] = {k: v for k, v in logic.kind_lines(spec).items() if k in present}
        out["flat_rule"] = logic.FLAT_RULE
        out["practice_note"] = PRACTICE_NOTE
        rules = a.get("/v1/draft/chat/prompt", sub_method=sub_method)
        if rules["ok"]:
            out["house_rules"] = rules.get("system_prompt")
        else:
            out["house_rules"] = None
            out["house_rules_unavailable"] = (
                "this wwApi does not serve the scenario rules yet "
                f"({rules.get('http_status')}). Work from the field spec, check every "
                "draft with preview_scenario, and tell the instructor the rules "
                "were not available."
            )
        # kind_shapes is surfaced only as value_shapes, after it has been checked
        out["spec"] = {k: v for k, v in spec.items()
                       if k not in ("ok", "http_status", "kind_shapes")}
        return out
    return _fail('kind must be "question" or "scenario"')


@mcp.tool()
def list_pools(kind: str = "both", tag: str = "", user: str = "") -> dict[str, Any]:
    """Existing tags and pool sizes. A pool is (user, tag); its exact tag
    string is what serves questions, so reuse spellings from here.

    kind: "questions", "scenarios" or "both". tag/user filter (default: every
    instructor's pools)."""
    r = api().get("/v1/tags", kind=kind, tag=tag, user=user)
    if not r["ok"]:
        return r
    out: dict[str, Any] = {"ok": True}
    if "pools" in r:
        out["scenario_pools"] = r["pools"]
    if "questions" in r:
        counts: dict[tuple[str, str], int] = {}
        for row in r["questions"] or []:
            key = (row.get("user_id"), row.get("tag"))
            counts[key] = counts.get(key, 0) + 1
        out["question_pools"] = [
            {"user_id": u, "tag": t, "n": n} for (u, t), n in sorted(counts.items())
        ]
    return out


@mcp.tool()
def list_questions(
    tag: str = "", format: str = "", status: str = "",
    question_id: str = "", compact: bool = True, sub_method: str = "",
) -> dict[str, Any]:
    """Your own concept questions (the key's instructor), filtered.

    tag / format ("tf"|"mc") / status ("draft"|"approved"|"archived") narrow
    the list; question_id fetches one. An archived question's status reads
    "retired" in the rows (wwApi's word for it). sub_method keeps the
    questions pinned to that method; sub_method="general" keeps the ones with
    no method (each row's sub_method is null when general). compact=true
    (default) returns id, stem, correct answer, tags, method, status and
    `deletable` (true = delete_question_draft will work; otherwise the row
    can only be archived); compact=false returns full objects with every
    choice (use it before editing one)."""
    if format and not logic.canonical_format(format):
        return _fail("format must be tf (true_false) or mc (multiple_choice)")
    if status and status not in logic.STATUSES and status not in logic.STATUS_ALIASES:
        return _fail("status must be one of: draft, approved, archived")
    sub_method = sub_method.strip()
    if sub_method and sub_method.lower() != logic.GENERAL:
        # A misspelt method would read as "nothing is pinned to it" (n=0).
        m = api().get("/v1/methods")
        known = logic.concept_methods(m) if m["ok"] else None
        if known is not None and sub_method not in known:
            return _fail(
                f'sub_method must be "general" or one of: {", ".join(known)}'
            )
    r = api().get("/v1/questions")
    if not r["ok"]:
        return r
    rows = logic.filter_questions(
        r.get("questions") or [], tag=tag, fmt=format, status=status,
        question_id=question_id, sub_method=sub_method,
    )
    if compact:
        rows = [logic.compact_question(x) for x in rows]
    return {"ok": True, "n": len(rows), "questions": rows}


@mcp.tool()
def list_scenarios(
    sub_method: str = "", status: str = "", scenario_id: str = "",
    owner: str = "mine", include_fields: bool = False,
) -> dict[str, Any]:
    """User-authored scenarios. owner="mine" (default; every status) or "all"
    (adds other instructors' approved ones). Filter by sub_method, status
    ("draft"|"approved"|"archived"; an archived row reads "retired"), or one
    scenario_id. include_fields=true adds the authored fields (use it before
    editing one). Your rows carry `deletable` (true = delete_scenario_draft
    will work), `ever_approved`, `parked_pools`, and growth keys (bank_seeds,
    growing_to, grow_error)."""
    rows, err = _scenario_rows(owner)
    if err:
        return err
    rows = logic.filter_scenarios(
        rows, sub_method=sub_method, status=status, scenario_id=scenario_id
    )
    rows = [logic.scenario_view(x, include_fields) for x in rows]
    return {"ok": True, "n": len(rows), "scenarios": rows}


@mcp.tool()
def scenario_status(scenario_id: str) -> dict[str, Any]:
    """Where one of your scenarios is: draft, generating, approved, failed or
    retired (archived). Poll this after approve_scenario (generation takes a
    while) and after grow_scenario, until `growing_to` is gone; bank_seeds,
    solutions, skipped_seeds and grow_error appear when they apply.

    A computed problem can take several minutes: `progress` counts the versions
    built so far. If it is back in "draft", `job_error` says why nothing was
    kept. `report` gives rows, how many are distinct, and grid_size (how many
    versions the definition can make, null when not countable)."""
    if (bad := _bad_id(scenario_id)):
        return bad
    return api().get("/v1/scenarios/status", scenario_id=scenario_id)


# --------------------------------------------------------------------------
# FREE: draft work


@mcp.tool()
def preview_scenario(
    sub_method: str, fields: dict[str, Any],
    preview_seed: int = 1, full: bool = False,
) -> dict[str, Any]:
    """Validate scenario fields and render them as a student would see them.
    Saves nothing. Returns the rendered text for one draw and the drawn
    values. A focus method (framing "focus") also returns `variants`, the six
    focus x direction framings; a student sees exactly ONE, so each must read
    correctly alone. A single-framing method returns its one text. Show these
    to the instructor before saving. Invalid fields return ok=false with
    `issues`; a failure with for_instructor=true carries `advice`.

    preview_seed changes the drawn numbers. full=true returns wwApi's whole
    reply (data, solution) instead of the trimmed view."""
    spec = api().get("/v1/scenario-fields", sub_method=sub_method)
    if not spec["ok"]:
        return spec
    if (refusal := logic.builder_refusal(spec, logic.TEMPLATES)):
        return _fail(**refusal)
    try:
        framing = logic.preview_framing(spec)
    except ValueError as e:
        return _fail(str(e))
    body: dict[str, Any] = {
        "sub_method": sub_method, "fields": fields, "preview_seed": preview_seed,
    }
    if framing == "focus":
        body["variants"] = True
    r = _preview_post(body)
    if not r["ok"]:
        return logic.preview_failure(r)
    framing = r.get("framing") or framing
    if full:
        return {**r, "framing": framing}
    return logic.trim_preview(r, framing)


@mcp.tool()
def preview_computed(
    definition_path: str, preview_seed: int = 1, full: bool = False,
    sub_method: str = "computed",
) -> dict[str, Any]:
    """Build one version of a computed problem from a definition file and show
    it as a student would get it, with every answer, explanation and value.
    Saves nothing. definition_path: absolute path of a .json file.

    preview_seed picks the version: check several. ok=false with
    `failed_checks` means the definition's own check is false for this
    version; with `wire_issues`, that wwApi would refuse to serve it; with
    `issues` or `where`/`reason`, that the definition is not valid. Can take up
    to two minutes. full=true returns wwApi's whole reply under `reply`."""
    text, err = _read_definition_for(sub_method, definition_path)
    if err:
        return err
    r = _preview_post({
        "sub_method": sub_method, "fields": {"definition": text},
        "preview_seed": preview_seed,
    })
    if not r["ok"]:
        return logic.computed_failure(r)
    out = logic.trim_computed_preview(r)
    return {**out, "reply": r} if full else out


@mcp.tool()
def save_computed_draft(definition_path: str, sub_method: str = "computed") -> dict[str, Any]:
    """Save a computed problem as a new draft and return its scenario_id. The
    definition file is stored exactly as it is; its own `title` becomes the
    scenario's. Run preview_computed first and save only after the instructor
    accepts what it showed. A draft that was never approved can be deleted
    with delete_scenario_draft."""
    text, err = _read_definition_for(sub_method, definition_path)
    if err:
        return err
    return logic.computed_failure(api().post(
        "/v1/scenarios", json={"sub_method": sub_method, "fields": {"definition": text}},
    ))


@mcp.tool()
def update_computed_draft(scenario_id: str, definition_path: str) -> dict[str, Any]:
    """Replace the definition of one of your draft computed problems with the
    whole of the given file. Check it with preview_computed first. An approved
    one cannot be edited; the route is unapprove_scenario, this,
    approve_scenario, and it changes what students not yet served will get."""
    if (bad := _bad_id(scenario_id)):
        return bad
    row, err = _scenario_row(scenario_id)
    if err:
        return err
    if row is None:
        return _fail(f"no such scenario of yours: {scenario_id}")
    text, err = _read_definition_for(row.get("sub_method") or "", definition_path)
    if err:
        return err
    return logic.computed_failure(api().patch(
        "/v1/scenarios", json={"scenario_id": scenario_id, "fields": {"definition": text}},
    ))


@mcp.tool()
def save_question_drafts(questions: list[dict[str, Any]]) -> dict[str, Any]:
    """Save accepted concept questions as drafts. All or nothing: if any
    question is invalid nothing is saved and `issues` names each failing
    index (0-based) so you can fix and resend. Only save what the instructor
    accepted; a draft saved by mistake can go with delete_question_draft
    while it has never been approved.

    Each question, short form:
      {"format": "tf", "text": "...", "is_true": true, "tags": ["tag"]}
      {"format": "mc", "text": "...", "tags": ["tag"],
       "choices": [{"text": "...", "correct": true}, {"text": "...", "correct": false}, ...]}
    Optional on either: "sub_method": "<method>" pins the question to one
    method (authoring_guide lists them); leave it out for a general question.
    A candidate object from server_draft_questions is also accepted as it
    came back; add "tags": ["<tag>"] to each one first. Returns the saved
    questions with their new ids."""
    if not questions:
        return _fail("questions is empty")
    wire, issues = [], []
    for i, q in enumerate(questions):
        try:
            wire.append(logic.to_wire_question(q))
        except ValueError as e:
            issues.append({"index": i, "problems": [str(e)]})
    if issues:
        return _fail("one or more questions could not be read; nothing was saved", issues=issues)
    return api().post("/v1/questions", json={"questions": wire})


@mcp.tool()
def save_scenario_draft(sub_method: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Save a scenario as a new draft and return its scenario_id. Run
    preview_scenario first and save only after the instructor accepts the
    preview. A draft that was never approved can be deleted with
    delete_scenario_draft. Invalid fields return `issues`."""
    return api().post("/v1/scenarios", json={"sub_method": sub_method, "fields": fields})


@mcp.tool()
def update_question_draft(question_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    """Edit one of your DRAFT concept questions. `changes` holds only the
    parts to change: text, tags (replaces the set), webwork, sub_method,
    and/or the answer (is_true for true/false, choices for multiple choice).
    sub_method: a method name pins the question to it, null makes it general
    again; leave the key out to keep what it has. Format cannot change.
    Refuses approved questions; edit_live_question is for those."""
    return _edit_question(
        question_id, changes, expect="draft", other_tool="edit_live_question"
    )


@mcp.tool()
def restore_question(question_id: str) -> dict[str, Any]:
    """Bring one of your ARCHIVED concept questions back as a draft, with the
    tags it had when it was archived. It is not served again until the
    instructor has it approved. Refused unless the question is archived."""
    if (bad := _bad_id(question_id)):
        return bad
    return api().post(f"/v1/questions/{question_id}/restore")


@mcp.tool()
def restore_scenario(scenario_id: str) -> dict[str, Any]:
    """Bring one of your ARCHIVED scenarios back as a draft. Its pools come
    back only when it is approved again. Refused unless it is archived."""
    if (bad := _bad_id(scenario_id)):
        return bad
    return api().post(f"/v1/scenarios/{scenario_id}/restore")


@mcp.tool()
def update_scenario_draft(scenario_id: str, fields: dict[str, Any]) -> dict[str, Any]:
    """Replace the fields of one of your draft (or failed) scenarios. Send the
    COMPLETE field set, not a diff: read it with list_scenarios
    (include_fields=true), change it, check with preview_scenario, then send.
    An approved scenario cannot be edited; the route is unapprove_scenario,
    edit, approve_scenario (its seed block is unchanged by that cycle)."""
    if (bad := _bad_id(scenario_id)):
        return bad
    return api().patch("/v1/scenarios", json={"scenario_id": scenario_id, "fields": fields})


@mcp.tool()
def server_draft_questions(
    format: str, source_path: str, n: int = 10, guidance: str = "",
    revise_question: dict[str, Any] | None = None, instruction: str = "",
) -> dict[str, Any]:
    """Have wwApi's own drafting model write concept-question candidates from
    a source file (lecture notes, a .qmd). This tool reads the file itself, so
    the text never passes through your context. Nothing is saved; review the
    candidates with the instructor, then save_question_drafts.

    format "tf"|"mc"; source_path absolute, UTF-8, at most 40000 characters;
    n 1-20; guidance = optional steer ("focus on p-value interpretation").
    Revise mode: pass revise_question (one candidate) and instruction (at most
    240 characters) to get that one candidate rewritten."""
    fmt = logic.canonical_format(format)
    if not fmt:
        return _fail("format must be tf (true_false) or mc (multiple_choice)")
    text, err = logic.read_source(source_path)
    if err:
        return _fail(err)
    body: dict[str, Any] = {"format": fmt, "source_text": text}
    if revise_question is not None:
        if not revise_question:
            return _fail("revise_question is empty")
        if not instruction.strip():
            return _fail("instruction is required when revise_question is given")
        if len(instruction) > 240:
            return _fail("instruction must be at most 240 characters")
        try:
            body["question"] = logic.to_wire_question(revise_question, fmt=fmt)
        except ValueError as e:
            return _fail(str(e))
        # The drafting model is never given the method; the instructor sets it.
        body["question"].pop("sub_method", None)
        body["instruction"] = instruction
    else:
        if not 1 <= n <= 20:
            return _fail("n must be between 1 and 20")
        body["n"] = n
        if guidance.strip():
            body["guidance"] = guidance
    return api().post("/v1/draft/questions", json=body, timeout=LLM_TIMEOUT)


@mcp.tool()
def server_draft_scenario(
    sub_method: str, message: str, fields: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Have wwApi's own drafting model write or revise scenario fields.
    message = what you want ("a scenario about maple syrup sugar content").
    Pass the current `fields` to revise them. Returns a complete field set;
    nothing is saved. Check it with preview_scenario. A field returned as null
    (an optional range) means the model removed it: send it back as is or
    drop the key."""
    body: dict[str, Any] = {"sub_method": sub_method, "message": message}
    if fields:
        body["fields"] = fields
    return api().post("/v1/draft/chat", json=body, timeout=LLM_TIMEOUT)


# --------------------------------------------------------------------------
# CONFIRMED: these change what students are served


@mcp.tool()
def approve_question(question_id: str) -> dict[str, Any]:
    """CONFIRMED. Approve a draft concept question: it joins the pool of each
    of its tags and can be drawn by students at once. With no tags it approves
    but is never served. Undo with unapprove_question."""
    if (bad := _bad_id(question_id)):
        return bad
    return api().post(f"/v1/questions/{question_id}/approve")


@mcp.tool()
def unapprove_question(question_id: str, confirm_short: str = "") -> dict[str, Any]:
    """CONFIRMED. Return an approved concept question to draft. It leaves its
    pools at once; its tags come back as draft tags and reapply on approve.
    Refused if saved problems would go short (or the check fails): show the
    instructor, and only if they still want it call again with confirm_short
    set to the refusal's confirm_token."""
    if (bad := _bad_id(question_id)):
        return bad
    return _gated_write(
        f"/v1/questions/{question_id}/unapprove", tool="unapprove_question",
        confirm_short=confirm_short, questions=[question_id],
    )


@mcp.tool()
def approve_scenario(scenario_id: str, confirm_few_variants: bool = False) -> dict[str, Any]:
    """CONFIRMED. Approve a draft scenario. wwApi generates its seed bank in
    the background (status "generating"); poll scenario_status until
    "approved" or "failed"; a computed problem that could not be built goes
    back to "draft" with `job_error` instead, so stop there too. Once approved it serves by scenario_id and can be
    tagged into pools with tag_live. Undo with unapprove_scenario.

    confirm_few_variants is for computed problems only: leave it out, and set
    it to true only after a few_variants refusal (from this call, or as
    scenario_status's job_error) that the instructor has seen and accepts."""
    if (bad := _bad_id(scenario_id)):
        return bad
    body: dict[str, Any] = {"scenario_id": scenario_id}
    if confirm_few_variants:
        body["confirm_few_variants"] = True
    return logic.computed_failure(api().post("/v1/scenarios/approve", json=body))


@mcp.tool()
def unapprove_scenario(scenario_id: str, confirm_short: str = "") -> dict[str, Any]:
    """CONFIRMED. Return an approved scenario to draft. It stops serving at
    once and leaves every pool (every instructor's tags on it are parked);
    approving it again restores them and regenerates the same seed block.
    Refused if saved problems would go short (or the check fails): show the
    instructor, and only if they still want it call again with confirm_short
    set to the refusal's confirm_token."""
    if (bad := _bad_id(scenario_id)):
        return bad
    return _gated_write(
        f"/v1/scenarios/{scenario_id}/unapprove", tool="unapprove_scenario",
        confirm_short=confirm_short, scenarios=[scenario_id],
    )


@mcp.tool()
def archive_scenario(scenario_id: str, confirm_short: str = "") -> dict[str, Any]:
    """CONFIRMED. Archive one of your scenarios: it stops serving and leaves
    every pool. restore_scenario brings it back as a draft. This is the only
    way to put away a scenario that was ever approved; a draft that never was
    can be deleted instead. Refused while it is generating, and if saved
    problems would go short (or the check fails): show the instructor, and
    only if they still want it call again with confirm_short set to the
    refusal's confirm_token. Its status then reads "retired"."""
    if (bad := _bad_id(scenario_id)):
        return bad
    # wwApi's verb and status are still `retire` / `retired`.
    return _gated_write(
        "/v1/scenarios/retire", tool="archive_scenario", confirm_short=confirm_short,
        scenarios=[scenario_id], json={"scenario_id": scenario_id},
    )


@mcp.tool()
def delete_scenario_draft(scenario_id: str) -> dict[str, Any]:
    """CONFIRMED. Permanently delete one of your DRAFT scenarios that has
    never been approved (list_scenarios shows `deletable`). There is no undo.
    Anything else is refused: use archive_scenario."""
    if (bad := _bad_id(scenario_id)):
        return bad
    row, err = _scenario_row(scenario_id)
    if err:
        return err
    refusal = logic.scenario_delete_refusal(row, scenario_id)
    if refusal:
        return _fail(refusal)
    return api().delete(f"/v1/scenarios/{scenario_id}")


@mcp.tool()
def grow_scenario(scenario_id: str, total: int) -> dict[str, Any]:
    """CONFIRMED. Generate more seeds for one of your APPROVED scenarios.
    total is the new TOTAL of seeds attempted (bank_seeds), not of solutions:
    it must be above the current bank_seeds and at most wwApi's cap (50 by
    default), and some seeds may be skipped. Growing changes the numbers that
    students on unfrozen seeds draw: tell the instructor before growing a
    scenario that is in use. Runs in the background: poll scenario_status
    until growing_to is gone. A growth can fail (grow_error) while the
    scenario stays approved."""
    if (bad := _bad_id(scenario_id)):
        return bad
    return api().post(f"/v1/scenarios/{scenario_id}/grow", json={"total": total})


@mcp.tool()
def edit_live_question(question_id: str, changes: dict[str, Any]) -> dict[str, Any]:
    """CONFIRMED. Edit an APPROVED concept question in place (typo fixes).
    Students who have not yet been served it see the new version. `changes`
    may hold text, webwork, sub_method, and/or the answer (is_true or
    choices). Not format, and not tags: use tag_live / untag_live for those.
    sub_method (a method name, or null for general) changes which practice
    bundles can draw the question, so it can shrink or grow a pool that a
    WeBWorK problem already depends on."""
    return _edit_question(
        question_id, changes, expect="approved", other_tool="update_question_draft"
    )


@mcp.tool()
def archive_question(question_id: str, confirm_short: str = "") -> dict[str, Any]:
    """CONFIRMED. Archive one of your concept questions (draft or approved):
    "not for this term or class". An approved one leaves every pool at once,
    so a pool that a WeBWorK problem draws from gets smaller. An archived
    question cannot be edited or tagged; restore_question brings it back as a
    draft with its tags. This is the only way to put away a question that was
    ever approved; a draft that never was can be deleted instead. Refused if
    saved problems would go short (or the check fails): show the instructor,
    and only if they still want it call again with confirm_short set to the
    refusal's confirm_token."""
    if (bad := _bad_id(question_id)):
        return bad
    # wwApi's verb and status are still `retire` / `retired`.
    return _gated_write(
        f"/v1/questions/{question_id}/retire", tool="archive_question",
        confirm_short=confirm_short, questions=[question_id],
    )


@mcp.tool()
def delete_question_draft(question_id: str) -> dict[str, Any]:
    """CONFIRMED. Permanently delete one of your DRAFT concept questions that
    has never been approved (list_questions shows `deletable`). There is no
    undo and the id is not reused. Anything else (approved, archived, or a
    draft that was approved before) is refused: use archive_question."""
    if (bad := _bad_id(question_id)):
        return bad
    row, err = _question_row(question_id)
    if err:
        return err
    refusal = logic.delete_refusal(row, question_id)
    if refusal:
        return _fail(refusal)
    return api().delete(f"/v1/questions/{question_id}")


def _tag_params(
    tag: str, question_id: str, scenario_id: str, sub_method: str, method_type: str,
    *, gate_own: bool = False,
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    """gate_own (tag_live): refuse one of your own scenarios that is not
    approved, with a usable message instead of wwApi's 404/409."""
    if bool(question_id) == bool(scenario_id):
        return None, _fail("give exactly one of question_id or scenario_id")
    if (bad := _bad_id(question_id or scenario_id)):
        return None, bad
    if question_id:
        row, err = _question_row(question_id)
        if err:
            return None, err
        refusal = logic.live_gate(row, question_id, "update_question_draft (set tags)")
        if refusal:
            return None, _fail(refusal)
        return {"tag": tag, "question_id": question_id}, None
    need_lookup = not (sub_method and method_type)
    if gate_own or need_lookup:
        # One GET serves both the gate (own rows) and the method lookup.
        r = api().get("/v1/scenarios")
        if not r["ok"]:
            return None, r
        own = logic.filter_scenarios(r.get("mine") or [], scenario_id=scenario_id)
        if gate_own and own:
            refusal = logic.scenario_tag_refusal(own[0], scenario_id)
            if refusal:
                return None, _fail(refusal)
        hit = own or logic.filter_scenarios(r.get("approved") or [], scenario_id=scenario_id)
        if hit and need_lookup:
            sub_method = sub_method or hit[0].get("sub_method", "")
            method_type = method_type or hit[0].get("method_type", "")
    if not (sub_method and method_type):
        return None, _fail(
            "sub_method and method_type are required for a scenario that is "
            "not a user scenario (e.g. a bank scenario)"
        )
    return {
        "tag": tag, "method_type": method_type,
        "sub_method": sub_method, "scenario_id": scenario_id,
    }, None


@mcp.tool()
def tag_live(
    tag: str, question_id: str = "", scenario_id: str = "",
    sub_method: str = "", method_type: str = "",
) -> dict[str, Any]:
    """CONFIRMED. Add a served item to one of your pools: an APPROVED concept
    question (question_id) or a servable scenario (scenario_id; a bank
    scenario also needs sub_method and method_type). This changes the pool's
    membership, which changes what un-served students draw. Draft questions
    carry their tags via update_question_draft instead; a scenario of yours
    must be approved first."""
    params, err = _tag_params(
        tag, question_id, scenario_id, sub_method, method_type, gate_own=True,
    )
    if err:
        return err
    return api().request("POST", "/v1/tags", params=params)


@mcp.tool()
def untag_live(
    tag: str, question_id: str = "", scenario_id: str = "",
    sub_method: str = "", method_type: str = "",
) -> dict[str, Any]:
    """CONFIRMED. Remove a served item from one of your pools (your own tag
    rows only). Same arguments as tag_live. No saved-problem check: wwApi's
    impact check covers only removal from every pool, not from one."""
    params, err = _tag_params(tag, question_id, scenario_id, sub_method, method_type)
    if err:
        return err
    return api().request("DELETE", "/v1/tags", params=params)


def main() -> None:
    try:
        a = api()
    except ConfigError as e:
        sys.exit(f"wwmcp: {e}")
    # Bound at launch: an unlabelled key cannot author, so refuse to start.
    # An unreachable server is transient; start anyway and let tools report it.
    who = a.get("/v1/whoami")
    if who["ok"] and not who.get("user"):
        sys.exit(
            f"wwmcp: the key for profile '{a.profile.name}' has no instructor "
            "label; authoring needs a labelled key"
        )
    if who.get("http_status") in (401, 403):
        sys.exit(f"wwmcp: {a.profile.base_url} rejected the key: {who.get('error')}")
    mcp.run("stdio")


if __name__ == "__main__":
    main()
