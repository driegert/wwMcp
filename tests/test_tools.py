"""What the question tools actually send. A fake client stands in for wwApi:
these check the payload wwMcp composes, not wwApi's behaviour (the smoke test
covers that)."""

import pytest

from wwmcp import server


IMPACT = "/v1/problems/impact"
EMPTY_IMPACT = {"ok": True, "problems": [], "not_assessed": [], "other_instructors": []}


class FakeApi:
    """Answers GET /v1/questions with one row and records writes. The impact
    route and any other GET are not configured here: calling them fails."""

    def __init__(self, row, impact=None):
        self.row, self.sent, self.impact = row, [], impact

    def get(self, path, **params):
        if path != "/v1/questions":
            raise AssertionError(f"unconfigured GET {path}")
        return {"ok": True, "questions": [self.row]}

    def patch(self, path, json=None, **kw):
        self.sent.append(("PATCH", path, json))
        return {"ok": True}

    def post(self, path, json=None, **kw):
        if path == IMPACT and self.impact is None:
            raise AssertionError("unconfigured POST /v1/problems/impact")
        self.sent.append(("POST", path, json))
        return dict(self.impact) if path == IMPACT else {"ok": True}

    def delete(self, path, **params):
        self.sent.append(("DELETE", path, params))
        return {"ok": True}


def fake(monkeypatch, status="draft", fmt="true_false", impact=None, **row):
    api = FakeApi({"question_id": "q_x_0001", "status": status, "format": fmt, **row}, impact)
    monkeypatch.setattr(server, "_api", api)
    return api


@pytest.mark.parametrize("tool,status", [
    (server.update_question_draft, "draft"),
    (server.edit_live_question, "approved"),
])
def test_method_edit_payload(monkeypatch, tool, status):
    api = fake(monkeypatch, status)
    # set: only the method and the status precondition are sent
    assert tool("q_x_0001", {"sub_method": "single_mean"})["ok"]
    # clear: an explicit null reaches wwApi (absent would mean "keep")
    assert tool("q_x_0001", {"sub_method": None})["ok"]
    # an edit that does not mention the method does not send the key
    assert tool("q_x_0001", {"text": "t"})["ok"]
    assert [body for _, _, body in api.sent] == [
        {"sub_method": "single_mean", "expect_status": status},
        {"sub_method": None, "expect_status": status},
        {"text": "t", "expect_status": status},
    ]


def test_edit_refuses_unknown_keys(monkeypatch):
    api = fake(monkeypatch)
    for changes in ({"submethod": "single_mean"}, {"text": "t", "status": "approved"}):
        r = server.update_question_draft("q_x_0001", changes)
        assert not r["ok"] and "cannot be edited" in r["error"]
    assert api.sent == []


def test_method_edit_respects_the_status_gate(monkeypatch):
    api = fake(monkeypatch, "approved")
    r = server.update_question_draft("q_x_0001", {"sub_method": "single_mean"})
    assert not r["ok"] and "edit_live_question" in r["error"] and api.sent == []


def test_revise_never_sends_a_method(monkeypatch, tmp_path):
    api = fake(monkeypatch)
    src = tmp_path / "notes.md"
    src.write_text("some notes")
    q = {"format": "tf", "text": "s", "is_true": True, "sub_method": "single_mean"}
    assert server.server_draft_questions("tf", str(src), revise_question=q, instruction="shorter")["ok"]
    (_, path, body), = api.sent
    assert path == "/v1/draft/questions" and "sub_method" not in body["question"]


def test_archive_and_restore_keep_the_wire_verbs(monkeypatch):
    api = fake(monkeypatch, "approved", impact=EMPTY_IMPACT)
    assert server.archive_question("q_x_0001")["ok"]
    assert server.restore_question("q_x_0001")["ok"]
    assert [(m, p) for m, p, _ in api.sent] == [
        ("POST", "/v1/problems/impact"),
        ("POST", "/v1/questions/q_x_0001/retire"),
        ("POST", "/v1/questions/q_x_0001/restore"),
    ]


