import json

import pytest

from wwmcp import logic
from wwmcp.config import ConfigError, load_profile


def write_cfg(tmp_path, cfg):
    p = tmp_path / "config.json"
    p.write_text(json.dumps(cfg))
    return {"WWMCP_CONFIG": str(p)}


CFG = {
    "default_profile": "dev",
    "profiles": {
        "dev": {"base_url": "http://dev:8000/", "api_key": "k1"},
        "prod": {"base_url": "https://prod", "api_key": "k2"},
    },
}


def test_profile_default_and_env(tmp_path):
    env = write_cfg(tmp_path, CFG)
    assert load_profile(env).name == "dev"
    assert load_profile(env).base_url == "http://dev:8000"  # trailing slash dropped
    assert load_profile({**env, "WWMCP_PROFILE": "prod"}).api_key == "k2"


def test_profile_errors(tmp_path):
    env = write_cfg(tmp_path, CFG)
    with pytest.raises(ConfigError, match="not in"):
        load_profile({**env, "WWMCP_PROFILE": "nope"})
    with pytest.raises(ConfigError, match="no profile selected"):
        load_profile(write_cfg(tmp_path, {"profiles": CFG["profiles"]}))
    with pytest.raises(ConfigError, match="needs both"):
        load_profile(write_cfg(tmp_path, {"default_profile": "x", "profiles": {"x": {"base_url": "u"}}}))
    with pytest.raises(ConfigError, match="no config"):
        load_profile({"WWMCP_CONFIG": str(tmp_path / "absent.json")})


def test_wire_true_false():
    w = logic.to_wire_question({"format": "tf", "text": "s", "is_true": False, "tags": ["t"]})
    assert w["format"] == "true_false" and "is_true" not in w
    assert w["answer"]["choices"] == [
        {"text": "True", "correct": False},
        {"text": "False", "correct": True},
    ]
    assert w["answer"]["randomize_choices"] is False and w["tags"] == ["t"]


def test_wire_multiple_choice_and_passthrough():
    ch = [{"text": "a", "correct": True}, {"text": "b", "correct": False}]
    w = logic.to_wire_question({"format": "mc", "text": "s", "choices": ch})
    assert w["answer"] == {"format": "multiple_choice", "randomize_choices": True, "choices": ch}
    assert "choices" not in w
    full = {"format": "multiple_choice", "text": "s", "answer": {"format": "multiple_choice", "choices": ch}}
    assert logic.to_wire_question(full) == full


def test_wire_rejects_unconvertible_answers():
    for bad in (
        {"format": "tf", "text": "s", "is_true": "false"},
        {"format": "tf", "text": "s", "choices": []},
        {"format": "mc", "text": "s", "is_true": True},
        {"format": "mc", "text": "s", "choices": "a,b"},
        {"format": "essay", "text": "s", "is_true": True},
        {"format": "tf", "text": "s", "is_true": True, "answer": {}},
    ):
        with pytest.raises(ValueError):
            logic.to_wire_question(bad)


def test_wire_allowlist():
    w = logic.to_wire_question({
        "format": "tf", "text": "s", "is_true": True, "webwork": False,
        "status": "approved", "owner": "x", "expect_status": "approved", "question_id": "q",
    })
    assert set(w) == {"format", "text", "answer", "webwork"}


def test_wire_sub_method():
    base = {"format": "tf", "text": "s", "is_true": True}
    assert "sub_method" not in logic.to_wire_question(base)  # absent = keep
    assert logic.to_wire_question({**base, "sub_method": " single_mean "})["sub_method"] == "single_mean"
    # every spelling of "general" is sent as an explicit null (clears on PATCH)
    for general in (None, "", "  ", "general", "General"):
        w = logic.to_wire_question({"sub_method": general}, fmt="true_false")
        assert "sub_method" in w and w["sub_method"] is None
    # a method-only edit carries nothing else but the pinned format
    assert logic.to_wire_question({"sub_method": "two_prop"}, fmt="true_false") == {
        "format": "true_false", "sub_method": "two_prop"}
    for bad in (3, True, ["single_mean"]):
        with pytest.raises(ValueError):
            logic.to_wire_question({**base, "sub_method": bad})


