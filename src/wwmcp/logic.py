"""The logic that lives in wwMcp itself (everything else is a pass-through to
wwApi). Pure functions, unit-tested in tests/test_logic.py."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

SOURCE_TEXT_MAX = 40_000  # wwApi returns 413 above this; never truncate silently

FORMAT_ALIASES = {
    "tf": "true_false",
    "true_false": "true_false",
    "mc": "multiple_choice",
    "multiple_choice": "multiple_choice",
}


STATUSES = ("draft", "approved", "retired")
# wwApi's wire status for an archived question is still `retired`; people and
# agents say "archived". Accepted as a filter word, never sent.
STATUS_ALIASES = {"archived": "retired"}
WIRE_KEYS = ("format", "text", "answer", "tags", "webwork", "sub_method")
GENERAL = "general"  # list filter word for "no method" (sub_method is null)
# Every key an edit's `changes` may hold: the wire keys plus the short forms.
CHANGE_KEYS = WIRE_KEYS + ("is_true", "choices", "randomize_choices")

# wwApi ids: q_<owner>_<NNNN>, <prefix>_<owner>_<NN>, bank ids like sm_01.
# Checked before an id is put in a URL path.
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


def valid_id(item_id: str) -> bool:
    return isinstance(item_id, str) and bool(ID_RE.match(item_id))


def canonical_format(fmt: str) -> str | None:
    return FORMAT_ALIASES.get((fmt or "").strip().lower())


def to_wire_question(q: dict[str, Any], fmt: str | None = None) -> dict[str, Any]:
    """Accept the short authoring form and return wwApi's wire object.

    Short forms:
      true/false : {"format": "tf", "text": ..., "is_true": true, "tags": [...]}
      multiple   : {"format": "mc", "text": ..., "choices": [{"text", "correct"}], "tags": [...]}
    A full wire object (with its own `answer`) passes through untouched, so
    server-drafted candidates can be saved as they came back.

    `fmt` pins the format (edits: the stored row's format wins over anything
    in `q`). Content validation is wwApi's job, but a short-form answer that
    cannot be converted raises ValueError: silently dropping it would turn an
    intended answer change into a text-only edit."""
    if not isinstance(q, dict):
        raise ValueError("each question must be an object")
    q = dict(q)
    fmt = fmt or canonical_format(str(q.get("format", ""))) or q.get("format")
    if fmt is not None:
        q["format"] = fmt
    has_short = [k for k in ("is_true", "choices") if k in q]
    if "answer" in q:
        if has_short:
            raise ValueError(f"give either `answer` or {'/'.join(has_short)}, not both")
    elif has_short:
        if fmt == "true_false":
            if "choices" in q:
                raise ValueError("a true/false question takes `is_true`, not `choices`")
            if not isinstance(q["is_true"], bool):
                raise ValueError("`is_true` must be the JSON boolean true or false, not a string")
            truth = q["is_true"]
            q["answer"] = {
                "format": "true_false",
                "randomize_choices": False,
                "choices": [
                    {"text": "True", "correct": truth},
                    {"text": "False", "correct": not truth},
                ],
            }
        elif fmt == "multiple_choice":
            if "is_true" in q:
                raise ValueError("a multiple-choice question takes `choices`, not `is_true`")
            if not isinstance(q["choices"], list):
                raise ValueError("`choices` must be a list of {text, correct} objects")
            q["answer"] = {
                "format": "multiple_choice",
                "randomize_choices": bool(q.get("randomize_choices", True)),
                "choices": q["choices"],
            }
        else:
            raise ValueError("format must be tf (true_false) or mc (multiple_choice)")
    # sub_method: key PRESENCE is wwApi's contract (absent keeps, null clears
    # to general), so a present key is always sent. "" and "general" are
    # spellings of null; whether a name is a real method is wwApi's check.
    if "sub_method" in q:
        sm = q["sub_method"]
        if sm is not None and not isinstance(sm, str):
            raise ValueError("`sub_method` must be a method name, or null for general")
        sm = (sm or "").strip()
        q["sub_method"] = None if sm.lower() in ("", GENERAL) else sm
    # Allowlist: only wwApi's question fields ever leave here. A caller cannot
    # smuggle status, owner or expect_status through `changes` (wwApi drops
    # unknown keys too; this does not rely on it).
    return {k: q[k] for k in WIRE_KEYS if k in q}


def correct_answer(row: dict[str, Any]) -> str | None:
    choices = (row.get("answer") or {}).get("choices") or []
    for c in choices:
        if isinstance(c, dict) and c.get("correct"):
            return c.get("text")
    return None


def compact_question(row: dict[str, Any]) -> dict[str, Any]:
    """Stem + correct answer only: enough to judge overlap, cheap on context."""
    return {
        "question_id": row.get("question_id"),
        "format": row.get("format"),
        "status": row.get("status"),
        "tags": row.get("tags") or [],
        "sub_method": row.get("sub_method"),
        "deletable": deletable(row),
        "text": row.get("text"),
        "correct": correct_answer(row),
    }


def deletable(row: dict[str, Any]) -> bool:
    """wwApi deletes only a draft that was never approved. False when the
    server does not say (no `ever_approved`: a wwApi with no delete)."""
    return row.get("status") == "draft" and row.get("ever_approved") is False


def delete_refusal(row: dict[str, Any] | None, item_id: str) -> str | None:
    """Refusal message for delete_question_draft, or None to let wwApi decide
    (it re-checks inside the write)."""
    if row is None:
        return f"no such item of yours: {item_id}"
    status = row.get("status")
    if status == "retired":
        return f"{item_id} is already archived; an archived question cannot be deleted."
    if status != "draft":
        return (
            f"{item_id} is {status}; only a draft that was never approved can "
            "be deleted. Use archive_question to take it out of service."
        )
    if row.get("ever_approved") is True:
        return (
            f"{item_id} was approved before, so students may have been served "
            "it and it cannot be deleted. Use archive_question instead."
        )
    return None


def filter_questions(
    rows: list[dict[str, Any]],
    *,
    tag: str = "",
    fmt: str = "",
    status: str = "",
    question_id: str = "",
    sub_method: str = "",
) -> list[dict[str, Any]]:
    """sub_method: a method name keeps the questions pinned to it; "general"
    keeps the ones with no method."""
    want_fmt = canonical_format(fmt) if fmt else None
    status = STATUS_ALIASES.get(status, status)
    sub_method = (sub_method or "").strip()
    want_method = None if sub_method.lower() == GENERAL else sub_method
    out = []
    for r in rows:
        if question_id and r.get("question_id") != question_id:
            continue
        if tag and tag not in (r.get("tags") or []):
            continue
        if want_fmt and r.get("format") != want_fmt:
            continue
        if status and r.get("status") != status:
            continue
        if sub_method and (r.get("sub_method") or None) != want_method:
            continue
        out.append(r)
    return out


def concept_methods(methods_resp: dict[str, Any]) -> list[str] | None:
    """The methods a concept question may be pinned to, from GET /v1/methods:
    what the `tf` kind applies to. None when this wwApi does not say (older
    server, or a response shape this code does not know)."""
    reg = methods_resp.get("kind_registry")
    kinds = list(reg.values()) if isinstance(reg, dict) else reg
    if not isinstance(kinds, list):
        return None
    for k in kinds:
        if isinstance(k, dict) and k.get("kind") == "tf":
            m = k.get("applies_to")
            if isinstance(m, str) and m:
                return [m]
            if isinstance(m, list) and m and all(isinstance(x, str) for x in m):
                return list(m)
    return None


def filter_scenarios(
    rows: list[dict[str, Any]],
    *,
    sub_method: str = "",
    status: str = "",
    scenario_id: str = "",
) -> list[dict[str, Any]]:
    out = []
    for r in rows:
        if scenario_id and r.get("scenario_id") != scenario_id:
            continue
        if sub_method and r.get("sub_method") != sub_method:
            continue
        if status and r.get("status") != STATUS_ALIASES.get(status, status):
            continue
        out.append(r)
    return out


def scenario_view(row: dict[str, Any], include_fields: bool) -> dict[str, Any]:
    """wwApi ships a scenario's authored fields as a JSON string (`fields_json`).
    Return the row with a parsed `fields` object, or with no fields at all."""
    out = {k: v for k, v in row.items() if k not in ("fields_json", "fields")}
    out["deletable"] = deletable(row)
    if include_fields:
        raw = row.get("fields", row.get("fields_json"))
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = None
        out["fields"] = raw
    return out


def draft_gate(row: dict[str, Any] | None, item_id: str, live_tool: str) -> str | None:
    """Refusal message for a drafts-only tool, or None when the row is a draft."""
    if row is None:
        return f"no such item of yours: {item_id}"
    status = row.get("status")
    if status == "draft":
        return None
    if status == "approved":
        return (
            f"{item_id} is approved (live). This tool only edits drafts; "
            f"use {live_tool}, which asks the instructor to confirm."
        )
    if status == "retired":
        return f"{item_id} is archived; restore_question brings it back as a draft first."
    return f"{item_id} is {status}; only drafts can be edited here."


def live_gate(row: dict[str, Any] | None, item_id: str, draft_tool: str) -> str | None:
    """Refusal message for a live-only tool, or None when the row is approved."""
    if row is None:
        return f"no such item of yours: {item_id}"
    status = row.get("status")
    if status == "approved":
        return None
    if status == "draft":
        return f"{item_id} is a draft; use {draft_tool} (no confirmation needed)."
    if status == "retired":
        return (
            f"{item_id} is archived; restore_question brings it back as a "
            "draft, and it serves again once approved."
        )
    return f"{item_id} is {status}; only approved items can be changed here."


def read_source(path: str) -> tuple[str | None, str | None]:
    """Read a source file for server-side drafting -> (text, error)."""
    p = Path(path).expanduser()
    if not p.is_file():
        return None, f"not a file: {p}"
    try:
        text = p.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return None, f"{p} is not UTF-8 text"
    except OSError as e:
        return None, f"could not read {p}: {e}"
    if not text.strip():
        return None, f"{p} is empty"
    if len(text) > SOURCE_TEXT_MAX:
        return None, (
            f"{p} is {len(text)} characters; the limit is {SOURCE_TEXT_MAX}. "
            "Split it or save the relevant section to its own file "
            "(no silent truncation)."
        )
    return text, None


# --------------------------------------------------------------------------
# Scenario authoring: field kinds, framings, previews

# Fallback guidance per field kind, for servers older than the one that sends
# `kind_shapes` in /v1/scenario-fields; delete once production sends it. When
# the server sends it, its lines win (see kind_lines). A kind with no line in
# either source makes authoring_guide refuse that method until wwMcp is updated.
KIND_HELP = {
    "text": "a JSON string (min/max = characters)",
    "textarea": "a JSON string (min/max = characters)",
    "tags": "a flat JSON array of lowercase keywords",
    "select": "one of the field's `options`, as a string",
    "int": "a JSON integer between min and max",
    "range": (
        "a flat pair [low, high] of numbers; integer:true means whole numbers. "
        "optional:true: leave the key out (or null) when unused"
    ),
    "prop_range": "a flat pair [low, high] of proportions between 0 and 1, two decimals at most",
    "labels": (
        "a flat, ordered JSON array of strings (min_items..max_items, item_max "
        "chars each); one list, never numbered keys"
    ),
    "choices": "a flat JSON array of strings (item_max chars each)",
}

FLAT_RULE = (
    'Ranges and lists are flat JSON arrays ([8, 16], ["A", "B", "C"]). A nested '
    "or keyed value is refused by wwApi, not flattened."
)

# A spec-driven preview can hold wwApi's one preview slot for up to 20 s, so
# the resends span about that long.
PREVIEW_BUSY_RETRIES = 4  # resends after the first 429
PREVIEW_BUSY_WAIT = 2.0  # seconds before each

_DRAWN_STR_MAX = 80


_KIND_LINE_MAX = 400  # characters; a guidance line, not a document


def _good_kind_line(k: Any, v: Any) -> bool:
    return (
        isinstance(k, str) and isinstance(v, str)
        and bool(v.strip()) and len(v) <= _KIND_LINE_MAX
        and "\n" not in v and "\r" not in v
    )


def kind_lines(spec: dict[str, Any]) -> dict[str, str]:
    """Guidance line per field kind: the server's `kind_shapes` over KIND_HELP.
    The whole `kind_shapes` is ignored unless it is an object whose every
    value is one non-blank line of at most _KIND_LINE_MAX characters."""
    shapes = spec.get("kind_shapes")
    if isinstance(shapes, dict) and all(_good_kind_line(k, v) for k, v in shapes.items()):
        return {**KIND_HELP, **shapes}
    return dict(KIND_HELP)


def unknown_kinds(spec: dict[str, Any]) -> list[dict[str, str]]:
    """Fields whose kind has no guidance line (server or KIND_HELP), in spec order."""
    known = kind_lines(spec)
    return [
        {"id": f.get("id"), "kind": f.get("kind")}
        for f in spec.get("fields") or []
        if isinstance(f, dict) and f.get("kind") not in known
    ]


TEMPLATES, DEFINITION = "templates", "definition"


def builder_of(spec: dict[str, Any]) -> str:
    """What wwApi builds this method from: "templates" (authored as fields) or
    "definition" (one JSON document). A wwApi that predates the key has only
    field-built methods. Branch on this, never on the method's name."""
    return spec.get("builder") or TEMPLATES