def test_delete_only_a_never_approved_draft(monkeypatch):
    api = fake(monkeypatch, "draft", ever_approved=False)
    assert server.delete_question_draft("q_x_0001")["ok"]
    assert api.sent == [("DELETE", "/v1/questions/q_x_0001", {})]
    for status, ever in (("draft", True), ("approved", True), ("retired", True)):
        api = fake(monkeypatch, status, ever_approved=ever)
        r = server.delete_question_draft("q_x_0001")
        assert not r["ok"] and api.sent == []
    assert not server.delete_question_draft("q/../x")["ok"]


def test_lifecycle_tools_are_tiered():
    assert set(server.CONFIRMED_TOOLS) == {
        "approve_question", "unapprove_question", "approve_scenario", "unapprove_scenario",
        "edit_live_question", "tag_live", "untag_live",
        "archive_question", "delete_question_draft",
        "archive_scenario", "delete_scenario_draft", "grow_scenario",
    }
    assert "restore_question" not in server.CONFIRMED_TOOLS
    assert "restore_scenario" not in server.CONFIRMED_TOOLS


# --------------------------------------------------------------------------
# Scenario tools: a path-routed fake that records every call, GETs included.


class RoutedApi:
    """routes: {(METHOD, path): reply or [reply, ...]}; a list is consumed one
    reply per call (the last one repeats). A call to a route the test did not
    configure fails the test."""

    def __init__(self, routes=None):
        self.routes, self.calls = dict(routes or {}), []

    def _reply(self, method, path, body):
        self.calls.append((method, path, body))
        if (method, path) not in self.routes:
            raise AssertionError(f"unconfigured {method} {path}")
        r = self.routes[(method, path)]
        if isinstance(r, list):
            r = r.pop(0) if len(r) > 1 else r[0]
        return dict(r)

    def get(self, path, **params):
        return self._reply("GET", path, params)

    def post(self, path, json=None, **kw):
        return self._reply("POST", path, json)

    def patch(self, path, json=None, **kw):
        return self._reply("PATCH", path, json)

    def delete(self, path, **params):
        return self._reply("DELETE", path, params)

    def request(self, method, path, params=None, **kw):
        return self._reply(method, path, params)

    def sent(self, method=None, path=None):
        return [c for c in self.calls
                if (method is None or c[0] == method) and (path is None or c[1] == path)]

    def writes(self):
        return [c for c in self.calls if c[0] != "GET" and c[1] != "/v1/problems/impact"]


def routed(monkeypatch, routes=None):
    api = RoutedApi(routes)
    monkeypatch.setattr(server, "_api", api)
    api.slept = []
    monkeypatch.setattr(server, "_sleep", api.slept.append)
    return api


OK = {"ok": True}


SPEC = "/v1/scenario-fields"
PREVIEW = "/v1/draft/preview"
FOCUS_SPEC = {"ok": True, "sub_method": "single_mean", "framing": "focus",
              "bodies": ["body_null", "body_alt"], "fields": [{"id": "title", "kind": "text"}]}
SINGLE_SPEC = {"ok": True, "sub_method": "one_way_anova", "framing": "single",
               "bodies": ["body"], "spec_driven": True, "practice_fields": ["pq1"],
               "fields": [{"id": "title", "kind": "text"},
                          {"id": "group_labels", "kind": "labels"},
                          {"id": "n_range", "kind": "range"}]}
RENDERED = {"ok": True, "preview_seed": 1,
            "payload": {"question_text": "Q", "substitutions": {"f_statistic": 4.2},
                        "solution": {"x": 1}},
            "variants": [{"focus": "null", "direction": "less", "question_text": "V"}]}
BUSY = {"ok": False, "http_status": 429, "code": "preview_busy", "error": "busy"}


def test_preview_focus_asks_for_variants(monkeypatch):
    api = routed(monkeypatch, {("GET", SPEC): FOCUS_SPEC, ("POST", PREVIEW): RENDERED})
    r = server.preview_scenario("single_mean", {"title": "T"})
    assert r["ok"] and r["framing"] == "focus" and r["variants"]
    (_, _, body), = api.sent("POST", PREVIEW)
    assert body["variants"] is True and body["preview_seed"] == 1