def test_filter_questions_by_method():
    rows = [
        {"question_id": "a", "sub_method": None},
        {"question_id": "b", "sub_method": "single_mean"},
        {"question_id": "c", "sub_method": "two_prop"},
        {"question_id": "d"},  # an older wwApi: no key at all
    ]
    ids = lambda **kw: [r["question_id"] for r in logic.filter_questions(rows, **kw)]
    assert ids() == ["a", "b", "c", "d"]
    assert ids(sub_method="single_mean") == ["b"]
    assert ids(sub_method="general") == ["a", "d"]
    assert ids(sub_method=" General ") == ["a", "d"]  # same spellings as the wire form
    assert ids(sub_method=" single_mean ") == ["b"]
    assert ids(sub_method="paired_mean") == []


def test_concept_methods():
    tf = {"kind": "tf", "role": "concept", "applies_to": ["single_mean", "two_prop"]}
    other = {"kind": "identify_population", "applies_to": ["single_mean"]}
    assert logic.concept_methods({"kind_registry": [other, tf]}) == ["single_mean", "two_prop"]
    assert logic.concept_methods({"kind_registry": {"x": other, "tf": tf}}) == ["single_mean", "two_prop"]
    assert logic.concept_methods({"kind_registry": [{"kind": "tf", "applies_to": "single_mean"}]}) == ["single_mean"]
    # older server, or an unknown shape: "cannot say", never a guess
    assert logic.concept_methods({}) is None
    assert logic.concept_methods({"kind_registry": [other]}) is None
    assert logic.concept_methods({"kind_registry": "nope"}) is None
    for bad in ([], None, ["single_mean", 3], ""):
        assert logic.concept_methods({"kind_registry": [{"kind": "tf", "applies_to": bad}]}) is None


def test_wire_pinned_format_wins():
    # an edit cannot switch format: the stored row's format is pinned
    w = logic.to_wire_question({"format": "mc", "is_true": True}, fmt="true_false")
    assert w["format"] == "true_false" and w["answer"]["format"] == "true_false"


def test_valid_id():
    for good in ("q_dave_0001", "sm_dave_01", "sm_01", "tim_a-b_12"):
        assert logic.valid_id(good)
    for bad in ("", "q/../x", "q x", "../etc", "q?x=1", "q%2f", "_q", None):
        assert not logic.valid_id(bad)


def test_config_shape_errors(tmp_path):
    for cfg in ([], {"profiles": []}, {"default_profile": "x", "profiles": {"x": None}}):
        with pytest.raises(ConfigError):
            load_profile(write_cfg(tmp_path, cfg))


def test_wire_partial_change_has_no_answer():
    # an edit that only changes the text must not invent an answer
    assert logic.to_wire_question({"format": "true_false", "text": "new"}) == {
        "format": "true_false", "text": "new"}


ROWS = [
    {"question_id": "q1", "format": "true_false", "status": "draft", "tags": ["a"], "text": "x",
     "answer": {"choices": [{"text": "True", "correct": False}, {"text": "False", "correct": True}]}},
    {"question_id": "q2", "format": "multiple_choice", "status": "approved", "tags": ["a", "b"], "text": "y",
     "answer": {"choices": [{"text": "p", "correct": True}]}},
    {"question_id": "q3", "format": "true_false", "status": "approved", "tags": [], "text": "z"},
]


def test_filter_questions():
    ids = lambda rows: [r["question_id"] for r in rows]
    assert ids(logic.filter_questions(ROWS, tag="a")) == ["q1", "q2"]
    assert ids(logic.filter_questions(ROWS, tag="b", fmt="mc")) == ["q2"]
    assert ids(logic.filter_questions(ROWS, fmt="tf", status="approved")) == ["q3"]
    assert ids(logic.filter_questions(ROWS, question_id="q1")) == ["q1"]
    assert ids(logic.filter_questions(ROWS)) == ["q1", "q2", "q3"]


def test_compact_question():
    c = logic.compact_question(ROWS[0])
    assert c == {"question_id": "q1", "format": "true_false", "status": "draft",
                 "tags": ["a"], "sub_method": None, "deletable": False,
                 "text": "x", "correct": "False"}
    assert logic.compact_question({**ROWS[0], "sub_method": "two_prop"})["sub_method"] == "two_prop"
    assert logic.compact_question(ROWS[2])["correct"] is None


