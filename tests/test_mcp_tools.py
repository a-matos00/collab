"""The MCP tools of a conversation: tasks given by Jira key, and the error of a chat message from a conversation that
is not shared."""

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
    with pytest.raises(mcp_server.ToolError, match="not shared to any task.*set_ticket.*collab UI"):
        mcp_server.call_tool("send_message", {"task_id": "PROJ-1", "text": "hi"})


def test_lite_mode_has_no_jira_tools(monkeypatch):
    import local

    monkeypatch.setattr(local, "lite", lambda: True)
    names = {t["name"] for t in mcp_server.tools()}
    assert "set_task" in names and not names & {"set_ticket", "share_file", "read_shared_file"}
    with pytest.raises(mcp_server.ToolError, match="unknown tool"):
        mcp_server.call_tool("set_ticket", {"key": "PROJ-1"})
    sent = []
    monkeypatch.setattr(mcp_server, "api", lambda method, route, body=None, timeout=None: sent.append(body) or {})
    mcp_server.call_tool("set_task", {"task": "Refund flow"})
    assert sent[0]["task"] == "Refund flow"
