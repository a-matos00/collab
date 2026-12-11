import os
import re
import shutil
import socket
import subprocess
import sys
import time
import urllib.parse
import webbrowser
from pathlib import Path

MARKETPLACE = "collab"
PLUGIN = f"collab@{MARKETPLACE}"
MARKETPLACE_DIR = Path(__file__).parent / "marketplace"
PLUGIN_DIR = MARKETPLACE_DIR / "plugins" / "collab"
LOGIN_WAIT_SECONDS = 600
LOGIN_POLL_SECONDS = 1

COMMANDS = {"setup", "login", "logout", "status", "ui", "team", "invite", "join", "remove", "admin", "leave",
            "account", "name", "task"}
TEAM_COMMANDS = {"team", "invite", "remove", "admin", "leave"}
SERVER_COMMANDS = {"server"}


def claude(*args: str, stdin: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
    # without input, claude gets none: it must not swallow what the developer types for collab's next question
    return subprocess.run(["claude", *args], input=stdin, stdin=None if stdin is not None else subprocess.DEVNULL,
                          text=True, capture_output=True, check=check)


def plugin_installed() -> bool:
    return claude("plugin", "details", PLUGIN, check=False).returncode == 0


def plugin_version() -> str:
    import json
    return json.loads((PLUGIN_DIR / ".claude-plugin" / "plugin.json").read_text())["version"]


def install_plugin() -> None:
    claude("plugin", "marketplace", "add", str(MARKETPLACE_DIR))
    claude("plugin", "marketplace", "update", MARKETPLACE)
    if plugin_installed():
        claude("plugin", "update", PLUGIN, check=False)
    else:
        claude("plugin", "install", PLUGIN)


def refresh_plugin() -> None:
    """After collab was upgraded, Claude Code still has the old plugin: update it (and restart the gateway) quietly,
    so upgrading never needs a setup step."""
    import local
    details = claude("plugin", "details", PLUGIN, check=False)
    first = details.stdout.splitlines()[0] if details.returncode == 0 and details.stdout else ""
    if not first or first.split()[-1] == plugin_version():
        return
    try:
        install_plugin()
        local.stop()
    except (subprocess.CalledProcessError, local.GatewayError):
        return
    done(f"collab updated to {plugin_version()}")


COLOR = sys.stdout.isatty() and not os.environ.get("NO_COLOR")
shown_steps = 0


def styled(text: str, code: str) -> str:
    return f"\033[{code}m{text}\033[0m" if COLOR else text


def step(title: str, detail: str = "") -> None:
    global shown_steps
    shown_steps += 1
    print(f"\n{styled(f'{shown_steps}  {title}', '1')}" + (f"  {styled(detail, '2')}" if detail else ""))


def done(text: str) -> None:
    print(f"   {styled('✓', '32')} {text}")


def note(text: str) -> None:
    print(f"   {styled(text, '2')}")


def problem(text: str) -> None:
    print(f"   {styled('✗', '31')} {text}")


def ask(prompt: str, default: str | None = None, required: bool = True, secret: bool = False) -> str:
    label = f"   {prompt}{styled(f' [{default}]', '2') if default else ''} {styled('›', '2')} "
    while True:
        value = (masked_input(label) if secret else input(label)).strip() or (default or "")
        if value or not required:
            return value


def masked_input(label: str) -> str:
    sys.stdout.write(label)
    sys.stdout.flush()
    chars: list[str] = []
    if os.name == "nt":
        import msvcrt
        read = msvcrt.getwch
        restore = None
    else:
        import termios
        import tty
        fd = sys.stdin.fileno()
        saved = termios.tcgetattr(fd)
        tty.setraw(fd)
        read = lambda: sys.stdin.read(1)
        restore = lambda: termios.tcsetattr(fd, termios.TCSADRAIN, saved)
    try:
        while True:
            ch = read()
            if ch in ("\r", "\n"):
                break
            if ch == "\x03":
                raise KeyboardInterrupt
            if ch in ("\x7f", "\x08"):
                if chars:
                    chars.pop()
                    sys.stdout.write("\b \b")
            elif ch.isprintable():
                chars.append(ch)
                sys.stdout.write("*")
            sys.stdout.flush()
    finally:
        if restore:
            restore()
        sys.stdout.write("\r\n")
        sys.stdout.flush()
    return "".join(chars)


def option(args: list[str], flag: str) -> str | None:
    if flag in args:
        i = args.index(flag)
        if i + 1 < len(args):
            value = args[i + 1]
            del args[i:i + 2]
            return value
        sys.exit(f"{flag} needs a value")
    return None


def call(method: str, route: str, body=None, timeout: float = 60) -> dict:
    import local
    try:
        return local.call(method, route, body, timeout=timeout)
    except local.GatewayError as e:
        sys.exit(f"collab: {e}")


def setup(args: list[str], sign_in: bool = True) -> None:
    import local
    server = (option(args, "--server") or ask("Collab server address", local.server_address())).rstrip("/")
    server, pin = local.split_pin(server)
    if not local.secure_url(server):
        sys.exit(f"collab: the server address must start with https:// (http only for localhost): {server}")
    try:
        cert = local.pinned_certificate(server, pin) if pin else None
        mode = local.server_mode(server, local.context_for(cert))
    except local.GatewayError as e:
        sys.exit(f"collab: {e}")
    if lite_only and mode != "lite":
        sys.exit(f"collab-lite: {server} is a full collab server (Atlassian and Jira); use collab for it")
    note("Installing the collab plugin in Claude Code…")
    try:
        install_plugin()
    except subprocess.CalledProcessError as e:
        sys.exit(f"collab: `{' '.join(e.cmd)}` failed:\n{(e.stderr or e.stdout).strip()}")
    try:
        local.set_server(server, mode, pin, cert)
        local.stop()
    except local.GatewayError as e:
        sys.exit(f"collab: {e}")
    done(f"Server {server}" + ("  " + styled("lite mode", "2") if mode == "lite" else ""))
    if sign_in:
        login()


def login(as_step: bool = False) -> None:
    import local
    if local.lite():
        register(as_step)
        return
    status = call("GET", "/local/status")
    if status["signedIn"]:
        done(f"Signed in to collab as {status['user']['name']}  "
                 f"{styled('Atlassian account ' + status['user']['email'], '2')}")
        return
    if as_step:
        step("Sign in", "with your Atlassian account")
    start = call("POST", "/local/login")
    note("Opening Atlassian in your browser. If it does not open, visit:")
    note(start["url"])
    webbrowser.open(start["url"])
    deadline = time.monotonic() + LOGIN_WAIT_SECONDS
    while time.monotonic() < deadline:
        time.sleep(LOGIN_POLL_SECONDS)
        status = call("GET", "/local/status")
        if status["signedIn"]:
            done(f"Signed in to collab as {status['user']['name']}  "
                 f"{styled('Atlassian account ' + status['user']['email'], '2')}")
            return
        if (status.get("login") or {}).get("state") == "failed":
            sys.exit(f"collab: sign-in failed: {status['login']['error']}")
    import local
    sys.exit(f"collab: sign-in timed out; run {local.CLI} login again")


def default_name() -> str | None:
    """A name to suggest: git's user.name, else the full name of this computer's account."""
    try:
        name = subprocess.run(["git", "config", "--global", "user.name"], capture_output=True, text=True,
                              check=False).stdout.strip()
    except OSError:
        name = ""
    if not name:
        try:
            import pwd
            name = pwd.getpwuid(os.getuid()).pw_gecos.split(",")[0].strip()
        except (ImportError, KeyError):
            name = ""
    return name or None


def register(as_step: bool = False) -> None:
    status = call("GET", "/local/status")
    if status["signedIn"]:
        done(f"Signed in to collab as {status['user']['name']}")
        return
    if not interactive():
        import local
        sys.exit(f"collab: run {local.CLI} login in a terminal to sign in")
    if as_step:
        step("Sign in", "with the name your teammates see")
    name = ask("Your name, as teammates see it", default=default_name())
    user = call("POST", "/local/register", {"name": name})["user"]
    done(f"Signed in to collab as {user['name']}")


INVITE_PREFIX = "collab-invite:"
UNRECOVERABLE = "If every member loses their keys (all their laptops), the team's data cannot be recovered."
UNRECOVERABLE_TASK = "If every member loses their keys (all their laptops), the task's data cannot be recovered."


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def invite_server(link: str) -> str:
    """The server address in an invite link, with the pin of its certificate when it has one."""
    import local
    if short := local.short_invite(link):
        return short[0]
    target, _, query = link.removeprefix(INVITE_PREFIX).partition("#")[0].partition("?")
    return target.rpartition("/")[0] + (f"?{query}" if query else "")


# lite: the task this run just created or joined; the Claude Code conversation it starts is linked to it at once
started_task: str | None = None


def join(link: str) -> None:
    global started_task
    import local
    t = call("POST", "/local/join", {"link": link.strip()}, timeout=120)
    done(f"Joined {'task' if local.lite() else 'team'} {t['name']}")
    note(UNRECOVERABLE_TASK if local.lite() else UNRECOVERABLE)
    if local.lite() and t.get("task"):
        started_task = t["task"]
        open_task_page(t["task"])


def new_task(name: str) -> None:
    global started_task
    t = call("POST", "/api/tasks", {"name": name.strip()})
    done(f"Created task {t['name']}")
    started_task = t["id"]
    show_invite(t["id"])
    open_task_page(t["id"])


def open_task_page(task: str) -> None:
    """Opens the task in the browser once: it is where the task's chat and Ask AI are, and from then on the task links
    Claude Code shows open in this browser directly."""
    import local
    if not interactive():
        return
    try:
        base = local.ensure()
        if webbrowser.open(f"{base}/open?k={local.local_token()}&task={urllib.parse.quote(task)}"):
            note("Opened the task in your browser: its chat and Ask AI are there")
    except (local.GatewayError, webbrowser.Error):
        pass


def show_invite(task: str) -> None:
    """A fresh invite link for the task, printed to send to one teammate."""
    import local
    link = call("POST", "/local/invites", {"task": task, "for": ""})["link"]
    print(f"\n   Send this to a teammate {styled('(one person, within 24 hours)', '2')}:\n\n   {styled(link, '1')}\n")
    note(f"For each more teammate: {local.CLI} invite")


def my_tasks() -> list[dict]:
    import local
    me = call("GET", "/local/status")["user"]["id"]
    return [t for t in call("GET", "/api/state")["tasks"] if me in t["members"] and not t.get("archived")]


def task_here() -> str:
    """Lite: the task of this folder, else the only task, else the one picked from a list."""
    import local
    linked = call("GET", f"/local/folder?path={urllib.parse.quote(str(Path.cwd()))}")
    if linked.get("task"):
        return linked["task"]
    tasks = my_tasks()
    if not tasks:
        sys.exit(f"collab: you are in no task yet; run {local.CLI} in your project folder to create one")
    if len(tasks) == 1:
        return tasks[0]["id"]
    if not interactive():
        sys.exit("collab: run this in a terminal in the task's project folder")
    for i, t in enumerate(tasks, 1):
        print(f"   {styled(str(i), '1')}  {t['name']}")
    while True:
        answer = ask("Which task (number)")
        if answer.isdigit() and 1 <= int(answer) <= len(tasks):
            return tasks[int(answer) - 1]["id"]


def is_project(folder: Path) -> bool:
    """A folder to link to a task: anything but the home folder or the file system's root."""
    return folder.resolve() not in (Path.home().resolve(), Path("/"))


def choose_folder_task(folder: Path) -> None:
    """Lite: the first run in a project folder asks once which task its conversations belong to, and remembers it;
    from then on any Claude Code conversation there, also a plain `claude`, is linked to that task."""
    global started_task
    import local
    if started_task:
        call("POST", "/local/folder", {"path": str(folder), "task": started_task})
        return
    if call("GET", f"/local/folder?path={urllib.parse.quote(str(folder))}")["known"] or not interactive():
        return
    tasks = my_tasks()
    step("Project", f"which task is {folder.name} for?  asked once for this folder")
    for i, t in enumerate(tasks, 1):
        print(f"   {styled(str(i), '1')}  {t['name']}")
    hint = "a number, " if tasks else ""
    answer = ask(f"Type {hint}a name for a new task, or p to keep this folder private",
                 default="1" if len(tasks) == 1 else None)
    if answer.lower() == "p":
        call("POST", "/local/folder", {"path": str(folder), "task": None})
        done("This folder stays private; nothing of its conversations is shared")
    elif answer.isdigit() and 1 <= int(answer) <= len(tasks):
        started_task = tasks[int(answer) - 1]["id"]
        call("POST", "/local/folder", {"path": str(folder), "task": started_task})
        done(f"{folder.name} is linked to {tasks[int(answer) - 1]['name']}")
    else:
        new_task(answer)
        call("POST", "/local/folder", {"path": str(folder), "task": started_task})


def github_ready() -> str | None:
    """The developer's GitHub login, signing in to gh first when it is installed but signed out. None without gh."""
    import github
    if not github.installed():
        note("To share code on GitHub, install its gh tool (https://cli.github.com) and run this again")
        return None
    user = github.login()
    if not user and interactive():
        if ask("Sign in to GitHub to share code? [Y/n]", required=False).lower() in ("", "y", "yes"):
            subprocess.run(["gh", "auth", "login", "--web", "--git-protocol", "https"])
            subprocess.run(["gh", "auth", "setup-git"], capture_output=True)
            user = github.login()
    if user:
        call("POST", "/local/github", {"login": user})
    return user


def share_code(folder: Path, task: str) -> Path:
    """Lite, when a folder was just linked to a task: its code goes to a private GitHub repository the task's members
    can use. The creator's folder gets one (made and pushed for them); a teammate gets access and a clone. Returns the
    folder Claude should start in."""
    import github
    mine = github.repo_of(folder)
    shared = call("GET", f"/local/repo?task={urllib.parse.quote(task)}").get("repo")
    if mine:
        if not shared and github.login():
            call("POST", "/local/repo", {"task": task, "repo": mine})
            done(f"Teammates who join get access to github.com/{mine}")
        return folder
    if shared:
        step("Code", f"the task's code is on github.com/{shared}")
        if not github_ready():
            return folder
        note("Waiting for access to the repository…")
        if not github.wait_for_access(shared):
            note(f"No access yet: it is given when the task's creator has collab running. Run {local_cli()} here "
                 "again then.")
            return folder
        target = folder if not any(folder.iterdir()) else folder / github.repo_name(shared.split("/")[-1])
        if target.exists() and any(target.iterdir()):
            note(f"{target} is not empty; clone github.com/{shared} yourself")
            return folder
        github.clone(shared, target)
        done(f"Cloned github.com/{shared} into {target}")
        call("POST", "/local/folder", {"path": str(target), "task": task})
        return target
    if not interactive():
        return folder
    step("Code", "teammates see your code once it is on GitHub")
    if ask("Put this folder in a private GitHub repository and push it? [Y/n]", required=False).lower() not in (
            "", "y", "yes"):
        note("Not shared; your conversation still is")
        return folder
    if not github_ready():
        return folder
    try:
        repo = github.create(folder, folder.name)
    except (RuntimeError, OSError, subprocess.TimeoutExpired) as e:
        problem(f"Could not create the repository: {e}")
        return folder
    call("POST", "/local/repo", {"task": task, "repo": repo})
    done(f"Created github.com/{repo} (private) and pushed; your new commits are pushed as you work")
    note("Teammates get access when they join")
    return folder


def local_cli() -> str:
    import local
    return local.CLI


def prepare(given: str | None = None) -> None:
    """Set up collab, sign in and join, asking in the terminal for what is missing. given: an invite link to set up
    and join with, or (lite) the server's address, as the one-line install from the server's page passes them."""
    import local
    invite = given if given and local.is_invite(given) else None
    server = (invite_server(invite) if invite else given) if given else None
    if not plugin_installed() or not local.server_url() or (
            server and local.split_pin(server)[0] != local.server_url()):
        if not interactive():
            sys.exit(f"collab: run {local.CLI} once in a terminal to set it up")
        print(styled("Setting up collab", "1") + styled("  · each question is asked once", "2"))
        step("Server")
        answer = server or ask("Invite link, or the collab server address")
        if not server and local.is_invite(answer):
            invite, answer = answer, invite_server(answer)
        setup(["--server", answer], sign_in=False)
    else:
        refresh_plugin()
    login(as_step=interactive())
    if invite:
        step("Task" if local.lite() else "Team")
        join(invite)
    elif local.lite():
        if interactive() and not my_tasks():
            step("Task", "what are you working on?")
            answer = ask("Name a task (e.g. Refund flow), or paste an invite link")
            if local.is_invite(answer):
                join(answer)
            else:
                new_task(answer)
    elif not call("GET", "/local/status")["teams"] and interactive():
        step("Team", "you are in no team yet")
        answer = ask("Invite link to join a team, or a name to create one")
        if local.is_invite(answer):
            join(answer)
        else:
            t = call("POST", "/local/teams", {"name": answer})
            done(f"Created team {t['name']}")
            note("Invite members with: collab invite EMAIL")
            note(UNRECOVERABLE)
    if interactive() and not local.lite():
        connect_jira()


PROJECT_KEY = re.compile(r"[A-Z][A-Z0-9_]+")


def project_query(answer: str) -> str:
    keys = [k.strip().upper() for k in answer.split(",") if k.strip()]
    if keys and all(PROJECT_KEY.fullmatch(k) for k in keys):
        return f"project = {keys[0]}" if len(keys) == 1 else f"project in ({', '.join(keys)})"
    return answer


def connect_jira() -> None:
    import local
    state = call("GET", "/api/state")
    jira = state.get("jira") or {}
    if not state.get("team") or (jira.get("connected") and jira.get("hasToken")):
        return
    step("Jira")
    connect = not jira.get("connected")
    site = jql = token = None
    while True:
        if connect and not site:
            site = ask("Enter your project's Jira site (e.g. project_name.atlassian.net)")
        if connect and not jql:
            jql = project_query(ask("Enter your Jira project key (e.g. PROJ; several: PROJ, WEB)"))
        if not token:
            token = ask("Enter your Jira API token", secret=True)
        try:
            local.call("POST", "/api/jira", {"site": site, "jql": jql, "token": token}, timeout=120)
        except local.GatewayError as e:
            text = str(e)
            if "/myself" in text or "another Atlassian account" in text or e.status in (401, 403):
                problem("Jira did not accept this API token. It must be a token of your own Atlassian account "
                        "(the one signed in to collab).")
                token = None
            elif "/search/jql" in text:
                problem(f"Jira refused the project: {text.split(': ', 1)[-1]}")
                jql = None
            elif "address" in text or "not reachable" in text:
                problem(f"This Jira site cannot be reached: {text}")
                site = None
            else:
                problem(text)
                token = None
            continue
        done("Jira connected" if connect else "Jira token saved")
        return


def show_status() -> None:
    s = call("GET", "/local/status")
    lite = s.get("mode") == "lite"
    print(f"server   {s['server']}{'  (lite mode)' if lite else ''}\nprofile  {s['profile']}\nUI       {s['uiUrl']}")
    email = (s.get("user") or {}).get("email")
    print(f"user     {s['user']['name']}{f' <{email}>' if email else ''}" if s["signedIn"] else "user     not signed in")
    for t in s["teams"]:
        if lite:
            print(f"task     {t['name']}")
        else:
            print(f"team     {t['name']} ({t['id']}){'  (active)' if t['id'] == s['activeTeam'] else ''}")


def show_team() -> None:
    t = call("GET", "/local/team")
    print(f"{t['name']} ({t['id']}), key version {t['keyVersion']}")
    for m in t["members"]:
        print(f"  {m.get('name', m['id'])} <{m.get('email', '')}>{'  admin' if m.get('admin') else ''}")
        for d in m["devices"]:
            mark = "this device" if d["thisDevice"] else ("" if d["trusted"] else "NOT CHECKED")
            print(f"    {d['label']:<24} {d['fingerprint']}  {d['id']}  {mark}")
    if t["untrusted"]:
        print(f"  {len(t['untrusted'])} device(s) failed the checks and are not used; removing anyone removes them too")
    for i in t["invites"]:
        print(f"  invite for {i['email']} by {i['by']}, expires {time.strftime('%Y-%m-%d %H:%M', time.localtime(i['expiresAt']))}")


def command(args: list[str]) -> None:
    import local
    name, rest = args[0], args[1:]
    if local.lite() and name == "invite" and not rest:
        show_invite(task_here())
        return
    if local.lite() and (name in TEAM_COMMANDS or (name == "team" and rest)):
        sys.exit("collab: this server runs in lite mode: invites, members and leaving are per task, in the UI "
                 f"({local.CLI} ui)")
    if name == "task":
        if not local.lite():
            sys.exit("collab: tasks come from the team's Jira tickets")
        if len(rest) < 2 or rest[0] != "new":
            sys.exit(f"collab: create a task with: {local.CLI} task new NAME")
        new_task(" ".join(rest[1:]))
        return
    if name == "name" and len(rest) == 1:
        if not local.lite():
            sys.exit("collab: your name comes from your Atlassian account")
        call("POST", "/local/name", {"name": rest[0]})
        done(f"Your name is now {rest[0]}")
        return
    if name == "setup":
        setup(rest)
    elif name == "login":
        login()
    elif name == "logout":
        call("POST", "/local/logout")
        print("Signed out. The keys stay in the OS keychain for the next sign-in on this laptop.")
    elif name == "status":
        show_status()
    elif name == "ui":
        import local
        task = option(rest, "--task") or ""
        base = local.ensure()
        url = f"{base}/open?k={local.local_token()}" + (f"&task={task}" if task else "")
        webbrowser.open(url)
        print(f"The collab UI is open in your browser ({base}).")
    elif name == "team" and rest[:1] == ["use"] and len(rest) == 2:
        call("POST", "/local/team", {"id": rest[1]})
        print(f"Active team: {rest[1]}")
    elif name == "team" and rest[:1] in (["show"], []):
        show_team()
    elif name == "invite" and len(rest) == 1:
        inv = call("POST", "/local/invites", {"email": rest[0]})
        done(f"Invite for {inv['email']}")
        note(f"Valid until {time.strftime('%Y-%m-%d %H:%M', time.localtime(inv['expiresAt']))}, usable once. Send it "
             "to them yourself; they paste it when they first run collab.")
        print(f"\n   {inv['link']}\n")
    elif name == "join" and len(rest) == 1:
        join(rest[0])
    elif name == "remove" and rest:
        device = option(rest, "--device")
        body = {"device": device} if device else {"user": member_by_email(rest[0])["id"]}
        r = call("POST", "/local/remove", body, timeout=120)
        print(f"Removed; the team key is now version {r['keyVersion']}.")
    elif name == "admin" and rest:
        member = member_by_email(rest[0])
        grant = "--remove" not in rest
        call("POST", "/local/admins", {"user": member["id"], "admin": grant})
        done(f"{member.get('name', member['id'])} is {'now' if grant else 'no longer'} an admin")
    elif name == "leave" and not rest:
        team = call("GET", "/local/team")
        if confirmed(f"Leave {team['name']}? You lose access now; to come back, a member must invite you again."):
            call("POST", "/local/leave", {"team": team["id"]})
            done(f"You left {team['name']}")
    elif name == "team" and rest == ["delete"]:
        team = call("GET", "/local/team")
        if confirmed(f"Delete {team['name']} and everything in it, for every member? This cannot be undone."):
            call("POST", "/local/team/delete", {"team": team["id"]})
            done(f"{team['name']} was deleted")
    elif name == "account" and rest == ["delete"]:
        if confirmed("Delete your account? You leave all your teams, and your conversations, context, name and "
                     "email are deleted. This cannot be undone."):
            call("POST", "/local/account/delete", timeout=120)
            done("Your account was deleted and this laptop is signed out")
    else:
        sys.exit("""collab: the one command of collab — run the server, set up a laptop, manage teams, start Claude Code with collab.

    collab server [--lite] [--host H] [--port P] [--database URL]
                                                  run the collab server; the first start asks for its address
                                                  and the Atlassian app's credentials, and creates the server key;
                                                  --lite (first start): no Atlassian or Jira, see below
    collab server install [same options]          the same, as a background service: it starts at boot and
                                                  restarts after a crash (systemd on Linux, launchd on macOS)
    collab server status | logs | uninstall       the service's state and address, its log, remove it
    collab setup [--server URL]                   install or update the plugin, set the collab server, sign in;
                                                  a lite server's URL ends in ?pin=…, as its start prints it
    collab login                                  sign in with Atlassian (opens the browser)
    collab logout
    collab status                                 who is signed in, teams, the UI address
    collab ui [--task ID]                         open the collab UI in the browser
    collab team use ID                            choose the team the UI and new shares use
    collab team show                              members, devices with key fingerprints, open invites
    collab invite EMAIL                           an invite link to send to a new member (valid 24 hours, once)
    collab join LINK                              join a team with an invite link
    collab remove EMAIL | --device ID             remove a member (admins) or a device; the team key changes
    collab admin EMAIL [--remove]                 make a member admin, or take the role away (admins)
    collab leave                                  leave the active team
    collab team delete                            delete the active team and everything in it (admins)
    collab account delete                         delete your account: leave all teams, delete your data
    collab [claude options...]                    start Claude Code with collab, e.g. collab --resume; it first
                                                  asks for what is missing: the invite link or server, a team,
                                                  the team's Jira connection, your Jira API token
    collab --profile NAME ...                     a separate sign-in and keys, e.g. a second developer on this laptop

Every other argument is passed to `claude` unchanged. Invite links carry the team key's secret: send them only to the
invitee, and paste them only into `collab join` or the UI, never into a Claude conversation.

Lite mode (a server started with --lite): no Atlassian sign-in and no Jira. One command does it all: run
`collab-lite` (or `collab-lite LINK` with an invite link) in your project folder. The first time it installs and
signs you in with a name; it asks once which task the folder belongs to (pick one, type a new name, or keep it
private), then starts Claude linked to it. After that, plain `claude` in that folder is linked too.
`collab-lite invite` gives a link for one more teammate; `collab-lite task new NAME` makes another task; in Claude,
reply `new NAME` to the first prompt to make one there. `collab-lite ui` opens tasks and chat in the browser.

collab-lite: the same commands, for lite mode only, kept apart from a full collab setup on the same machine:
`collab-lite server` runs a lite server with its own settings, key and database (~/.config/collab-lite,
~/.local/share/collab-lite), and the other commands use their own sign-in, keys and gateway (the profile "lite").
""")


def member_by_email(email: str) -> dict:
    team = call("GET", "/local/team")
    member = next((m for m in team["members"] if m.get("email", "").lower() == email.lower()), None)
    if not member:
        sys.exit(f"collab: {email} is not a member of {team['name']}")
    return member


def confirmed(question: str) -> bool:
    if not interactive():
        sys.exit("collab: run this in a terminal, to confirm it")
    return ask(f"{question} Type yes to confirm", required=False).strip().lower() == "yes"


def read_settings(path: Path) -> dict[str, str]:
    try:
        lines = path.read_text().splitlines()
    except FileNotFoundError:
        return {}
    return dict(line.split("=", 1) for line in lines if "=" in line and not line.lstrip().startswith("#"))


def lan_address() -> str | None:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("10.254.254.254", 1))
            return sock.getsockname()[0]
    except OSError:
        return None