def builder_refusal(spec: dict[str, Any], want: str) -> dict[str, Any] | None:
    """Refusal (keyword arguments for a failed reply) when a tool made for
    `want` methods is given another kind, or None when it fits."""
    have = builder_of(spec)
    if have == want:
        return None
    method = spec.get("sub_method")
    out: dict[str, Any] = {"builder": have}
    if have == DEFINITION:
        out["message"] = (
            f"{method} is written as one definition document, not as fields; use "
            "preview_computed, save_computed_draft and update_computed_draft"
        )
    elif have == TEMPLATES:
        out["message"] = (
            f"{method} is written as fields, not as a definition; use "
            "preview_scenario, save_scenario_draft and update_scenario_draft"
        )
    else:
        out["message"] = (
            f"wwApi builds {method} from a {have!r} document, and this wwMcp has "
            "no tools for that"
        )
        out["for_instructor"] = True
    return out


def preview_framing(spec: dict[str, Any]) -> str:
    """The method's preview framing, "focus" or "single". A wwApi older than v0.5 sends no `framing` and has
    only focus methods. Anything else is a framing this code cannot render."""
    value = spec.get("framing")
    if value is None:
        return "focus"
    if value in ("focus", "single"):
        return value
    raise ValueError(
        f"wwApi reports framing {value!r} for {spec.get('sub_method')}, which this "
        "wwMcp does not know; update wwMcp"
    )