def test_deletable_and_delete_refusal():
    never = {"status": "draft", "ever_approved": False}
    assert logic.deletable(never) and logic.delete_refusal(never, "q1") is None
    # an older wwApi does not say: not flagged deletable, but wwApi decides
    assert not logic.deletable({"status": "draft"})
    assert logic.delete_refusal({"status": "draft"}, "q1") is None
    for row in ({"status": "draft", "ever_approved": True},
                {"status": "approved", "ever_approved": True}):
        assert not logic.deletable(row)
        assert "archive_question" in logic.delete_refusal(row, "q1")
    assert "already archived" in logic.delete_refusal({"status": "retired"}, "q1")
    assert "no such" in logic.delete_refusal(None, "q1")


def test_filter_status_archived_alias():
    rows = [{"question_id": "a", "status": "retired"}, {"question_id": "b", "status": "draft"}]
    for word in ("archived", "retired"):
        assert [r["question_id"] for r in logic.filter_questions(rows, status=word)] == ["a"]


def test_gates():
    assert logic.draft_gate({"status": "draft"}, "q1", "live") is None
    assert "live" in logic.draft_gate({"status": "approved"}, "q1", "live")
    assert "restore_question" in logic.draft_gate({"status": "retired"}, "q1", "live")
    assert "no such" in logic.draft_gate(None, "q1", "live")
    assert logic.live_gate({"status": "approved"}, "q1", "draft_tool") is None
    assert "draft_tool" in logic.live_gate({"status": "draft"}, "q1", "draft_tool")
    assert "restore_question" in logic.live_gate({"status": "retired"}, "q1", "draft_tool")
    assert "no such" in logic.live_gate(None, "q1", "draft_tool")


def test_scenario_view():
    row = {"scenario_id": "sm_x_01", "status": "draft", "fields_json": '{"title": "T"}'}
    assert logic.scenario_view(row, False) == {"scenario_id": "sm_x_01", "status": "draft",
                                               "deletable": False}
    assert logic.scenario_view(row, True)["fields"] == {"title": "T"}
    assert "fields_json" not in logic.scenario_view(row, True)
    assert logic.scenario_view({"fields_json": "not json"}, True)["fields"] is None


def test_read_source(tmp_path):
    ok = tmp_path / "ok.txt"
    ok.write_text("x" * logic.SOURCE_TEXT_MAX)
    assert logic.read_source(str(ok))[1] is None
    big = tmp_path / "big.txt"
    big.write_text("x" * (logic.SOURCE_TEXT_MAX + 1))
    text, err = logic.read_source(str(big))
    assert text is None and "40001" in err and "truncation" in err
    empty = tmp_path / "e.txt"
    empty.write_text("  \n")
    assert "empty" in logic.read_source(str(empty))[1]
    assert "not a file" in logic.read_source(str(tmp_path / "nope"))[1]
    binary = tmp_path / "b.bin"
    binary.write_bytes(b"\xff\xfe\x00")
    assert "UTF-8" in logic.read_source(str(binary))[1]


def test_trim_preview_focus():
    resp = {
        "preview_seed": 3,
        "payload": {
            "template": {"title": "T"}, "question_text": "Q",
            "questions": [{"id": "hypotheses", "text": "State...", "answer": {"x": 1}}],
            "substitutions": {"null_value": 16, "p_value": 0.01, "sample_mean": 15.3},
            "solution": {"big": 1}, "data": {"values": [1, 2]},
        },
        "variants": [{"focus": "null", "direction": "less", "question_text": "V", "extra": 1}],
    }
    out = logic.trim_preview(resp, "focus")
    assert out["title"] == "T" and out["question_text"] == "Q" and out["preview_seed"] == 3
    assert out["framing"] == "focus"
    assert out["parts"] == [{"id": "hypotheses", "text": "State..."}]
    assert out["drawn"] == {"null_value": 16, "p_value": 0.01, "sample_mean": 15.3}
    assert out["variants"] == [{"focus": "null", "direction": "less", "question_text": "V"}]
    assert "solution" not in out and "data" not in out