def test_preview_single_sends_no_variants(monkeypatch):
    reply = {**RENDERED, "framing": "single"}
    api = routed(monkeypatch, {("GET", SPEC): SINGLE_SPEC, ("POST", PREVIEW): reply})
    r = server.preview_scenario("one_way_anova", {"title": "T"})
    (_, _, body), = api.sent("POST", PREVIEW)
    assert "variants" not in body
    assert r["framing"] == "single" and "variants" not in r
    assert r["drawn"] == {"f_statistic": 4.2} and "solution" not in r


def test_preview_full_returns_wwapi_reply(monkeypatch):
    routed(monkeypatch, {("GET", SPEC): {"ok": True}, ("POST", PREVIEW): RENDERED})
    r = server.preview_scenario("single_mean", {}, full=True)
    assert r["payload"]["solution"] == {"x": 1} and r["framing"] == "focus"


def test_preview_unknown_framing_or_spec_failure_sends_nothing(monkeypatch):
    api = routed(monkeypatch, {("GET", SPEC): {**FOCUS_SPEC, "framing": "grid"}})
    r = server.preview_scenario("x", {})
    assert not r["ok"] and "update wwMcp" in r["error"] and api.sent("POST") == []
    down = {"ok": False, "http_status": 404, "error": "unknown sub_method"}
    api = routed(monkeypatch, {("GET", SPEC): down})
    assert server.preview_scenario("x", {}) == down and api.sent("POST") == []


DEFINITION_SPEC = {"ok": True, "sub_method": "computed", "builder": "definition",
                   "schema_url": "/v1/computed/schema?version=1", "fields": []}


def test_a_method_not_built_from_fields_is_refused_and_nothing_is_sent(monkeypatch):
    api = routed(monkeypatch, {("GET", SPEC): DEFINITION_SPEC})
    for r in (server.authoring_guide("scenario", sub_method="computed"),
              server.preview_scenario("computed", {"definition": "{}"})):
        assert not r["ok"] and r["builder"] == "definition" and r["for_instructor"] is True
        assert "'definition'" in r["error"] and "computed" in r["error"]
        assert r["advice"] == server.logic.BUILDER_ADVICE
    # only the spec was read: no rules fetch, no preview
    assert {c[1] for c in api.calls} == {SPEC} and api.sent("POST") == []


def test_builder_templates_or_absent_is_authored_as_before(monkeypatch):
    for spec in (FOCUS_SPEC, {**FOCUS_SPEC, "builder": "templates"}):
        api = routed(monkeypatch, {("GET", SPEC): spec, ("POST", PREVIEW): RENDERED,
                                   ("GET", "/v1/draft/chat/prompt"): {"ok": True, "system_prompt": "R"}})
        assert server.preview_scenario("single_mean", {"title": "T"})["ok"]
        assert len(api.sent("POST", PREVIEW)) == 1
        assert server.authoring_guide("scenario", sub_method="single_mean")["ok"]


def test_preview_busy_is_resent_then_advised(monkeypatch):
    api = routed(monkeypatch, {("GET", SPEC): SINGLE_SPEC, ("POST", PREVIEW): BUSY})
    r = server.preview_scenario("one_way_anova", {})
    assert len(api.sent("POST", PREVIEW)) == 1 + 4
    # four waits of 2 s: together they outlast a 20 s spec-driven preview's share
    assert api.slept == [2.0, 2.0, 2.0, 2.0]
    assert not r["ok"] and r["for_instructor"] is False and "4 times" in r["advice"]


def test_preview_busy_then_success(monkeypatch):
    api = routed(monkeypatch, {("GET", SPEC): SINGLE_SPEC,
                               ("POST", PREVIEW): [BUSY, {**RENDERED, "framing": "single"}]})
    r = server.preview_scenario("one_way_anova", {})
    assert r["ok"] and len(api.sent("POST", PREVIEW)) == 2 and api.slept == [2.0]