def framing_note(framing: str, bodies: list[str] | None) -> str:
    names = f" ({', '.join(bodies)})" if bodies else ""
    if framing == "single":
        return (
            f"One body{names}: every student sees this one text; "
            "there are no framings or variants."
        )
    return (
        f"Two bodies{names}: a student sees ONE of six framings "
        "(null/alternative focus x three directions); each must read correctly alone."
    )


def _drawn_value(v: Any) -> bool:
    if isinstance(v, (bool, int, float)):
        return True
    return isinstance(v, str) and len(v) <= _DRAWN_STR_MAX


def _part(p: dict[str, Any]) -> dict[str, Any]:
    """A part's id and prompt, plus its answer choices when it has them
    (wwUtils puts rendered choices at `answer.choices`, each {text, correct}
    or, for a keyed part, {text, value} with `answer.choice_key`)."""
    out = {"id": p.get("id"), "text": p.get("text")}
    answer = p.get("answer")
    if isinstance(answer, dict) and isinstance(answer.get("choices"), list):
        out["choices"] = answer["choices"]
        if answer.get("choice_key") is not None:
            out["choice_key"] = answer["choice_key"]
    return out


def trim_preview(resp: dict[str, Any], framing: str) -> dict[str, Any]:
    """Keep what a reviewer reads: the rendered text, the part prompts and
    their answer choices, the framings (focus methods only) and every scalar
    drawn value. Drops data and solution. No list of value names: whatever
    wwApi substitutes is shown."""
    payload = resp.get("payload") or {}
    subs = payload.get("substitutions") or {}
    out: dict[str, Any] = {
        "ok": True,
        "preview_seed": resp.get("preview_seed"),
        "framing": framing,
        "title": (payload.get("template") or {}).get("title"),
        "question_text": payload.get("question_text"),
        "parts": [_part(p) for p in payload.get("questions") or [] if isinstance(p, dict)],
        "drawn": {k: v for k, v in subs.items() if _drawn_value(v)},
    }
    if framing == "focus" and resp.get("variants") is not None:
        out["variants"] = [
            {
                "focus": v.get("focus"),
                "direction": v.get("direction"),
                "question_text": v.get("question_text"),
            }
            for v in resp["variants"]
        ]
    return out