def executable(cli: str) -> str:
    """This command's own path, for a service to start it by."""
    argv0 = Path(sys.argv[0])
    if argv0.name == cli and argv0.exists():
        return str(argv0.absolute())
    found = shutil.which(cli)
    if not found:
        sys.exit(f"{cli}: cannot find the {cli} command on PATH; install collab with `uv tool install` first")
    return found


def public_address(lite: bool) -> str | None:
    """The address the server prints at start: with its certificate's pin when it uses its own certificate."""
    from collab.server import config, tls

    url = os.environ.get("COLLAB_PUBLIC_URL")
    cert = config.CONFIG_DIR / "tls-cert.pem"
    if url and lite and not os.environ.get("COLLAB_TLS_CERT") and url.startswith("https://") and cert.exists():
        return f"{url}?pin={tls.fingerprint(cert.read_text())}"
    return url


def service_command(action: str, service, lite: bool) -> None:
    cli = service.cli
    if action == "uninstall":
        service.uninstall()
        done("The server no longer runs as a service. Its settings, key and data are kept; "
             f"`{cli} server install` brings it back.")
    elif not service.installed():
        sys.exit(f"{cli}: the server is not installed as a service; install it with `{cli} server install`")
    elif action == "logs":
        service.logs()
    else:
        if service.running():
            done("The server runs as a service")
        else:
            problem(f"The server is installed as a service but is not running; see `{cli} server logs`")
        if address := public_address(lite):
            note(f"Address: {address}")