def test_trim_preview_single_keeps_every_scalar():
    subs = {
        "n1": 8, "n3": 12, "f_statistic": 4.2, "df_between": 3, "df_within": 40,
        "group2_label": "Bent-shaft", "statistical_decision": "reject",
        "values": [1, 2], "conclusion_correct": True, "long": "x" * 81,
        "nested": {"a": 1},
    }
    resp = {"payload": {"substitutions": subs},
            "variants": [{"focus": "null", "direction": "less", "question_text": "V"}]}
    out = logic.trim_preview(resp, "single")
    assert out["drawn"] == {"n1": 8, "n3": 12, "f_statistic": 4.2, "df_between": 3,
                            "df_within": 40, "group2_label": "Bent-shaft",
                            "statistical_decision": "reject", "conclusion_correct": True}
    assert out["framing"] == "single" and "variants" not in out
    assert "variants" not in logic.trim_preview({"payload": {}}, "focus")


def test_trim_preview_parts_keep_choices():
    plain = [{"text": "Reject the null hypothesis", "correct": True},
             {"text": "Accept the null hypothesis", "correct": False}]
    keyed = [{"text": "The means differ.", "value": "reject"},
             {"text": "No evidence.", "value": "fail to reject"}]
    resp = {"payload": {"questions": [
        {"id": "decision", "text": "Decision?", "type": "decision_making",
         "answer": {"format": "multiple_choice", "randomize_choices": True, "choices": plain}},
        {"id": "conclusion", "text": "Conclusion?",
         "answer": {"format": "multiple_choice", "choice_key": "statistical_decision",
                    "choices": keyed}},
        {"id": "f_statistic", "text": "F?", "answer": {"format": "numeric", "key": "f_statistic"}},
        {"id": "bare", "text": "no answer"},
    ]}}
    parts = logic.trim_preview(resp, "single")["parts"]
    assert parts == [
        {"id": "decision", "text": "Decision?", "choices": plain},
        {"id": "conclusion", "text": "Conclusion?", "choices": keyed,
         "choice_key": "statistical_decision"},
        {"id": "f_statistic", "text": "F?"},
        {"id": "bare", "text": "no answer"},
    ]


def test_preview_busy_budget():
    # a spec-driven preview holds the slot up to 20 s server-side
    assert logic.PREVIEW_BUSY_RETRIES == 4 and logic.PREVIEW_BUSY_WAIT == 2.0


def test_kind_help_and_unknown_kinds():
    assert set(logic.KIND_HELP) == {"text", "textarea", "tags", "select", "int", "range",
                                    "prop_range", "labels", "choices"}
    spec = {"fields": [{"id": "a", "kind": "text"}, {"id": "b", "kind": "labelled_props"},
                       {"id": "c", "kind": "prop_range"}, {"id": "d", "kind": "matrix"}]}
    assert logic.unknown_kinds(spec) == [{"id": "b", "kind": "labelled_props"},
                                         {"id": "d", "kind": "matrix"}]
    assert logic.unknown_kinds({"fields": [{"id": "a", "kind": "labels"}]}) == []
    assert logic.unknown_kinds({}) == []
    assert "flat" in logic.FLAT_RULE


def test_kind_lines_server_wins_over_fallback():
    spec = {"kind_shapes": {"text": "server text line", "matrix": "a JSON matrix"},
            "fields": [{"id": "a", "kind": "text"}, {"id": "d", "kind": "matrix"}]}
    lines = logic.kind_lines(spec)
    assert lines["text"] == "server text line" and lines["matrix"] == "a JSON matrix"
    assert lines["int"] == logic.KIND_HELP["int"]  # fallback still fills the rest
    assert logic.unknown_kinds(spec) == []  # a kind only the server describes is known


def test_kind_lines_absent_or_malformed_falls_back():
    assert logic.kind_lines({}) == logic.KIND_HELP
    for bad in ("text", ["text"], {"text": 3}, {"text": None}, None):
        spec = {"kind_shapes": bad, "fields": [{"id": "d", "kind": "matrix"}]}
        assert logic.kind_lines(spec) == logic.KIND_HELP
        assert logic.unknown_kinds(spec) == [{"id": "d", "kind": "matrix"}]