@pytest.mark.parametrize("code,status", [("preview_hard_to_satisfy", 422), ("preview_timeout", 504)])
def test_preview_hard_failures_are_not_resent(monkeypatch, code, status):
    fail = {"ok": False, "http_status": status, "code": code, "error": "msg"}
    api = routed(monkeypatch, {("GET", SPEC): SINGLE_SPEC, ("POST", PREVIEW): fail})
    r = server.preview_scenario("one_way_anova", {})
    assert len(api.sent("POST", PREVIEW)) == 1
    assert r["for_instructor"] is True and r["error"] == "msg"


RULES = {("GET", "/v1/draft/chat/prompt"): {"ok": True, "system_prompt": "rules"}}


def test_guide_copies_spec_keys(monkeypatch):
    routed(monkeypatch, {("GET", SPEC): SINGLE_SPEC, **RULES})
    r = server.authoring_guide("scenario", sub_method="one_way_anova")
    assert r["ok"] and r["framing"] == "single" and r["bodies"] == ["body"]
    assert r["spec_driven"] is True and r["practice_fields"] == ["pq1"]
    assert r["framing_note"].startswith("One body (body)")
    assert set(r["value_shapes"]) == {"text", "labels", "range"}
    assert r["flat_rule"] == server.logic.FLAT_RULE and "scaffolds" in r["practice_note"]


def test_guide_uses_server_kind_shapes(monkeypatch):
    spec = {**SINGLE_SPEC, "kind_shapes": {"text": "SERVER", "labels": "L", "range": "R",
                                           "matrix": "unused"}}
    routed(monkeypatch, {("GET", SPEC): spec, **RULES})
    r = server.authoring_guide("scenario", sub_method="one_way_anova")
    assert r["ok"] and r["value_shapes"] == {"text": "SERVER", "labels": "L", "range": "R"}


def test_guide_accepts_kind_only_the_server_describes(monkeypatch):
    spec = {**SINGLE_SPEC, "fields": [{"id": "m", "kind": "matrix"}],
            "kind_shapes": {"matrix": "a JSON matrix"}}
    routed(monkeypatch, {("GET", SPEC): spec, **RULES})
    r = server.authoring_guide("scenario", sub_method="one_way_anova")
    assert r["ok"] and r["value_shapes"] == {"matrix": "a JSON matrix"}


def test_guide_falls_back_without_or_with_malformed_kind_shapes(monkeypatch):
    for extra in ({}, {"kind_shapes": ["text"]}, {"kind_shapes": {"text": 1}}):
        routed(monkeypatch, {("GET", SPEC): {**SINGLE_SPEC, **extra}, **RULES})
        r = server.authoring_guide("scenario", sub_method="one_way_anova")
        assert r["ok"] and r["value_shapes"]["text"] == server.logic.KIND_HELP["text"]


def test_guide_never_passes_kind_shapes_through(monkeypatch):
    good = {**SINGLE_SPEC, "kind_shapes": {"text": "SERVER", "labels": "L", "range": "R"}}
    bad = {**SINGLE_SPEC, "kind_shapes": {"text": "REJECTED\nsecond line"}}
    unknown = {**SINGLE_SPEC, "fields": [{"id": "m", "kind": "matrix"}],
               "kind_shapes": {"matrix": "REJECTED " * 100}}
    for spec in (good, bad, unknown):
        routed(monkeypatch, {("GET", SPEC): spec, **RULES})
        r = server.authoring_guide("scenario", sub_method="one_way_anova")
        assert "kind_shapes" not in r.get("spec", {})
        assert "REJECTED" not in repr(r)
    assert r["ok"] is False and r["unknown_kinds"] == [{"id": "m", "kind": "matrix"}]


def test_guide_older_spec_keys_stay_absent(monkeypatch):
    routed(monkeypatch, {("GET", SPEC): {"ok": True, "fields": [{"id": "t", "kind": "text"}]},
                         **RULES})
    r = server.authoring_guide("scenario", sub_method="single_mean")
    assert r["ok"] and not {"framing", "bodies", "practice_fields", "spec_driven"} & set(r)
    assert r["framing_note"].startswith("Two bodies:")