def install_service(service, args: list[str], port: int, lite: bool, saved: dict[str, str],
                    letsencrypt: bool = False) -> None:
    from collab import service as services
    from collab.server import config, tls

    public = urllib.parse.urlsplit(os.environ["COLLAB_PUBLIC_URL"])
    own_certificate = lite and public.scheme == "https" and not os.environ.get("COLLAB_TLS_CERT") and not letsencrypt
    tls_here = own_certificate or bool(os.environ.get("COLLAB_TLS_CERT"))
    host = option(list(args), "--host")
    host = "127.0.0.1" if host in (None, "0.0.0.0", "::") else host
    if not service.installed() and services.healthy(host, port, tls_here, wait=0):
        sys.exit(f"{service.cli}: a collab server already runs on port {port}; stop it first (Ctrl+C where it runs)")
    if own_certificate:
        tls.ensure_certificate(config.CONFIG_DIR, public.hostname)
    # the address and mode given in this shell's environment rather than saved: the service needs them too
    given = {k: os.environ[k] for k in ("COLLAB_PUBLIC_URL", "COLLAB_MODE") if os.environ.get(k) and k not in saved}
    service.install([executable(service.cli), "server", *args[1:]], given)
    if not services.healthy(host, port, tls_here):
        sys.exit(f"{service.cli}: the service was installed but the server did not start; see "
                 f"`{service.cli} server logs`")
    if letsencrypt:
        note("Getting a certificate from Let's Encrypt…")
        if not services.reachable(os.environ["COLLAB_PUBLIC_URL"]):
            sys.exit(f"{service.cli}: the server runs, but {os.environ['COLLAB_PUBLIC_URL']} did not answer with a "
                     "trusted certificate. Let's Encrypt must reach this machine at that address on ports 80 and 443: "
                     "open them in the firewall (or forward them from the router). It keeps trying; see "
                     f"`{service.cli} server logs`")
    done("The server runs as a service: it starts when this machine starts and restarts after a crash")
    if issue := service.keep_running_after_logout():
        note(f"Note: {issue}")
    print(f"\nTeammates join with an invite link, or set up with this address:\n  {public_address(lite)}\n")
    note(f"Check it: {service.cli} server status   Logs: {service.cli} server logs   "
         f"Remove: {service.cli} server uninstall")
    note(f"After upgrading collab, run `{service.cli} server install` again to restart it with the new version.")