_PREVIEW_ADVICE = {
    "preview_hard_to_satisfy": (True, (
        "No random draw met these ranges within wwApi's retry budget. Show the "
        "instructor wwApi's message and change a range as it suggests, then "
        "preview again. Do not resend the same fields."
    )),
    "preview_timeout": (True, (
        "The preview took too long and was stopped. Show the instructor; narrow "
        "the ranges, then preview again. Do not resend the same fields."
    )),
    "preview_busy": (False, (
        "Another preview is running on wwApi (one at a time, server-wide). wwMcp "
        f"waited and resent {PREVIEW_BUSY_RETRIES} times; try again in a little while."
    )),
}


def preview_failure(resp: dict[str, Any]) -> dict[str, Any]:
    """A failed preview, with advice for the codes that need more than
    "fix the issues". for_instructor=true: show it, do not just retry."""
    hit = _PREVIEW_ADVICE.get(resp.get("code"))
    if hit is None:
        return resp
    for_instructor, advice = hit
    return {**resp, "for_instructor": for_instructor, "advice": advice}


# --------------------------------------------------------------------------
# Computed problems: a method whose builder is "definition"

DEFINITION_MAX_BYTES = 65_536  # wwApi returns 413 above this


def read_definition(path: str, required: list[str]) -> tuple[str | None, str | None]:
    """Read a definition file -> (text, error). The text is returned exactly
    as it is in the file (no newline translation): wwApi stores it byte for
    byte. Only a JSON object with every `required` key (from wwApi's schema)
    is let through, so a wrong path cannot send some other file, such as a
    config that holds keys. Whether the definition is good is wwApi's job."""
    p = Path(path).expanduser()
    if not p.is_absolute():
        return None, f"definition_path must be absolute: {path}"
    if not p.is_file():
        return None, f"not a file: {p}"
    try:
        if (size := p.stat().st_size) > DEFINITION_MAX_BYTES:
            return None, f"{p} is {size} bytes; the limit is {DEFINITION_MAX_BYTES}"
        text = p.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return None, f"{p} is not UTF-8 text"
    except OSError as e:
        return None, f"could not read {p}: {e}"
    try:
        doc = json.loads(text)
    except (ValueError, RecursionError) as e:
        return None, f"{p} is not valid JSON: {e}"
    if not isinstance(doc, dict):
        return None, f"{p} must hold one JSON object"
    if (missing := [k for k in required if k not in doc]):
        return None, (
            f"{p} does not look like a definition (no {', '.join(missing)}); "
            "nothing was sent"
        )
    return text, None