def test_guide_refuses_unknown_kind(monkeypatch):
    spec = {**SINGLE_SPEC, "fields": [{"id": "b", "kind": "matrix"}, {"id": "a", "kind": "grid"},
                                      {"id": "c", "kind": "matrix"}]}
    routed(monkeypatch, {("GET", SPEC): spec})
    r = server.authoring_guide("scenario", sub_method="one_way_anova")
    assert not r["ok"] and "kind(s) grid, matrix (fields b, a, c)" in r["error"]
    assert r["spec"] == spec and len(r["unknown_kinds"]) == 3


def impact(**lists):
    return {**EMPTY_IMPACT, **lists}


SHORT_P = {"problem_id": "p1", "name": "HW1", "short": True, "message": "needs 5, has 4"}
BLOCKING = impact(problems=[SHORT_P])
AFFECTED = impact(problems=[{"problem_id": "p2", "name": "HW2", "short": False,
                             "message": "10 left"}])
NOT_ASSESSED = impact(not_assessed=[{"problem_id": "p3", "name": "HW3"}])
GATED = [
    (server.archive_question, "q_x_0001", "/v1/questions/q_x_0001/retire",
     {"remove_questions": ["q_x_0001"]}),
    (server.unapprove_question, "q_x_0001", "/v1/questions/q_x_0001/unapprove",
     {"remove_questions": ["q_x_0001"]}),
    (server.unapprove_scenario, "sm_x_01", "/v1/scenarios/sm_x_01/unapprove",
     {"remove_scenarios": ["sm_x_01"]}),
    (server.archive_scenario, "sm_x_01", "/v1/scenarios/retire",
     {"remove_scenarios": ["sm_x_01"]}),
]


@pytest.mark.parametrize("tool,item,path,impact_body", GATED)
def test_impact_gate_blocks_then_confirms_with_the_token(monkeypatch, tool, item, path, impact_body):
    api = routed(monkeypatch, {("POST", IMPACT): BLOCKING, ("POST", path): OK})
    r = tool(item)
    assert not r["ok"] and "HW1 (p1)" in r["error"] and r["impact"]["blocking"]
    token = r["confirm_token"]
    assert len(token) == 10 and int(token, 16) >= 0
    assert r["error"].endswith(
        f'call {tool.__name__} again with confirm_short="{token}".')
    assert api.writes() == [] and api.sent("POST", IMPACT)[0][2] == impact_body
    r = tool(item, confirm_short=token)
    assert r["ok"] and r["impact"]["short"][0]["problem_id"] == "p1"
    assert [c[1] for c in api.writes()] == [path]


@pytest.mark.parametrize("tool,item,path,impact_body", GATED)
def test_impact_gate_refuses_a_guessed_token(monkeypatch, tool, item, path, impact_body):
    api = routed(monkeypatch, {("POST", IMPACT): BLOCKING})
    token = tool(item)["confirm_token"]
    for guess in ("true", "True", "yes", "0123456789"):
        r = tool(item, confirm_short=guess)
        assert not r["ok"] and r["confirm_token"] == token
        assert "does not match" in r["error"] and "HW1 (p1)" in r["error"]
    assert api.writes() == []


def test_impact_gate_refuses_a_stale_token(monkeypatch):
    path = "/v1/questions/q_x_0001/retire"
    worse = impact(problems=[SHORT_P, {**SHORT_P, "problem_id": "p9", "name": "HW9"}])
    api = routed(monkeypatch, {("POST", IMPACT): [BLOCKING, worse], ("POST", path): OK})
    old = server.archive_question("q_x_0001")["confirm_token"]
    r = server.archive_question("q_x_0001", confirm_short=old)
    assert not r["ok"] and "does not match" in r["error"] and "HW9 (p9)" in r["error"]
    assert r["confirm_token"] != old and api.writes() == []
    assert server.archive_question("q_x_0001", confirm_short=r["confirm_token"])["ok"]
    assert len(api.writes()) == 1


