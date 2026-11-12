"""What the question tools actually send. A fake client stands in for wwApi:
these check the payload wwMcp composes, not wwApi's behaviour (the smoke test
covers that)."""

import pytest

from wwmcp import server


class FakeApi:
    def __init__(self, row):
        self.row, self.sent = row, []

    def get(self, path, **params):
        return {"ok": True, "questions": [self.row]}

    def patch(self, path, json=None, **kw):
        self.sent.append(("PATCH", path, json))
        return {"ok": True}

    def post(self, path, json=None, **kw):
        self.sent.append(("POST", path, json))
        return {"ok": True}

    def delete(self, path, **params):
        self.sent.append(("DELETE", path, params))
        return {"ok": True}


def fake(monkeypatch, status="draft", fmt="true_false", **row):
    api = FakeApi({"question_id": "q_x_0001", "status": status, "format": fmt, **row})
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
    api = fake(monkeypatch, "approved")
    assert server.archive_question("q_x_0001")["ok"]
    assert server.restore_question("q_x_0001")["ok"]
    assert [(m, p) for m, p, _ in api.sent] == [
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
    assert {"archive_question", "delete_question_draft"} <= set(server.CONFIRMED_TOOLS)
    assert "restore_question" not in server.CONFIRMED_TOOLS
