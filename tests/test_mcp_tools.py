import mcp_server
import pytest

STATES = ({"id": "u1", "name": "Ana"}, [{"tasks": [
    {"id": "40148eec96935aee", "jira": {"key": "PROJ-1"}},
    {"id": "8d9e45148c4a96c3", "jira": {"key": "PROJ-2"}},
]}])


@pytest.fixture
def calls(monkeypatch):
    sent = []
    monkeypatch.setattr(mcp_server, "states", lambda: STATES)
    monkeypatch.setattr(mcp_server, "api", lambda method, route, body=None, timeout=None: sent.append(route) or {})
    return sent


@pytest.mark.parametrize("given", ["PROJ-1", "proj-1", " PROJ-1 ", "40148eec96935aee"])
def test_a_task_is_given_by_its_jira_key_or_id(calls, given):
    mcp_server.call_tool("send_message", {"task_id": given, "text": "hi"})
    assert calls == ["/api/tasks/40148eec96935aee/chat"]


def test_an_unknown_jira_key_is_refused(calls):
    with pytest.raises(mcp_server.ToolError, match="no task for the Jira ticket PROJ-9"):
        mcp_server.call_tool("send_message", {"task_id": "PROJ-9", "text": "hi"})
    assert calls == []


def test_a_message_from_a_conversation_not_shared_tells_the_developer_what_to_do(monkeypatch):
    def refuse(method, route, body=None, timeout=None):
        raise mcp_server.ToolError("conversation 8b101ed2 is not registered")

    monkeypatch.setattr(mcp_server, "states", lambda: STATES)
    monkeypatch.setattr(mcp_server, "api", refuse)
    with pytest.raises(mcp_server.ToolError, match="not shared to any task.*set_task.*collab UI"):
        mcp_server.call_tool("send_message", {"task_id": "PROJ-1", "text": "hi"})


def test_lite_mode_has_no_jira_tools(monkeypatch):
    import local

    monkeypatch.setattr(local, "lite", lambda: True)
    names = {t["name"] for t in mcp_server.tools()}
    assert "set_task" in names and not names & {"share_file", "read_shared_file"}
    with pytest.raises(mcp_server.ToolError, match="unknown tool"):
        mcp_server.call_tool("share_file", {"task_id": "t1", "path": "a"})
    sent = []
    monkeypatch.setattr(mcp_server, "api", lambda method, route, body=None, timeout=None: sent.append(body) or {})
    mcp_server.call_tool("set_task", {"task": "Refund flow"})
    assert sent[0]["task"] == "Refund flow"


def test_lite_tools_read_all_tasks_with_one_call(monkeypatch):
    import local

    state = {"me": {"id": "u1", "name": "Ana"}, "team": None, "users": {"u1": {"name": "Ana"}}, "warnings": [],
             "sessions": {"s1": {"name": "builder", "owner": "u1", "live": True}},
             "tasks": [{"id": "t1", "name": "Refund flow", "description": "", "members": ["u1"], "agents": ["s1"],
                        "files": {}, "jira": None},
                       {"id": "t2", "name": "Invoices", "description": "", "members": ["u2"], "agents": [], "files": {},
                        "jira": None}]}
    routes = []

    def call(method, route, body=None, timeout=None):
        routes.append(route)
        if route == "/api/state":
            return state
        if route.endswith("/live"):
            return {"id": "s1"}
        raise AssertionError(route)

    monkeypatch.setattr(local, "lite", lambda: True)
    monkeypatch.setattr(local, "call", call)
    tasks = mcp_server.call_tool("get_tasks", {})
    assert [t["name"] for t in tasks] == ["Refund flow"] and tasks[0]["agents"][0]["owner"] == "Ana"
    assert [r for r in routes if not r.endswith("/live")] == ["/api/state"]

    def signed_out(method, route, body=None, timeout=None):
        raise local.GatewayError("not signed in", 401)

    monkeypatch.setattr(local, "call", signed_out)
    with pytest.raises(mcp_server.ToolError, match="not signed in to collab"):
        mcp_server.states()


def test_with_jira_set_task_takes_the_ticket_key(monkeypatch):
    import local

    monkeypatch.setattr(local, "lite", lambda: False)
    monkeypatch.setattr(mcp_server, "branch", lambda: None)
    sent = []
    monkeypatch.setattr(mcp_server, "api", lambda method, route, body=None, timeout=None: sent.append(body) or {})
    mcp_server.call_tool("set_task", {"task": "proj-1"})
    assert sent[0]["key"] == "proj-1" and sent[0]["name"] == "PROJ-1"