def test_impact_token_is_bound_to_the_tool_and_id(monkeypatch):
    routed(monkeypatch, {("POST", IMPACT): BLOCKING})
    a = server.archive_question("q_x_0001")["confirm_token"]
    b = server.unapprove_question("q_x_0001")["confirm_token"]
    c = server.archive_question("q_x_0002")["confirm_token"]
    assert len({a, b, c}) == 3
    r = server.unapprove_question("q_x_0001", confirm_short=a)
    assert not r["ok"] and "does not match" in r["error"]


def test_not_assessed_blocks(monkeypatch):
    path = "/v1/scenarios/sm_x_01/unapprove"
    api = routed(monkeypatch, {("POST", IMPACT): NOT_ASSESSED, ("POST", path): OK})
    r = server.unapprove_scenario("sm_x_01")
    assert not r["ok"] and "HW3 (p3): wwApi could not assess it" in r["error"]
    assert api.writes() == []
    assert server.unapprove_scenario("sm_x_01", confirm_short=r["confirm_token"])["ok"]


DOWN = {"ok": False, "http_status": 500, "error": "boom"}


@pytest.mark.parametrize("bad", [
    DOWN,
    {"ok": True},                                   # keys missing
    {**EMPTY_IMPACT, "problems": {}},               # an object where a list belongs
    {**EMPTY_IMPACT, "not_assessed": None},
    {**EMPTY_IMPACT, "other_instructors": "tim"},
])
@pytest.mark.parametrize("tool,item,path,impact_body", GATED)
def test_impact_check_failure_or_malformed_reply(monkeypatch, tool, item, path, impact_body, bad):
    api = routed(monkeypatch, {("POST", IMPACT): bad, ("POST", path): OK})
    r = tool(item)
    assert not r["ok"] and r["impact_unknown"] is True and "impact is unknown" in r["error"]
    assert ("boom" if bad is DOWN else "no list for") in r["error"]
    assert api.writes() == []
    assert not tool(item, confirm_short="true")["ok"] and api.writes() == []
    r = tool(item, confirm_short=r["confirm_token"])
    assert r["ok"] and r["impact_unknown"] is True and "impact" not in r
    assert len(api.writes()) == 1


def test_unknown_token_does_not_cover_findings(monkeypatch):
    path = "/v1/questions/q_x_0001/retire"
    api = routed(monkeypatch, {("POST", IMPACT): [DOWN, BLOCKING], ("POST", path): OK})
    unknown = server.archive_question("q_x_0001")["confirm_token"]
    r = server.archive_question("q_x_0001", confirm_short=unknown)
    assert not r["ok"] and "HW1 (p1)" in r["error"] and api.writes() == []


def test_impact_attached_only_when_something_found(monkeypatch):
    retire = ("POST", "/v1/questions/q_x_0001/retire")
    routed(monkeypatch, {("POST", IMPACT): AFFECTED, retire: OK})
    r = server.archive_question("q_x_0001")
    assert r["ok"] and r["impact"]["affected"][0]["name"] == "HW2" and "impact_unknown" not in r
    assert "confirm_token" not in r
    routed(monkeypatch, {("POST", IMPACT): EMPTY_IMPACT, retire: OK})
    r = server.archive_question("q_x_0001", confirm_short="anything")  # nothing blocks
    assert r["ok"] and "impact" not in r and "impact_unknown" not in r
    # nothing attached to a failed write
    routed(monkeypatch, {("POST", IMPACT): AFFECTED, retire: {"ok": False, "error": "409"}})
    assert "impact" not in server.archive_question("q_x_0001")


def test_archive_scenario_draft_runs_impact_and_sends_retire(monkeypatch):
    api = routed(monkeypatch, {("POST", IMPACT): EMPTY_IMPACT,
                               ("POST", "/v1/scenarios/retire"): OK})
    assert server.archive_scenario("sm_x_01")["ok"]
    assert [(m, p, b) for m, p, b in api.calls] == [
        ("POST", IMPACT, {"remove_scenarios": ["sm_x_01"]}),
        ("POST", "/v1/scenarios/retire", {"scenario_id": "sm_x_01"}),
    ]


