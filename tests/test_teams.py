"""Admins, leaving, deleting a team or an account, unsharing, archived tasks, chat pages, and the server's health and
logs. Uses the server, gateways and fakes of test_flow.py."""

import asyncio
import json
import logging

import sqlalchemy as sa
from test_flow import (  # noqa: F401 (world: the fixture)
    JIRA, JIRA_SITE, jira_task, rows, run, server, server_client, team_of_two, world)


async def departures_done(*laptops) -> None:
    """Let the laptops load their team, and finish removing members who left from the team key."""
    for laptop in laptops:
        await laptop.call("GET", "/api/state")
        await asyncio.gather(*laptop.gw.background)


def test_admins_decide_who_is_removed_and_who_is_admin(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        team = await ana.call("GET", "/local/team")
        assert team["admin"] and [m["admin"] for m in team["members"]] == [True, False]

        # Ben is not an admin: he cannot remove Ana or make himself admin.
        await ben.call("POST", "/local/remove", {"user": "acc-ana"}, expect=403)
        await ben.call("POST", "/local/admins", {"user": "acc-ben", "admin": True}, expect=403)
        # The only admin cannot give the role up.
        await ana.call("POST", "/local/admins", {"user": "acc-ana", "admin": False}, expect=409)

        await ana.call("POST", "/local/admins", {"user": "acc-ben", "admin": True})
        assert (await ben.call("GET", "/local/team"))["admin"]
        await ana.call("POST", "/local/admins", {"user": "acc-ana", "admin": False})
        r = await ben.call("POST", "/local/remove", {"user": "acc-ana"})
        assert r["keyVersion"] == 2

    run(scenario())


def test_leaving_ends_sharing_and_a_teammate_makes_the_new_key(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        await ana.call("POST", "/local/leave", {}, expect=409)  # the only admin must name another first
        task = await jira_task(ana, tid)
        await ana.call("POST", f"/api/tasks/{task}/join")
        await ben.call("POST", "/api/jira", {"token": "tok-ben"})
        await ben.call("POST", "/api/sessions/link", {"id": "s-ben", "key": "PAY-1", "name": "PAY-1-ben"})
        await ben.call("POST", "/api/sessions/s-ben/context", {"generation": 1, "offset": 0, "end": 10, "format": 3,
                                                               "data": json.dumps({"role": "developer", "text": "x"})})
        await ben.call("POST", f"/api/tasks/{task}/chat", {"text": "my last words"})

        await ben.call("POST", "/local/leave", {})
        assert (await ben.call("GET", "/api/state"))["team"] is None
        assert ben.gw.keychain.get(f"team:{tid}") is None  # his laptop dropped the team's keys
        assert await rows(sa.select(server.db.context_chunks)) == []
        state = await ana.call("GET", "/api/state")
        t = state["tasks"][0]
        assert t["members"] == ["acc-ana"] and t["agents"] == []
        assert [e["text"] for e in t["chat"]["entries"]] == ["my last words"]  # messages stay

        # Ana's gateway noticed that Ben left and made a new team key without his device.
        await departures_done(ana)
        team = await ana.call("GET", "/local/team")
        assert team["keyVersion"] == 2 and [m["id"] for m in team["members"]] == ["acc-ana"]
        # The only member cannot leave: she deletes the team instead.
        await ana.call("POST", "/local/leave", {}, expect=409)

    run(scenario())


def test_an_admin_deletes_the_team(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        await jira_task(ana, tid)
        await ana.call("POST", "/api/sessions", {"id": "s1", "name": "agent"})
        await ana.call("POST", "/api/sessions/s1/context", {"generation": 1, "offset": 0, "end": 5, "format": 3,
                                                            "data": "x"})
        await ben.call("POST", "/local/team/delete", {}, expect=403)
        await ana.call("POST", "/local/team/delete", {})
        db = server.db
        for table in (db.teams, db.tasks, db.sessions, db.context_chunks, db.team_devices, db.team_members):
            assert await rows(sa.select(table)) == [], table.name
        for laptop in (ana, ben):
            assert (await laptop.call("GET", "/api/state"))["team"] is None

    run(scenario())


def test_deleting_an_account(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        task = await jira_task(ana, tid)
        await ben.call("POST", f"/api/tasks/{task}/join")
        await ben.call("POST", f"/api/tasks/{task}/chat", {"text": "hello"})
        await ben.call("POST", "/api/sessions", {"id": "s-ben", "name": "agent"})
        await ana.call("POST", "/local/account/delete", {}, expect=409)  # the only admin of a team with others

        await ben.call("POST", "/local/account/delete", {})
        assert not (await ben.call("GET", "/local/status"))["signedIn"]
        db = server.db
        assert await rows(sa.select(db.sessions)) == []
        assert [d["revoked_at"] is not None for d in await rows(sa.select(db.devices).where(
            db.devices.c.user_id == "acc-ben"))] == [True]
        ben_row = (await rows(sa.select(db.team_members).where(db.team_members.c.user_id == "acc-ben")))[0]
        assert (ben_row["member"], ben_row["profile"]) == (False, None)
        assert (await rows(sa.select(db.users.c.email_hash).where(db.users.c.id == "acc-ben"))) == [
            {"email_hash": None}]

        await departures_done(ana)
        state = await ana.call("GET", "/api/state")
        assert [e["text"] for e in state["tasks"][0]["chat"]["entries"]] == ["hello"]
        assert (await ana.call("GET", "/local/team"))["keyVersion"] == 2

        # Ana, now alone, deletes her account: her team is deleted with it.
        await ana.call("POST", "/local/account/delete", {})
        assert await rows(sa.select(db.teams)) == []

    run(scenario())


def test_unsharing_deletes_the_context(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        task = await jira_task(ana, tid)
        await ana.call("POST", "/api/sessions/link", {"id": "s1", "key": "PAY-1", "name": "PAY-1-refunds"})
        await ana.call("POST", "/api/sessions/s1/context", {"generation": 1, "offset": 0, "end": 5, "format": 3,
                                                            "data": "x"})
        await ana.call("POST", "/api/sessions/s1/unshare")
        assert await rows(sa.select(server.db.context_chunks)) == []
        state = await ben.call("GET", "/api/state")
        assert state["sessions"]["s1"]["context"] is None and not state["sessions"]["s1"]["shared"]
        assert next(t for t in state["tasks"] if t["id"] == task)["agents"] == []

    run(scenario())


def test_tasks_of_tickets_that_left_the_query_are_archived(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        await jira_task(ana, tid)
        await ben.call("POST", "/api/jira", {"token": "tok-ben"})
        JIRA.add("PAY-2", summary="Payouts")
        JIRA.add("PAY-3", summary="Invoices")

        async def check(laptop):  # the laptop's next check of the whole query
            laptop.gw.jira_checked.clear()
            await laptop.mod.poll_jira(tid)
            assert not laptop.gw.jira_errors, laptop.gw.jira_errors

        async def archived():
            return {t["jira"]["key"] for t in (await ana.call("GET", "/api/state"))["tasks"] if t["archived"]}

        await check(ana)
        assert await archived() == set()

        # Ben may not see PAY-2: Jira says "not found" to him, as for a deleted ticket. He archives nothing.
        JIRA.hidden["PAY-2"] = {"acc-ben"}
        await check(ben)
        assert await archived() == set()

        # PAY-3 no longer matches the query: Ben can open it, so he can tell. Archived; its chat stays.
        JIRA.outside.add("PAY-3")
        await check(ben)
        assert await archived() == {"PAY-3"}
        assert "PAY-3" not in "".join(await ana.mod.my_open_tickets())

        # PAY-2 is deleted: Ben never found it, so he still archives nothing; Ana found it before, so she does.
        gone = JIRA.issues.pop("PAY-2")
        await check(ben)
        assert await archived() == {"PAY-3"}
        await check(ana)
        assert await archived() == {"PAY-2", "PAY-3"}

        # Both match again: restored by whoever sees them.
        JIRA.issues["PAY-2"] = gone
        JIRA.outside.discard("PAY-3")
        await check(ana)
        assert await archived() == set()

        # A query that depends on who runs it gives each member other results: nothing is archived with it.
        task = next(t for t in (await ana.call("GET", "/api/state"))["tasks"] if t["jira"]["key"] == "PAY-3")
        raw = next(t for t in ana.gw.states[tid]["tasks"].values() if t["id"] == task["id"])
        JIRA.outside.add("PAY-3")
        assert await ana.mod.gone_tickets(tid, {"site": JIRA_SITE, "jql": "assignee = currentUser()"},
                                          {task["id"]: raw}) == []
        assert await ana.mod.gone_tickets(tid, {"site": JIRA_SITE, "jql": "project = PAY"}, {task["id"]: raw}) == [
            task["id"]]

    run(scenario())


def test_chat_comes_in_pages(world):
    async def scenario():
        ana, ben, tid = await team_of_two(world)
        task = await jira_task(ana, tid)
        for laptop in (ana, ben):
            await laptop.call("POST", f"/api/tasks/{task}/join")
        page = ana.mod.CHAT_PAGE
        for i in range(page + 10):
            await ana.call("POST", f"/api/tasks/{task}/chat", {"text": f"m{i}"})
        chat = (await ben.call("GET", "/api/state"))["tasks"][0]["chat"]
        assert (len(chat["entries"]), chat["offset"], chat["total"], chat["unread"]) == (page, 10, page + 10, page + 10)
        assert chat["entries"][0]["text"] == "m10"
        older = await ben.call("GET", f"/api/tasks/{task}/chat", params={"before": chat["offset"]})
        assert (older["offset"], [e["text"] for e in older["entries"]]) == (0, [f"m{i}" for i in range(10)])
        await ben.call("POST", f"/api/tasks/{task}/chat/read")
        assert (await ben.call("GET", "/api/state"))["tasks"][0]["chat"]["unread"] == 0

    run(scenario())


def test_health_and_json_logs(world):
    async def scenario():
        async with server_client() as s:
            r = await s.get("/health")
            assert r.status_code == 200 and r.json() == {"status": "ok", "database": True}

    run(scenario())
    record = logging.LogRecord("collab", logging.INFO, __file__, 1, "request", None, None)
    record.fields = {"path": "/health", "status": 200}
    line = json.loads(server.logs.JsonFormatter().format(record))
    assert (line["message"], line["path"], line["status"], line["level"]) == ("request", "/health", 200, "info")