def test_preview_framing():
    assert logic.preview_framing({}) == "focus"  # older wwApi: focus only
    assert logic.preview_framing({"framing": "focus"}) == "focus"
    assert logic.preview_framing({"framing": "single"}) == "single"
    with pytest.raises(ValueError, match="'grid' for two_way.*update wwMcp"):
        logic.preview_framing({"framing": "grid", "sub_method": "two_way"})


def test_framing_note():
    f = logic.framing_note("focus", ["body_null", "body_alt"])
    assert f.startswith("Two bodies (body_null, body_alt): ") and "six framings" in f
    s = logic.framing_note("single", ["body"])
    assert s.startswith("One body (body): ") and "no framings" in s
    assert logic.framing_note("single", []).startswith("One body: ")
    assert logic.framing_note("focus", None).startswith("Two bodies: ")


def test_preview_failure():
    hard = {"ok": False, "http_status": 422, "code": "preview_hard_to_satisfy", "error": "widen"}
    out = logic.preview_failure(hard)
    assert out["for_instructor"] is True and "Do not resend" in out["advice"]
    assert "effect size" not in out["advice"] and out["error"] == "widen"
    assert "for_instructor" not in hard  # the input is not changed
    t = logic.preview_failure({"ok": False, "code": "preview_timeout"})
    assert t["for_instructor"] is True and "fewer groups" not in t["advice"]
    b = logic.preview_failure({"ok": False, "code": "preview_busy"})
    assert b["for_instructor"] is False and str(logic.PREVIEW_BUSY_RETRIES) in b["advice"]
    for other in ({"ok": False, "issues": []}, {"ok": False, "code": "x"}):
        assert logic.preview_failure(other) == other


def test_scenario_delete_refusal():
    assert logic.scenario_delete_refusal({"status": "draft", "ever_approved": False}, "s1") is None
    assert logic.scenario_delete_refusal({"status": "draft"}, "s1") is None  # wwApi decides
    assert "no such scenario" in logic.scenario_delete_refusal(None, "s1")
    assert "is archived" in logic.scenario_delete_refusal({"status": "retired"}, "s1")
    for row in ({"status": "approved"}, {"status": "draft", "ever_approved": True}):
        assert "archive_scenario" in logic.scenario_delete_refusal(row, "s1")


def test_scenario_tag_refusal():
    assert logic.scenario_tag_refusal(None, "s1") is None
    assert logic.scenario_tag_refusal({"status": "approved"}, "s1") is None
    assert "restore_scenario" in logic.scenario_tag_refusal({"status": "retired"}, "s1")
    for status in ("draft", "generating", "failed"):
        r = logic.scenario_tag_refusal({"status": status}, "s1")
        assert f"is {status}" in r and "approve_scenario" in r


IMPACT = {
    "problems": [
        {"problem_id": "p1", "name": "HW1", "kind": "x", "pool": {}, "before": {}, "after": {},
         "short": True, "message": "needs 5, has 4"},
        {"problem_id": "p2", "name": "HW2", "short": False, "message": "10 left"},
    ],
    "not_assessed": [{"problem_id": "p3", "name": "HW3"}],
    "other_instructors": [{"owner": "tim", "count": 2}],
}


def test_impact_summary():
    s = logic.impact_summary(IMPACT)
    assert s["blocking"] is True
    assert s["short"] == [{"problem_id": "p1", "name": "HW1", "message": "needs 5, has 4"}]
    assert s["affected"] == [{"problem_id": "p2", "name": "HW2", "message": "10 left"}]
    assert s["not_assessed"] == [{"problem_id": "p3", "name": "HW3"}]
    assert s["other_instructors"] == [{"owner": "tim", "count": 2}]
    # not_assessed alone blocks; non-short problems alone do not
    assert logic.impact_summary({"not_assessed": IMPACT["not_assessed"]})["blocking"]
    assert not logic.impact_summary({"problems": IMPACT["problems"][1:]})["blocking"]
    assert logic.impact_summary({"other_instructors": [{"owner": "tim", "count": 1}]})["blocking"]
    empty = logic.impact_summary({})
    assert not empty["blocking"] and empty["short"] == [] and empty["other_instructors"] == []