def _computed_part(p: dict[str, Any]) -> dict[str, Any]:
    out = {"id": p.get("id"), "text": p.get("text")}
    answer = p.get("answer")
    if isinstance(answer, dict):
        # test_points are grading internals: many numbers, nothing to review.
        out["answer"] = {k: v for k, v in answer.items() if k != "test_points"}
    if p.get("explanation"):
        out["explanation"] = p["explanation"]
    return out


def _not_true(rows: Any) -> list[Any]:
    return [r for r in rows or [] if not (isinstance(r, dict) and r.get("result") is True)]


def trim_computed_preview(resp: dict[str, Any]) -> dict[str, Any]:
    """What a reviewer reads of a definition preview: the rendered text, every
    part with its answer and explanation, and the values of this version.

    wwApi answers 200 for a definition that builds but may not be served (a
    failed check, or a row it would refuse) and then sends no `payload`; that
    is ok=false here. The body's own `ok` is not used: the client overwrites
    it with the HTTP outcome."""
    payload = resp.get("payload")
    out: dict[str, Any] = {"ok": isinstance(payload, dict), "preview_seed": resp.get("preview_seed")}
    if not out["ok"]:
        wire = resp.get("wire_issues") or []
        failed = resp.get("failed_check")
        if failed:
            out["error"] = f"a check in the definition is false for this version: {failed}"
        elif wire:
            out["error"] = "wwApi would refuse to serve this version"
        else:
            out["error"] = "wwApi sent no rendered problem and gave no reason"
        out["failed_checks"] = _not_true(resp.get("checks"))
        out["wire_issues"] = wire
        out["values"] = resp.get("values")
        return out
    out["title"] = (payload.get("template") or {}).get("title")
    out["question_text"] = payload.get("question_text")
    out["parts"] = [_computed_part(p) for p in payload.get("questions") or [] if isinstance(p, dict)]
    out["values"] = resp.get("values")
    out["checks_passed"] = len(resp.get("checks") or [])
    return out