def server_command(args: list[str], lite_only: bool = False) -> None:
    from collab import https
    from collab import service as services
    from collab.server import config
    from collab.server import main as run_server

    args = list(args)
    action = next((a for a in args[1:] if a in services.ACTIONS), None)
    if action:
        args.remove(action)
    lite_flag = "--lite" in args or lite_only
    if "--lite" in args:
        args.remove("--lite")
    if lite_only:
        config.CONFIG_DIR = config.LITE_CONFIG_DIR
        config.SETTINGS_FILE = config.LITE_CONFIG_DIR / "server.env"
        config.DEFAULT_KEY_FILE = config.LITE_CONFIG_DIR / "server.key"
        if "--database" not in args and not os.environ.get("COLLAB_DATABASE_URL"):
            args += ["--database", f"sqlite+aiosqlite:///{config.LITE_DATA_DIR / 'collab.db'}"]
    port = option(list(args), "--port") or str(config.DEFAULT_PORT)
    saved = read_settings(config.SETTINGS_FILE)
    for key, value in saved.items():
        os.environ.setdefault(key, value)
    asked = {}
    if lite_flag:
        if os.environ.get("COLLAB_PUBLIC_URL") and os.environ.get("COLLAB_MODE", "full") != "lite":
            sys.exit("collab server: this server is set up in full mode (Atlassian and Jira); it cannot be switched "
                     f"to lite. Its settings are in {config.SETTINGS_FILE}")
        if os.environ.get("COLLAB_MODE") != "lite":
            asked["COLLAB_MODE"] = os.environ["COLLAB_MODE"] = "lite"
    lite = os.environ.get("COLLAB_MODE") == "lite"
    service = services.Service("collab-lite-server" if lite_only else "collab-server",
                               "collab-lite" if lite_only else "collab") if action else None
    if action and action != "install":
        service_command(action, service, lite)
        return
    public = urllib.parse.urlsplit(os.environ.get("COLLAB_PUBLIC_URL") or "")
    if lite and public.scheme == "http" and public.hostname not in config.LOCAL_HOSTS and saved.get("COLLAB_PUBLIC_URL"):
        asked["COLLAB_PUBLIC_URL"] = os.environ["COLLAB_PUBLIC_URL"] = public._replace(scheme="https").geturl()
        note(f"This server now uses https: {os.environ['COLLAB_PUBLIC_URL']}. Laptops set up with its old http "
             "address run setup again, with a new invite link or the address printed below.")
    if not os.environ.get("COLLAB_PUBLIC_URL"):
        if not sys.stdin.isatty():
            sys.exit("collab server: start it once in a terminal to enter the server's address")
        print("First start" + (" in lite mode (no Atlassian or Jira)." if lite else "."))
        # lite: this machine's public address, which gets a Let's Encrypt certificate and short invite links
        public_ip = https.public_ip() if lite else None
        lan = lan_address() if lite and not public_ip else None
        while True:
            url = ask("Address people reach this server at" + ("" if lite else " (e.g. https://collab.example.com)"),
                      default=f"https://{public_ip}" if public_ip else f"https://{lan or 'localhost'}:{port}").rstrip("/")
            if config.secure_url(url):
                break
            problem("Use an https:// address (http:// only for localhost)." + (
                " A lite server makes its own certificate; nothing to set up." if lite else ""))
        asked["COLLAB_PUBLIC_URL"] = url
        os.environ["COLLAB_PUBLIC_URL"] = url
    host = urllib.parse.urlsplit(os.environ["COLLAB_PUBLIC_URL"]).hostname
    # Caddy answers on the network and passes requests on; the server itself then stays on 127.0.0.1
    letsencrypt = lite and not os.environ.get("COLLAB_TLS_CERT") and https.wanted(os.environ["COLLAB_PUBLIC_URL"])
    if letsencrypt:
        os.environ["COLLAB_TLS"] = "letsencrypt"
    elif os.environ.get("COLLAB_TLS") == "letsencrypt":
        del os.environ["COLLAB_TLS"]
    if letsencrypt or "--host" in args or host in config.LOCAL_HOSTS:
        pass
    elif action == "install":
        args += ["--host", "0.0.0.0"]
    else:
        note(f"Others reach this server at {os.environ['COLLAB_PUBLIC_URL']} only when it listens on the network: "
             "start it with --host 0.0.0.0")
    if not lite and not (os.environ.get("COLLAB_ATLASSIAN_CLIENT_ID") and os.environ.get("COLLAB_ATLASSIAN_CLIENT_SECRET")):
        if not sys.stdin.isatty():
            sys.exit("collab server: start it once in a terminal to enter the Atlassian app's client id and secret")
        print("Create an Atlassian OAuth 2.0 app (README.md, Server) with the callback URL\n"
              f"  {os.environ['COLLAB_PUBLIC_URL'].rstrip('/')}/auth/callback\nand paste its credentials:")
        asked["COLLAB_ATLASSIAN_CLIENT_ID"] = ask("Client ID")
        asked["COLLAB_ATLASSIAN_CLIENT_SECRET"] = ask("Secret", secret=True)
        os.environ.update(asked)
    if asked:
        saved.update(asked)
        config.CONFIG_DIR.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd = os.open(config.SETTINGS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write("".join(f"{k}={v}\n" for k, v in saved.items()))
        print(f"Saved in {config.SETTINGS_FILE}.")
    using_default_key = not os.environ.get("COLLAB_SERVER_KEY_FILE") and not os.environ.get("COLLAB_SERVER_KEY")
    if using_default_key and not config.DEFAULT_KEY_FILE.exists():
        path = config.write_server_key()
        print(f"Server key created at {path}. Back it up: without it, everyone signs in again.")
    data_dir = config.LITE_DATA_DIR if lite_only else config.DATA_DIR
    if letsencrypt:
        caddy = https.caddy(data_dir)
        if min(int(os.environ.get(k) or d) for k, d in (("COLLAB_HTTP_PORT", 80), ("COLLAB_HTTPS_PORT", 443))) < 1024:
            if issue := https.allow_low_ports(caddy):
                sys.exit(f"collab server: Caddy may not use ports 80 and 443; {issue}")
    if action == "install":
        install_service(service, args, int(port), lite, saved, letsencrypt)
        return
    if letsencrypt:
        https.start(os.environ["COLLAB_PUBLIC_URL"], int(port), data_dir)
    run_server(args[1:])


LITE_PROFILE = "lite"
lite_only = False


def main() -> None:
    args = sys.argv[1:]
    if args[:1] and args[0] in SERVER_COMMANDS:
        server_command(args, lite_only)
        return
    # explicit, so the plugin's hooks of a plain `claude` (no COLLAB_PROFILE) never decide which setup this command uses
    os.environ["COLLAB_PROFILE"] = option(args, "--profile") or (LITE_PROFILE if lite_only else "default")
    sys.path.insert(0, str(PLUGIN_DIR))
    import local
    given = None
    if lite_only and args[:1] == ["join"] and len(args) == 2:
        args = args[1:]
    if lite_only and args and (local.is_invite(args[0]) or args[0].startswith(("https://", "http://"))):
        # `collab-lite LINK` or `collab-lite https://SERVER`: what the server's one-line install runs
        given = args.pop(0)
    elif args[:1] == ["join"] and len(args) == 2 and not local.server_url():
        if not shutil.which("claude"):
            sys.exit("collab: Claude Code (`claude`) is not installed or not on PATH")
        prepare(args[1])
        print(f"\nDone. Start Claude Code with {styled(local.CLI, '1')} instead of claude.")
        return
    if args[:1] and args[0] in COMMANDS:
        if args[0] != "setup" and not shutil.which("uv"):
            sys.exit("collab: uv is not installed or not on PATH")
        command(args)
        return
    if not shutil.which("claude"):
        sys.exit("collab: Claude Code (`claude`) is not installed or not on PATH")
    prepare(given)
    if local.lite():
        folder = Path.cwd()
        if not is_project(folder):
            print(f"\n{styled('Done.', '1')} Open a terminal in your project folder and run "
                  f"{styled(local.CLI, '1')} there; after that, plain claude works in it too.")
            return
        folder = Path(local.folder_key(folder))
        choose_folder_task(folder)
        if started_task:
            os.chdir(share_code(folder, started_task))
    if shown_steps:
        print(f"\n{styled('Starting Claude Code…', '2')}\n")
    os.environ["COLLAB_LAUNCHED"] = "1"
    os.environ.pop("COLLAB_TASK", None)
    if started_task:
        os.environ["COLLAB_TASK"] = started_task
    os.execvp("claude", ["claude", *args])


def main_lite() -> None:
    global lite_only
    lite_only = True
    main()


if __name__ == "__main__":
    main()