def test_impact_refusal():
    end = 'call archive_question again with confirm_short="abc1234567".'
    r = logic.impact_refusal(logic.impact_summary(IMPACT), "archive_question", "abc1234567")
    assert r.startswith("archive_question was not run: it would leave saved problems short. ")
    assert ("HW1 (p1): needs 5, has 4; HW3 (p3): wwApi could not assess it; "
            "2 saved problem(s) of tim. ") in r
    assert r.endswith("Show this to the instructor; if they still want it, " + end)
    o = logic.impact_refusal(
        logic.impact_summary({"other_instructors": [{"owner": "tim", "count": 2}]}), "x", "t")
    assert o.startswith("x was not run: it takes content out of pools that other instructors'")
    assert "2 saved problem(s) of tim" in o
    n = logic.impact_refusal(logic.impact_summary({"not_assessed": IMPACT["not_assessed"]}),
                             "x", "t")
    assert n.startswith("x was not run: it takes content out of pools that saved problems use, "
                        "and wwApi could not assess")
    assert "HW3 (p3): wwApi could not assess it. Show this" in n
    m = logic.impact_refusal(logic.impact_summary(IMPACT), "x", "t", logic.TOKEN_MISMATCH)
    assert (logic.TOKEN_MISMATCH + " Show this") in m and m.endswith('confirm_short="t".')
    u = logic.impact_unknown_refusal("x", "boom", "t")
    assert "(boom)" in u and "impact is unknown" in u and u.endswith('confirm_short="t".')


def test_impact_malformed():
    assert logic.impact_malformed(
        {"problems": [], "not_assessed": [], "other_instructors": []}) is None
    assert "problems, not_assessed, other_instructors" in logic.impact_malformed({})
    assert "not_assessed" in logic.impact_malformed(
        {"problems": [], "not_assessed": {}, "other_instructors": []})


def test_impact_token():
    s = logic.impact_summary(IMPACT)
    t = logic.impact_token("archive_question", ["q1"], s)
    assert len(t) == 10 and all(c in "0123456789abcdef" for c in t)
    assert t == logic.impact_token("archive_question", ["q1"], logic.impact_summary(IMPACT))
    assert t != logic.impact_token("unapprove_question", ["q1"], s)
    assert t != logic.impact_token("archive_question", ["q2"], s)
    # affected (non-short) problems are not part of what the token binds
    fewer = logic.impact_summary({**IMPACT, "problems": IMPACT["problems"][:1]})
    assert t == logic.impact_token("archive_question", ["q1"], fewer)
    changed = logic.impact_summary({**IMPACT, "other_instructors": [{"owner": "tim", "count": 3}]})
    assert t != logic.impact_token("archive_question", ["q1"], changed)
    unknown = logic.impact_token("archive_question", ["q1"], None)
    assert unknown != t and unknown == logic.impact_token("archive_question", ["q1"], None)


def test_filter_scenarios_archived_alias():
    rows = [{"scenario_id": "a", "status": "retired"}, {"scenario_id": "b", "status": "draft"}]
    for word in ("archived", "retired"):
        assert [r["scenario_id"] for r in logic.filter_scenarios(rows, status=word)] == ["a"]


def test_scenario_view_deletable():
    assert logic.scenario_view({"status": "draft", "ever_approved": False}, False)["deletable"]
    assert not logic.scenario_view({"status": "draft", "ever_approved": True}, False)["deletable"]
    assert not logic.scenario_view({"status": "draft"}, False)["deletable"]


def test_valid_id_owa():
    assert logic.valid_id("owa_mcptest_01")


def test_kind_lines_rejects_blank_long_or_multiline_text():
    for bad in ("", "   ", "x" * 401, "line one\nline two"):
        spec = {"kind_shapes": {"text": "fine", "matrix": bad},
                "fields": [{"id": "d", "kind": "matrix"}]}
        assert logic.kind_lines(spec) == logic.KIND_HELP
        assert logic.unknown_kinds(spec) == [{"id": "d", "kind": "matrix"}]