_COMPUTED_ADVICE = {
    "preview_busy": (False, _PREVIEW_ADVICE["preview_busy"][1]),
    "preview_timeout": (True, (
        "Building one version took too long and was stopped. Show the instructor; "
        "the definition needs less work per version (smaller simulations). Do not "
        "resend the same definition."
    )),
    "few_variants": (True, (
        "This definition can make only a few different versions (grid_size), so "
        "students would see repeats. Show the instructor. Either widen the "
        "parameters, or, only if they accept it, call approve_scenario again with "
        "confirm_few_variants=true."
    )),
}

KEY_ADVICE = (
    "This wwMcp profile's key may not do this. Computed problems need a key that "
    "is set up for them on wwApi. Tell the instructor; do not retry."
)


def computed_failure(resp: dict[str, Any]) -> dict[str, Any]:
    """A failed call about a computed problem, with advice where wwApi's
    message is not enough. Anything else is returned as it came."""
    if resp.get("ok"):
        return resp
    if resp.get("http_status") == 403:
        return {**resp, "for_instructor": True, "advice": KEY_ADVICE}
    hit = _COMPUTED_ADVICE.get(resp.get("code"))
    if hit is None:
        return resp
    return {**resp, "for_instructor": hit[0], "advice": hit[1]}


def schema_path(spec: dict[str, Any]) -> str | None:
    """The spec's `schema_url` when it is a path on this same wwApi. Anything
    else is None: requests carry the key, so they never follow a URL to
    another host."""
    url = spec.get("schema_url")
    return url if isinstance(url, str) and url.startswith("/v1/") else None


# --------------------------------------------------------------------------
# Scenario lifecycle gates (wwApi re-checks each one inside the write)


def scenario_delete_refusal(row: dict[str, Any] | None, scenario_id: str) -> str | None:
    """Refusal message for delete_scenario_draft, or None to let wwApi decide."""
    sid = scenario_id
    if row is None:
        return f"no such scenario of yours: {sid}"
    status = row.get("status")
    if status == "retired":
        return f"{sid} is archived; an archived scenario cannot be deleted."
    if status != "draft":
        return (
            f"{sid} is {status}; only a draft that was never approved can be "
            "deleted. Use archive_scenario to take it out of service."
        )
    if row.get("ever_approved") is True:
        return (
            f"{sid} was approved before, so students may have been served it "
            "and it cannot be deleted. Use archive_scenario instead."
        )
    return None


def scenario_tag_refusal(row: dict[str, Any] | None, scenario_id: str) -> str | None:
    """Refusal for tagging one of your own scenarios. None for a row that is
    not yours (a bank scenario) or an approved one."""
    sid = scenario_id
    if row is None:
        return None
    status = row.get("status")
    if status == "approved":
        return None
    if status == "retired":
        return (
            f"{sid} is archived; restore_scenario brings it back as a draft, and "
            "it can be tagged once it is approved again."
        )
    return (
        f"{sid} is {status}; a scenario is in pools only while approved. "
        "Approve it first (approve_scenario), then tag it."
    )


# --------------------------------------------------------------------------
# Saved-problem impact (POST /v1/problems/impact)

# wwApi always sends these three as JSON arrays ([] when empty); anything else
# means the check cannot be read, which counts as a failed check.
IMPACT_LISTS = ("problems", "not_assessed", "other_instructors")