def test_unconfigured_route_fails_the_test(monkeypatch):
    routed(monkeypatch)
    with pytest.raises(AssertionError, match="unconfigured POST /v1/problems/impact"):
        server.archive_question("q_x_0001")
    fake(monkeypatch, "approved")
    with pytest.raises(AssertionError, match="unconfigured POST /v1/problems/impact"):
        server.archive_question("q_x_0001")


def scen_rows(*rows):
    return {("GET", "/v1/scenarios"): {"ok": True, "mine": list(rows), "approved": []}}


def test_delete_scenario_only_a_never_approved_draft(monkeypatch):
    api = routed(monkeypatch, {**scen_rows(
        {"scenario_id": "sm_x_01", "status": "draft", "ever_approved": False}),
        ("DELETE", "/v1/scenarios/sm_x_01"): OK})
    assert server.delete_scenario_draft("sm_x_01")["ok"]
    assert api.writes() == [("DELETE", "/v1/scenarios/sm_x_01", {})]
    for row in ({"status": "draft", "ever_approved": True}, {"status": "approved"},
                {"status": "retired"}):
        api = routed(monkeypatch, scen_rows({"scenario_id": "sm_x_01", **row}))
        r = server.delete_scenario_draft("sm_x_01")
        assert not r["ok"] and api.writes() == []
    api = routed(monkeypatch, scen_rows())
    assert "no such scenario" in server.delete_scenario_draft("sm_x_01")["error"]
    assert not server.delete_scenario_draft("s/../x")["ok"]


def test_grow_and_restore_scenario_paths(monkeypatch):
    api = routed(monkeypatch, {("POST", "/v1/scenarios/sm_x_01/grow"): OK,
                               ("POST", "/v1/scenarios/sm_x_01/restore"): OK})
    assert server.grow_scenario("sm_x_01", 12)["ok"]
    assert server.restore_scenario("sm_x_01")["ok"]
    assert api.calls == [
        ("POST", "/v1/scenarios/sm_x_01/grow", {"total": 12}),
        ("POST", "/v1/scenarios/sm_x_01/restore", None),
    ]
    refused = {"ok": False, "http_status": 409, "error": "not approved"}
    routed(monkeypatch, {("POST", "/v1/scenarios/sm_x_01/grow"): refused})
    assert server.grow_scenario("sm_x_01", 12) == refused  # wwApi's refusal passes through
    assert not server.grow_scenario("../x", 12)["ok"]


def test_tag_live_refuses_own_unapproved_scenario(monkeypatch):
    row = {"scenario_id": "sm_x_01", "status": "draft", "sub_method": "single_mean",
           "method_type": "ht"}
    api = routed(monkeypatch, scen_rows(row))
    r = server.tag_live("t", scenario_id="sm_x_01")
    assert not r["ok"] and "approve" in r["error"] and api.writes() == []
    assert len(api.sent("GET", "/v1/scenarios")) == 1
    api = routed(monkeypatch, {**scen_rows({**row, "status": "approved"}),
                               ("POST", "/v1/tags"): OK})
    assert server.tag_live("t", scenario_id="sm_x_01")["ok"]
    assert api.writes() == [("POST", "/v1/tags", {
        "tag": "t", "method_type": "ht", "sub_method": "single_mean", "scenario_id": "sm_x_01"})]
    assert len(api.sent("GET", "/v1/scenarios")) == 1


def test_untag_live_sends_no_impact_check(monkeypatch):
    row = {"scenario_id": "sm_x_01", "status": "draft", "sub_method": "single_mean",
           "method_type": "ht"}
    api = routed(monkeypatch, {**scen_rows(row), ("DELETE", "/v1/tags"): OK})
    assert server.untag_live("t", scenario_id="sm_x_01")["ok"]
    assert api.sent("POST", IMPACT) == [] and [c[0] for c in api.writes()] == ["DELETE"]
