"""Smoke test: call every wwMcp tool over real stdio against a live wwApi.

This is the drift catcher: when a wwApi endpoint changes shape, this fails.
It WRITES: each run leaves 1 archived question and 1 archived scenario (both
were approved, so neither can be deleted) under the smoke owner, tagged
`test`; nothing is left in draft (the one-way ANOVA draft, never approved, is
deleted). It therefore refuses to run unless the bound key's label is the
smoke owner (default `mcptest`).

    uv run python scripts/smoke.py            # skips the LLM-backed tools
    uv run python scripts/smoke.py --llm      # also calls server_draft_* (costs tokens)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path

from mcp import Client
from mcp.client.stdio import StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent
TAG = "test"
EXPECTED_TOOLS = {
    "whoami", "authoring_guide", "list_pools", "list_questions", "list_scenarios",
    "scenario_status", "preview_scenario", "save_question_drafts",
    "save_scenario_draft", "update_question_draft", "update_scenario_draft", "restore_question",
    "server_draft_questions", "server_draft_scenario",
    "approve_question", "unapprove_question", "approve_scenario",
    "unapprove_scenario", "edit_live_question", "tag_live", "untag_live",
    "archive_question", "delete_question_draft",
    "archive_scenario", "restore_scenario", "delete_scenario_draft", "grow_scenario",
    "preview_computed", "save_computed_draft", "update_computed_draft",
}
GROW_CAP = 50  # wwApi's default WWAPI_USER_SEEDS_MAX

SM_FIELDS = {
    "title": "Smoke Test Profiles", "units": "loci", "tags": ["test"],
    "context": "academic", "design": "experiment",
    "body_null": (
        "A forensic scientist claims that the average number of matches in a "
        "DNA profile is {{{comparison_phrase}}} {{{null_value}}} loci. You "
        "decide to check her claim."
    ),
    "body_alt": (
        "A forensic scientist claims that the average number of matches in a "
        "DNA profile is {{{null_value}}} loci. You suspect the true average "
        "is actually {{{comparison_phrase}}} {{{null_value}}} loci."
    ),
    "flavor_null": "", "flavor_alt": "",
    "null_range": [13, 20], "n_range": [20, 60], "sd_range": [1, 3],
    "null_dp": 0, "obs_dp": 0,
}

# A computed problem with 81 versions, no simulation: builds in seconds.
DEFINITION = {
    "version": 1, "title": "Smoke test sum",
    "params": {"a": {"int": {"min": 2, "max": 10}}, "b": {"int": {"min": 2, "max": 10}}},
    "derived": {"s": "a + b"},
    "checks": ["near(s - b, a)"],
    "text": "Let \\(a = [[a]]\\) and \\(b = [[b]]\\).",
    "parts": [{"id": "s", "text": "Find \\(a + b\\).",
               "answer": {"format": "numeric", "key": "s", "exact": True},
               "explanation": "\\([[a]] + [[b]] = [[s]]\\)."}],
}

# One-way ANOVA (single framing, spec-driven), from wwApi R/scaffold_llm.R.
OWA_FIELDS = {
    "title": "Paddle Showdown", "tags": ["test"], "context": "sports", "design": "experiment",
    "body": (
        "An outfitter at a canoe club wonders whether the blade shape of a paddle changes "
        "how quickly a canoeist can cross the lake. She randomly assigns an equal number of "
        "club members to each of four paddle types: Straight, Bent-shaft, Wide-blade and "
        "Racing. Every member paddles the same course on the same calm morning, and the "
        "crossing time is recorded in seconds."
    ),
    "h0": "The population mean crossing time is the same for all paddle types.",
    "ha": "At least one population mean crossing time differs.",
    "group_labels": ["Straight", "Bent-shaft", "Wide-blade", "Racing"],
    "response_label": "Crossing time", "units": "seconds",
    "n_range": [8, 16], "grand_mean_range": [300, 360],
    "sigma_range": [20, 35], "effect_range": [0.2, 0.5],
    "response_range": [120, 900], "obs_dp": 0,
    "conclusion_reject": (
        "There is sufficient evidence that the population mean crossing time is not the "
        "same for all four paddle types."
    ),
    "conclusion_fail_to_reject": (
        "There is insufficient evidence that the population mean crossing time differs "
        "among the four paddle types."
    ),
}

results: list[tuple[bool, str, str]] = []
incomplete: list[str] = []  # coverage that was skipped, named in the final line


def spec_placeholders(guide: dict) -> list[str]:
    """Every placeholder name any spec field lists under `placeholders`."""
    names: list[str] = []
    for f in (guide.get("spec") or {}).get("fields") or []:
        for ph in f.get("placeholders") or []:
            if ph not in names:
                names.append(ph)
    return names


def busy(r: dict) -> bool:
    """A preview still refused as busy after wwMcp's resends (one preview at a
    time, server-wide): not a wwMcp failure."""
    return r.get("http_status") == 429 and r.get("code") == "preview_busy"


def check(ok: bool, name: str, detail: str = "") -> bool:
    results.append((bool(ok), name, detail))
    print(("PASS " if ok else "FAIL ") + name + (f"  -- {detail}" if detail and not ok else ""))
    return bool(ok)


async def run(llm: bool, owner: str) -> int:
    params = StdioServerParameters(
        command="uv", args=["run", "--project", str(ROOT), "wwmcp"], env=dict(os.environ)
    )
    async with Client(params) as c:

        async def call(tool: str, **args):
            r = await c.call_tool(tool, args)
            sc = getattr(r, "structured_content", None)
            if sc is None:
                raise RuntimeError(f"{tool}: no structured content: {r}")
            return sc.get("result", sc) if set(sc) == {"result"} else sc

        tools = {t.name for t in (await c.list_tools()).tools}
        check(tools == EXPECTED_TOOLS, "tool list",
              f"missing {EXPECTED_TOOLS - tools}, extra {tools - EXPECTED_TOOLS}")

        who = await call("whoami")
        print(f"     bound to {who.get('base_url')} as {who.get('user')} (profile {who.get('profile')})")
        if not check(who.get("ok") and who.get("user") == owner, "whoami is the smoke owner",
                     f"got {who.get('user')!r}, want {owner!r}; refusing to write"):
            return 1

        # --- guidance
        for fmt in ("tf", "mc"):
            g = await call("authoring_guide", kind="question", format=fmt)
            check(g.get("ok") and g.get("house_rules") and g.get("shape"), f"authoring_guide question {fmt}", str(g)[:200])
            check("single_mean" in (g.get("methods") or []), f"authoring_guide question {fmt} lists the methods",
                  str(g.get("methods_unavailable") or g.get("methods")))
        g = await call("authoring_guide", kind="scenario")
        methods = [m["sub_method"] for m in g.get("sub_methods", [])]
        check("single_mean" in methods, "authoring_guide scenario method list", str(g)[:200])
        g = await call("authoring_guide", kind="scenario", sub_method="single_mean")
        check(g.get("ok") and g.get("spec", {}).get("fields"), "authoring_guide scenario spec", str(g)[:200])
        check(g.get("framing") == "focus" and g.get("bodies"), "authoring_guide scenario framing and bodies",
              f"framing {g.get('framing')!r}, bodies {g.get('bodies')!r}")
        ph = spec_placeholders(g)
        check(ph, "single_mean spec fields name their placeholders", str(g.get("spec"))[:200])
        if not g.get("house_rules"):
            print("     NOTE scenario house rules not served by this wwApi yet (GET /v1/draft/chat/prompt)")
        else:
            missing = [x for x in ph if x not in g["house_rules"]]
            check(not missing, "authoring_guide scenario house rules name every placeholder", f"missing {missing}")

        p = await call("list_pools")
        check(p.get("ok") and "question_pools" in p and "scenario_pools" in p, "list_pools", str(p)[:200])

        # --- concept questions
        before = (await call("list_questions"))["n"]
        bad = await call("save_question_drafts", questions=[
            {"format": "tf", "text": "The sample mean is a statistic.", "is_true": True, "tags": [TAG]},
            {"format": "mc", "text": "Too few choices?", "tags": [TAG],
             "choices": [{"text": "only one", "correct": True}]},
        ])
        issues = bad.get("issues") or []
        check(not bad.get("ok") and bad.get("http_status") == 422 and issues and issues[0].get("index") == 1,
              "save_question_drafts rejects a bad batch with per-index issues", str(bad)[:300])
        check((await call("list_questions"))["n"] == before, "a rejected batch saves nothing")

        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        saved = await call("save_question_drafts", questions=[
            {"format": "tf", "text": f"[smoke {stamp}] The sample mean is a statistic.",
             "is_true": True, "tags": [TAG]},
            {"format": "mc", "text": f"[smoke {stamp}] Which of these is a parameter?", "tags": [TAG],
             "sub_method": "paired_mean",
             "choices": [{"text": "The population mean", "correct": True},
                         {"text": "The sample mean", "correct": False},
                         {"text": "The sample size", "correct": False}]},
        ])
        qs = saved.get("questions") or []
        if not check(saved.get("ok") and len(qs) == 2 and all(q["status"] == "draft" for q in qs),
                     "save_question_drafts", str(saved)[:300]):
            return 1
        tf_id, mc_id = qs[0]["question_id"], qs[1]["question_id"]

        lst = await call("list_questions", tag=TAG, status="draft")
        ids = {q["question_id"] for q in lst["questions"]}
        row = next((q for q in lst["questions"] if q["question_id"] == tf_id), {})
        check({tf_id, mc_id} <= ids and row.get("correct") == "True", "list_questions (tag, status, compact)", str(row))
        one = await call("list_questions", question_id=mc_id, compact=False)
        check(one["n"] == 1 and len(one["questions"][0]["answer"]["choices"]) == 3, "list_questions full by id")

        u = await call("update_question_draft", question_id=tf_id,
                       changes={"text": f"[smoke {stamp}] The sample mean is a parameter.", "is_true": False})
        check(u.get("ok") and u.get("text", "").endswith("parameter."), "update_question_draft", str(u)[:300])
        row = (await call("list_questions", question_id=tf_id))["questions"][0]
        check(row["correct"] == "False", "update_question_draft changed the answer", str(row))

        # --- the method field (wwApi schema v6): set, filter, keep, clear
        check(row.get("sub_method", "missing") is None and qs[1].get("sub_method") == "paired_mean",
              "a new question is general unless saved with a method", f"{row} / {str(qs[1])[:200]}")
        u = await call("update_question_draft", question_id=tf_id, changes={"sub_method": "single_mean"})
        check(u.get("ok") and u.get("sub_method") == "single_mean", "update_question_draft sets a method", str(u)[:300])
        by_m = await call("list_questions", tag=TAG, sub_method="single_mean")
        gen = await call("list_questions", tag=TAG, sub_method="general")
        check(tf_id in {q["question_id"] for q in by_m["questions"]}
              and mc_id not in {q["question_id"] for q in by_m["questions"]}
              and not {tf_id, mc_id} & {q["question_id"] for q in gen["questions"]},
              "list_questions filters by method")
        u = await call("update_question_draft", question_id=tf_id, changes={"webwork": True})
        check(u.get("ok") and u.get("sub_method") == "single_mean", "an edit without sub_method keeps the method", str(u)[:300])
        r = await call("update_question_draft", question_id=tf_id, changes={"sub_method": "linear_regression_nope"})
        check(not r.get("ok") and r.get("http_status") == 422, "an unknown method is refused by wwApi", str(r)[:300])
        u = await call("update_question_draft", question_id=tf_id, changes={"sub_method": None})
        check(u.get("ok") and u.get("sub_method", "missing") is None, "sub_method null clears to general", str(u)[:300])
        gen = await call("list_questions", tag=TAG, sub_method="general")
        check(tf_id in {q["question_id"] for q in gen["questions"]}, "list_questions filters by general")

        r = await call("edit_live_question", question_id=tf_id, changes={"text": "x"})
        check(not r.get("ok") and "draft" in r.get("error", ""), "edit_live_question refuses a draft", str(r))
        r = await call("tag_live", tag="test2", question_id=tf_id)
        check(not r.get("ok"), "tag_live refuses a draft question", str(r))

        a = await call("approve_question", question_id=tf_id)
        check(a.get("ok") and a.get("status") == "approved" and TAG in (a.get("tags") or []), "approve_question", str(a)[:300])
        pools = await call("list_pools", kind="questions", user=owner)
        check(any(x["tag"] == TAG for x in pools.get("question_pools", [])), "approved question is in its pool", str(pools))

        r = await call("update_question_draft", question_id=tf_id, changes={"text": "x"})
        check(not r.get("ok") and "edit_live_question" in r.get("error", ""), "update_question_draft refuses an approved row", str(r))
        r = await call("update_question_draft", question_id=mc_id, changes={"is_true": True})
        check(not r.get("ok") and "choices" in r.get("error", ""), "update_question_draft rejects a mismatched short-form answer", str(r))
        r = await call("approve_question", question_id="q_x/../../scenarios")
        check(not r.get("ok") and "valid id" in r.get("error", ""), "ids are checked before they reach a URL", str(r))
        r = await call("list_questions", format="essay")
        check(not r.get("ok"), "list_questions rejects an unknown format")
        r = await call("list_questions", sub_method="pairedMeans")
        check(not r.get("ok") and "paired_mean" in r.get("error", ""), "list_questions rejects an unknown method", str(r))
        r = await call("edit_live_question", question_id=tf_id, changes={"tags": ["nope"]})
        check(not r.get("ok"), "edit_live_question refuses tags")
        e = await call("edit_live_question", question_id=tf_id,
                       changes={"text": f"[smoke {stamp}] The sample mean is a parameter (edited live)."})
        check(e.get("ok") and "edited live" in e.get("text", ""), "edit_live_question", str(e)[:300])

        e = await call("edit_live_question", question_id=tf_id, changes={"sub_method": "two_prop"})
        check(e.get("ok") and e.get("sub_method") == "two_prop", "edit_live_question sets a method", str(e)[:300])
        e = await call("edit_live_question", question_id=tf_id, changes={"sub_method": "general"})
        check(e.get("ok") and e.get("sub_method", "missing") is None, "edit_live_question clears it", str(e)[:300])

        t = await call("tag_live", tag="test2", question_id=tf_id)
        check(t.get("ok"), "tag_live question", str(t))
        row = (await call("list_questions", question_id=tf_id))["questions"][0]
        check("test2" in row["tags"], "tag_live shows in live tags", str(row))
        t = await call("untag_live", tag="test2", question_id=tf_id)
        check(t.get("ok"), "untag_live question", str(t))

        un = await call("unapprove_question", question_id=tf_id)
        check(un.get("ok") and un.get("status") == "draft" and TAG in (un.get("tags") or []), "unapprove_question", str(un)[:300])

        # --- archive, restore, delete (wwApi schema v7)
        rows = {q["question_id"]: q for q in (await call("list_questions", tag=TAG, status="draft"))["questions"]}
        check(rows.get(mc_id, {}).get("deletable") is True and rows.get(tf_id, {}).get("deletable") is False,
              "list_questions marks only the never-approved draft deletable", f"{rows.get(mc_id)} / {rows.get(tf_id)}")
        r = await call("delete_question_draft", question_id=tf_id)
        check(not r.get("ok") and "archive_question" in r.get("error", ""),
              "delete_question_draft refuses a draft that was approved before", str(r))
        r = await call("delete_question_draft", question_id=mc_id)
        check(r.get("ok") and r.get("deleted") is True, "delete_question_draft", str(r))
        check((await call("list_questions", question_id=mc_id))["n"] == 0, "a deleted draft is gone")
        r = await call("restore_question", question_id=tf_id)
        check(not r.get("ok") and r.get("http_status") == 409, "restore_question refuses a question that is not archived", str(r))

        a = await call("approve_question", question_id=tf_id)
        ar = await call("archive_question", question_id=tf_id)
        check(a.get("ok") and ar.get("ok") and ar.get("status") == "retired" and TAG in (ar.get("tags") or []),
              "archive_question (approved; keeps its tags on the row)", str(ar)[:300])
        check(not (ar.get("impact") or {}).get("blocking") and not ar.get("impact_unknown"),
              "archive_question impact check ran and found nothing blocking", str(ar.get("impact"))[:300])
        arch = await call("list_questions", status="archived")
        check(tf_id in {q["question_id"] for q in arch["questions"]}, 'list_questions status="archived"')
        pools = await call("list_pools", kind="questions", user=owner, tag=TAG)
        live = {q["question_id"] for q in (await call("list_questions", tag=TAG, status="approved"))["questions"]}
        check(tf_id not in live and sum(x["n"] for x in pools.get("question_pools", [])) == len(live),
              "an archived question has left its pool", f"{pools} / {live}")
        r = await call("update_question_draft", question_id=tf_id, changes={"text": "x"})
        check(not r.get("ok") and "restore_question" in r.get("error", ""), "update_question_draft refuses an archived row", str(r))
        r = await call("tag_live", tag="test2", question_id=tf_id)
        check(not r.get("ok") and "restore_question" in r.get("error", ""), "tag_live refuses an archived row", str(r))
        r = await call("delete_question_draft", question_id=tf_id)
        check(not r.get("ok"), "delete_question_draft refuses an archived row", str(r))
        rs = await call("restore_question", question_id=tf_id)
        check(rs.get("ok") and rs.get("status") == "draft" and TAG in (rs.get("tags") or []),
              "restore_question (back to draft, tags kept)", str(rs)[:300])
        ar = await call("archive_question", question_id=tf_id)
        check(ar.get("ok") and ar.get("status") == "retired" and not ar.get("impact_unknown"),
              "archive_question (draft)", str(ar)[:300])

        # --- scenarios
        pv = await call("preview_scenario", sub_method="single_mean", fields=SM_FIELDS)
        check(pv.get("ok") and pv.get("question_text") and len(pv.get("variants") or []) == 6,
              "preview_scenario (6 variants)", str(pv)[:300])
        check(pv.get("framing") == "focus", "preview_scenario single_mean framing is focus", str(pv.get("framing")))
        check("solution" not in pv and "data" not in pv, "preview_scenario is trimmed")
        badf = dict(SM_FIELDS, body_null="No placeholders here, and long enough to pass the length rule.")
        pv = await call("preview_scenario", sub_method="single_mean", fields=badf)
        check(not pv.get("ok") and pv.get("issues"), "preview_scenario reports issues", str(pv)[:300])

        fields = dict(SM_FIELDS, title=f"Smoke {stamp}")
        s = await call("save_scenario_draft", sub_method="single_mean", fields=fields)
        if not check(s.get("ok") and s.get("scenario_id"), "save_scenario_draft", str(s)[:300]):
            return 1
        sid = s["scenario_id"]
        ls = await call("list_scenarios", scenario_id=sid, include_fields=True)
        got = (ls.get("scenarios") or [{}])[0]
        check(ls["n"] == 1 and got.get("status") == "draft" and got.get("fields", {}).get("title") == fields["title"],
              "list_scenarios with fields", str(got)[:300])
        ls = await call("list_scenarios", scenario_id=sid)
        check(not {"fields", "fields_json"} & set(ls["scenarios"][0]), "list_scenarios omits fields by default")

        fields2 = dict(fields, flavor_null="Good luck.", flavor_alt="Good luck.")
        u = await call("update_scenario_draft", scenario_id=sid, fields=fields2)
        check(u.get("ok"), "update_scenario_draft", str(u)[:300])
        row = (await call("list_scenarios", scenario_id=sid))["scenarios"][0]
        check(row.get("deletable") is True, "list_scenarios marks a never-approved draft deletable", str(row)[:300])

        r = await call("tag_live", tag=TAG, scenario_id=sid)
        check(not r.get("ok") and "approve" in r.get("error", ""), "tag_live refuses a draft scenario", str(r))
        r = await call("grow_scenario", scenario_id=sid, total=10)
        check(not r.get("ok") and r.get("http_status") == 409, "grow_scenario refuses a draft (wwApi 409)", str(r))

        a = await call("approve_scenario", scenario_id=sid)
        check(a.get("ok") and a.get("status") == "generating", "approve_scenario starts generation", str(a)[:300])
        status, deadline = "generating", time.time() + 240
        while status == "generating" and time.time() < deadline:
            await asyncio.sleep(3)
            st = await call("scenario_status", scenario_id=sid)
            status = st.get("status")
        check(status == "approved", "scenario_status reaches approved", str(st))
        if status == "approved":
            r = await call("update_scenario_draft", scenario_id=sid, fields=fields2)
            check(not r.get("ok") and r.get("http_status") == 409, "update_scenario_draft refuses an approved scenario", str(r))
            t = await call("tag_live", tag=TAG, scenario_id=sid)
            check(t.get("ok"), "tag_live scenario (method resolved from the id)", str(t))
            pools = await call("list_pools", kind="scenarios", user=owner, tag=TAG)
            check(any(x["sub_method"] == "single_mean" for x in pools.get("scenario_pools", [])), "scenario is in its pool", str(pools))
            t = await call("untag_live", tag=TAG, scenario_id=sid)
            check(t.get("ok"), "untag_live scenario", str(t))

            # --- growth (bank_seeds = seeds attempted, not solutions)
            seeds = st.get("bank_seeds")
            if not check(isinstance(seeds, int) and not isinstance(seeds, bool),
                         "scenario_status reports bank_seeds for an approved scenario", str(st)[:300]):
                pass
            elif seeds >= GROW_CAP:
                print(f"     NOTE grow_scenario skipped: bank_seeds is {seeds} (cap {GROW_CAP})")
            else:
                total = min(seeds + 2, GROW_CAP)
                g = await call("grow_scenario", scenario_id=sid, total=total)
                if g.get("http_status") == 422 and "at most" in str(g.get("error")):
                    # this wwApi's WWAPI_USER_SEEDS_MAX is below the default cap
                    print(f"     NOTE grow_scenario skipped: wwApi's cap is lower ({g.get('error')})")
                elif check(g.get("ok") and g.get("growing_to") == total, "grow_scenario starts growth", str(g)[:300]):
                    gs, deadline = await call("scenario_status", scenario_id=sid), time.time() + 120
                    while gs.get("growing_to") is not None and time.time() < deadline:
                        await asyncio.sleep(3)
                        gs = await call("scenario_status", scenario_id=sid)
                    check(gs.get("growing_to") is None and gs.get("bank_seeds") == total
                          and gs.get("grow_error") is None and gs.get("status") == "approved",
                          f"scenario_status reports growth done ({seeds} -> {total} seeds)", str(gs)[:300])

            un = await call("unapprove_scenario", scenario_id=sid)
            check(un.get("ok") and un.get("status") == "draft" and not un.get("impact_unknown"),
                  "unapprove_scenario", str(un))
            r = await call("delete_scenario_draft", scenario_id=sid)
            check(not r.get("ok") and "archive_scenario" in r.get("error", ""),
                  "delete_scenario_draft refuses a draft that was approved before", str(r))

        # --- archive, restore (the scenario is left archived). wwApi refuses
        # to archive while generating, so a generation that outran the poll
        # gets one FAIL here instead of a cascade.
        sid_left = f"archived scenario {sid}"
        if status == "generating":
            check(False, "archive/restore scenario skipped: still generating after the poll",
                  f"{sid} is generating; archive it by hand once it settles")
            sid_left = f"scenario {sid} (still generating, not archived)"
        else:
            ar = await call("archive_scenario", scenario_id=sid)
            check(ar.get("ok") and ar.get("status") == "retired" and not ar.get("impact_unknown"),
                  "archive_scenario", str(ar)[:300])
            arch = await call("list_scenarios", status="archived")
            check(sid in {x["scenario_id"] for x in arch.get("scenarios") or []}, 'list_scenarios status="archived"', str(arch)[:300])
            r = await call("delete_scenario_draft", scenario_id=sid)
            check(not r.get("ok") and "archived" in r.get("error", ""), "delete_scenario_draft refuses an archived scenario", str(r))
            rs = await call("restore_scenario", scenario_id=sid)
            check(rs.get("ok") and rs.get("status") == "draft", "restore_scenario (back to draft)", str(rs)[:300])
            ar = await call("archive_scenario", scenario_id=sid)
            if not check(ar.get("ok") and ar.get("status") == "retired", "archive_scenario again (left archived)", str(ar)[:300]):
                sid_left = f"scenario {sid} (archive failed; check its status)"

        # --- one-way ANOVA: single framing, spec-driven preview, delete a draft
        owa_id, owa_deleted = None, False
        if "one_way_anova" not in methods:
            print("     NOTE one_way_anova not listed by this wwApi; OWA checks skipped")
            incomplete.append("one-way ANOVA block skipped")
        else:
            g = await call("authoring_guide", kind="scenario", sub_method="one_way_anova")
            check(g.get("ok") and g.get("framing") == "single" and g.get("bodies") == ["body"],
                  "authoring_guide one_way_anova framing single, bodies [body]",
                  f"framing {g.get('framing')!r}, bodies {g.get('bodies')!r}")
            check(g.get("house_rules"), "authoring_guide one_way_anova serves house rules",
                  str(g.get("house_rules_unavailable")))
            kinds = {f.get("kind") for f in (g.get("spec") or {}).get("fields") or []}
            check("labels" in kinds, "one_way_anova spec has a labels field", f"kinds {sorted(map(str, kinds))}")
            check("labels" in (g.get("value_shapes") or {}), "one_way_anova value_shapes covers labels",
                  str(g.get("value_shapes"))[:200])
            owa = dict(OWA_FIELDS, title=f"[smoke {stamp}] {OWA_FIELDS['title']}")
            n_busy = 0
            pv = await call("preview_scenario", sub_method="one_way_anova", fields=owa)
            if busy(pv):
                n_busy += 1
                print("     NOTE one_way_anova preview still busy after resends (429); preview checks skipped")
            else:
                drawn = pv.get("drawn") or {}
                check(pv.get("ok") and pv.get("question_text") and pv.get("framing") == "single"
                      and "variants" not in pv and "f_statistic" in drawn and "mean3" in drawn,
                      "preview_scenario one_way_anova (single, no variants, f_statistic and mean3 drawn)",
                      str(pv)[:300])
            pv = await call("preview_scenario", sub_method="one_way_anova", fields=dict(owa, response_range=None))
            if busy(pv):
                n_busy += 1
                print("     NOTE one_way_anova preview (no response_range) still busy after resends (429); skipped")
            else:
                check(pv.get("ok"), "preview_scenario one_way_anova with response_range null", str(pv)[:300])
            if n_busy == 2:
                incomplete.append("both one-way ANOVA previews stayed busy")
            s = await call("save_scenario_draft", sub_method="one_way_anova", fields=owa)
            owa_id = s.get("scenario_id") or ""
            if check(s.get("ok") and owa_id.startswith(f"owa_{owner}_"), "save_scenario_draft one_way_anova id",
                     str(s)[:300]):
                r = await call("delete_scenario_draft", scenario_id=owa_id)
                ok_del = check(r.get("ok") and r.get("deleted") is True, "delete_scenario_draft", str(r))
                gone = check((await call("list_scenarios", scenario_id=owa_id))["n"] == 0,
                             "a deleted scenario draft is gone")
                owa_deleted = ok_del and gone

        # --- computed problems: never approved, so the draft can be deleted
        g = await call("authoring_guide", kind="scenario", sub_method="computed")
        if g.get("http_status") in (400, 404):
            print("     NOTE this wwApi has no computed problems; those checks skipped")
            incomplete.append("computed problems skipped")
        else:
            check(g.get("ok") and "parts" in ((g.get("schema") or {}).get("properties") or {}),
                  "authoring_guide computed returns the definition schema", str(g)[:300])
            r = await call("preview_scenario", sub_method="computed", fields={})
            check(not r.get("ok") and "preview_computed" in r.get("error", ""),
                  "preview_scenario points at preview_computed", str(r))
            with tempfile.TemporaryDirectory() as d:
                f = Path(d) / "sum.json"
                f.write_text(json.dumps(DEFINITION, indent=2))
                pv = await call("preview_computed", definition_path=str(f), preview_seed=2)
                if pv.get("http_status") == 403:
                    check(pv.get("for_instructor") is True and pv.get("advice"),
                          "preview_computed: a key that may not is told so", str(pv))
                    incomplete.append("computed writes skipped (this key may not write them)")
                elif busy(pv):
                    incomplete.append("computed problems skipped (preview stayed busy)")
                else:
                    v = pv.get("values") or {}
                    part = (pv.get("parts") or [{}])[0]
                    check(pv.get("ok") and v.get("s") == v.get("a", 0) + v.get("b", 0)
                          and (part.get("answer") or {}).get("resolved") == {"answer": v.get("s")}
                          and part.get("explanation"),
                          "preview_computed shows text, answer, explanation, values", str(pv)[:400])
                    bad = Path(d) / "bad.json"
                    bad.write_text(json.dumps({**DEFINITION, "checks": ["s == 0"]}))
                    r = await call("preview_computed", definition_path=str(bad))
                    check(not r.get("ok") and r.get("failed_checks") and "s == 0" in r.get("error", ""),
                          "preview_computed: a false check is ok=false", str(r)[:300])
                    bad.write_text(json.dumps({**DEFINITION, "bogus": 1}))
                    r = await call("save_computed_draft", definition_path=str(bad))
                    check(not r.get("ok") and r.get("issues"), "save_computed_draft reports issues", str(r)[:300])
                    s = await call("save_computed_draft", definition_path=str(f))
                    cid = s.get("scenario_id") or ""
                    if check(s.get("ok") and cid, "save_computed_draft", str(s)[:300]):
                        f.write_text(json.dumps({**DEFINITION, "title": "Smoke test sum 2"}, indent=2))
                        u = await call("update_computed_draft", scenario_id=cid, definition_path=str(f))
                        ls = await call("list_scenarios", scenario_id=cid, include_fields=True)
                        got = ((ls.get("scenarios") or [{}])[0].get("fields") or {})
                        check(u.get("ok") and got.get("definition") == f.read_text(),
                              "update_computed_draft stores the file exactly", str(u)[:200] + str(got)[:200])
                        r = await call("delete_scenario_draft", scenario_id=cid)
                        check(r.get("ok"), "delete_scenario_draft removes the computed draft", str(r))

        # --- server-side drafting
        with tempfile.TemporaryDirectory() as d:
            big = Path(d) / "big.txt"
            big.write_text("x" * 40_001)
            r = await call("server_draft_questions", format="tf", source_path=str(big))
            check(not r.get("ok") and "40000" in r.get("error", ""), "server_draft_questions rejects an oversized file locally", str(r))
            r = await call("server_draft_questions", format="tf", source_path=str(Path(d) / "missing.txt"))
            check(not r.get("ok"), "server_draft_questions rejects a missing file")
            if llm:
                src = Path(d) / "src.txt"
                src.write_text(
                    "A parameter is a number that describes a population. A statistic is a "
                    "number computed from a sample. The sample mean is a statistic and is "
                    "used to estimate the population mean, which is a parameter. Statistics "
                    "vary from sample to sample; parameters are fixed but usually unknown."
                )
                r = await call("server_draft_questions", format="tf", source_path=str(src), n=2)
                check(r.get("ok") and r.get("candidates"), "server_draft_questions (LLM)", str(r)[:300])
                r = await call("server_draft_scenario", sub_method="single_mean",
                               message="A scenario about the sugar content of maple syrup.")
                check(r.get("ok") and r.get("fields", {}).get("body_null"), "server_draft_scenario (LLM)", str(r)[:300])
            else:
                print("SKIP server_draft_questions / server_draft_scenario LLM calls (pass --llm)")

        if owa_deleted:
            tail = f"; one_way_anova draft {owa_id} was deleted. Nothing is left in draft."
        elif owa_id:
            tail = f"; one_way_anova draft {owa_id} may still be in draft (its delete check failed)."
        else:
            tail = "."
        print(f"\nleft behind under '{owner}': archived question {tf_id}; {sid_left}{tail}")

    failed = [r for r in results if not r[0]]
    line = f"\n{len(results) - len(failed)} passed, {len(failed)} failed"
    if incomplete:
        line += f"; coverage incomplete ({'; '.join(incomplete)})"
    print(line)
    return 1 if failed else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--llm", action="store_true", help="also call the LLM-backed server_draft_* tools")
    ap.add_argument("--owner", default=os.environ.get("WWMCP_SMOKE_OWNER", "mcptest"))
    ns = ap.parse_args()
    sys.exit(asyncio.run(run(ns.llm, ns.owner)))