def impact_malformed(resp: dict[str, Any]) -> str | None:
    """Why an ok impact reply cannot be read, or None when it can."""
    bad = [k for k in IMPACT_LISTS if not isinstance(resp.get(k), list)]
    if bad:
        return f"wwApi's impact reply has no list for {', '.join(bad)}"
    return None


def impact_summary(resp: dict[str, Any]) -> dict[str, Any]:
    """Split wwApi's impact reply into what blocks a removal and what rides
    along. Blocking: an own problem left short, an own problem wwApi could not
    assess, or any other instructor's problem affected (wwApi gives only counts
    for those, so wwMcp cannot tell)."""
    short, affected = [], []
    for p in resp.get("problems") or []:
        if not isinstance(p, dict):
            continue
        item = {k: p.get(k) for k in ("problem_id", "name", "message")}
        (short if p.get("short") else affected).append(item)
    not_assessed = [
        {"problem_id": p.get("problem_id"), "name": p.get("name")}
        for p in resp.get("not_assessed") or [] if isinstance(p, dict)
    ]
    others = [
        {"owner": o.get("owner"), "count": o.get("count")}
        for o in resp.get("other_instructors") or [] if isinstance(o, dict)
    ]
    return {
        "blocking": bool(short) or bool(not_assessed) or bool(others),
        "short": short,
        "affected": affected,
        "not_assessed": not_assessed,
        "other_instructors": others,
    }


_TOKEN_KEYS = ("short", "not_assessed", "other_instructors")


def impact_token(tool: str, ids: list[str], summary: dict[str, Any] | None) -> str:
    """A short digest of what a refusal showed: the tool, its target id(s), and
    the blocking findings (or "unknown" when the check failed). Stateless: the
    same findings give the same token, changed findings a different one."""
    if summary is None:
        findings: Any = "unknown"
    else:
        findings = {
            k: sorted((summary.get(k) or []), key=lambda x: json.dumps(x, sort_keys=True))
            for k in _TOKEN_KEYS
        }
    blob = json.dumps(
        {"tool": tool, "ids": list(ids), "findings": findings},
        sort_keys=True, separators=(",", ":"), ensure_ascii=False,
    )
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:10]


TOKEN_MISMATCH = (
    "The confirm_short value given does not match this check: the findings "
    "changed since the refusal it came from, or it was not a token a refusal "
    "returned."
)


def _ending(tool: str, token: str, note: str) -> str:
    return (
        (f"{note} " if note else "")
        + f"Show this to the instructor; if they still want it, call {tool} "
        f'again with confirm_short="{token}".'
    )


def impact_refusal(
    summary: dict[str, Any], tool: str, token: str, note: str = "",
) -> str:
    """The refusal a blocking impact gives, naming every finding. `note` is an
    extra sentence (a confirm_short that did not match)."""
    short = summary.get("short") or []
    not_assessed = summary.get("not_assessed") or []
    others = summary.get("other_instructors") or []
    if short:
        lead = f"{tool} was not run: it would leave saved problems short. "
    elif others:
        lead = (
            f"{tool} was not run: it takes content out of pools that other "
            "instructors' saved problems use (wwApi reports counts only, so they "
            "may be left short). "
        )
    else:
        lead = (
            f"{tool} was not run: it takes content out of pools that saved "
            "problems use, and wwApi could not assess whether they would be left "
            "short. "
        )
    clauses = [f"{p.get('name')} ({p.get('problem_id')}): {p.get('message')}" for p in short]
    clauses += [
        f"{p.get('name')} ({p.get('problem_id')}): wwApi could not assess it"
        for p in not_assessed
    ]
    clauses += [f"{o.get('count')} saved problem(s) of {o.get('owner')}" for o in others]
    body = "; ".join(clauses)
    return lead + (f"{body}. " if body else "") + _ending(tool, token, note)


def impact_unknown_refusal(tool: str, error: Any, token: str, note: str = "") -> str:
    """The refusal when the impact check failed or could not be read."""
    return (
        f"{tool} was not run: wwMcp could not check which saved problems this "
        f"affects ({error}), so the impact is unknown. " + _ending(tool, token, note)
    )
