"""Short invite links: https://SERVER/CODE opens a page with one line that installs collab and joins with the link.

The code is the invite's id and its secret; the page and the script only repeat what the link already holds, so the
server learns nothing from serving them. The secret never reaches the server: the joining laptop turns it into the key
that unlocks the invite (e2e.short_invite_key)."""
import html
import re

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse

from . import landing
from .config import CONFIG, INVITE_ALPHABET

router = APIRouter()
CODE = re.compile(rf"[{INVITE_ALPHABET}]{{16}}")
# the page must not tell other sites the link: no outside resources, no referrer
HEADERS = {"referrer-policy": "no-referrer", "cache-control": "no-store", "x-robots-tag": "noindex",
           "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"}

SCRIPT = r"""#!/bin/sh
# Installs collab if it is missing, then joins with an invite link: curl -fsSL LINK | sh
set -eu
link="${1:-__LINK__}"
case "$(uname -s)" in
  Linux | Darwin) ;;
  *) echo "collab runs on Linux and macOS."; exit 1 ;;
esac
PATH="$HOME/.local/bin:$PATH"
export PATH
if ! command -v __CLI__ >/dev/null 2>&1; then
  if ! command -v uv >/dev/null 2>&1; then
    echo "Installing uv (installs collab)..."
    curl -LsSf https://astral.sh/uv/install.sh | sh -s -- --quiet
  fi
  if ! command -v claude >/dev/null 2>&1; then
    echo "Installing Claude Code..."
    curl -fsSL https://claude.ai/install.sh | bash
  fi
  echo "Installing collab..."
  uv tool install --force --quiet __SOURCE__
  uv tool update-shell >/dev/null 2>&1 || true
elif command -v uv >/dev/null 2>&1; then
  # installed before: bring it up to date, so pasting the line again is also how collab is upgraded
  uv tool install --force --quiet __SOURCE__ >/dev/null 2>&1 || true
fi
install_gh() {
  # GitHub's gh tool, for the task's private repository: from GitHub's releases into ~/.local/bin, no sudo
  os=linux; ext=tar.gz
  [ "$(uname -s)" = Darwin ] && { os=macOS; ext=zip; }
  case "$(uname -m)" in
    x86_64 | amd64) arch=amd64 ;;
    arm64 | aarch64) arch=arm64 ;;
    *) return 1 ;;
  esac
  v=$(curl -fsSL https://api.github.com/repos/cli/cli/releases/latest | sed -n 's/.*"tag_name": *"v\([^"]*\)".*/\1/p')
  [ -n "$v" ] || return 1
  tmp=$(mktemp -d)
  curl -fsSL -o "$tmp/gh.$ext" "https://github.com/cli/cli/releases/download/v$v/gh_${v}_${os}_${arch}.$ext" || return 1
  if [ "$ext" = zip ]; then unzip -q "$tmp/gh.$ext" -d "$tmp"; else tar -xzf "$tmp/gh.$ext" -C "$tmp"; fi
  mkdir -p "$HOME/.local/bin"
  cp "$tmp"/gh_*/bin/gh "$HOME/.local/bin/gh"
  rm -rf "$tmp"
}
if ! command -v gh >/dev/null 2>&1; then
  echo "Installing GitHub's gh tool (for the task's repository)..."
  install_gh || echo "Could not install gh; collab works without it, but code is not shared on GitHub."
fi
if [ -z "$link" ]; then
  echo "collab is installed. Join with: __CLI__ join LINK"
  exit 0
fi
exec __CLI__ __JOIN__"$link" </dev/tty
"""

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root { --bg: #f7f7f5; --fg: #1c1c1a; --muted: #6b6b66; --box: #fff; --line: #dddcd6; --accent: #2f5fd0; }
@media (prefers-color-scheme: dark) {
  :root { --bg: #161615; --fg: #ececea; --muted: #9a9a94; --box: #20201f; --line: #353533; --accent: #7a9cf0; }
}
body { margin: 0; background: var(--bg); color: var(--fg); font: 16px/1.5 system-ui, sans-serif; }
main { max-width: 640px; margin: 12vh auto; padding: 0 16px; }
h1 { font-size: 24px; margin: 0 0 8px; }
p { color: var(--muted); margin: 0 0 16px; }
.cmd { display: flex; gap: 8px; align-items: stretch; }
code { flex: 1; background: var(--box); border: 1px solid var(--line); border-radius: 8px; padding: 12px;
       font: 13px/1.5 ui-monospace, monospace; overflow-wrap: anywhere; user-select: all; }
button { background: var(--accent); color: #fff; border: 0; border-radius: 8px; padding: 0 16px; font: inherit;
         cursor: pointer; }
ol { color: var(--muted); padding-left: 20px; }
</style></head>
<body><main>
<h1>__HEADING__</h1>
<p>Open a terminal <b>in your project folder</b> (Mac or Linux), paste this line and press Enter:</p>
<div class="cmd"><code id="cmd">__COMMAND__</code><button id="copy" type="button">Copy</button></div>
<ol>
<li>It installs what is missing: uv, Claude Code and collab.</li>
__STEPS__
</ol>
__FOOT__
</main>
<script>
document.getElementById('copy').onclick = async (e) => {
  await navigator.clipboard.writeText(document.getElementById('cmd').textContent);
  e.target.textContent = 'Copied';
};
</script>
</body></html>
"""


def script(link: str = "") -> str:
    # lite: `collab-lite LINK` (or the server's address) sets up, joins or creates a task, and opens Claude Code
    return (SCRIPT.replace("__SOURCE__", CONFIG.install_source).replace("__CLI__", cli())
            .replace("__JOIN__", "" if CONFIG.lite else "join ").replace("__LINK__", link))


AFTER = ("<li>Claude Code opens in that folder, already part of the task. From then on, use <b>claude</b> there as "
         "you always do: your teammates' contexts and yours are shared in the task.</li>")


def page(title: str, heading: str, command: str, steps: str, foot: str) -> HTMLResponse:
    return HTMLResponse(PAGE.replace("__TITLE__", title).replace("__HEADING__", heading)
                        .replace("__COMMAND__", html.escape(command)).replace("__STEPS__", steps)
                        .replace("__FOOT__", foot).replace("__CLI__", cli()), headers=HEADERS)


def cli() -> str:
    return "collab-lite" if CONFIG.lite else "collab"


@router.get("/install.sh")
async def install_script():
    return PlainTextResponse(script(CONFIG.public_url if CONFIG.lite else ""), headers={"cache-control": "no-store"})


@router.get("/")
async def start_page():
    """A lite server's address opened in a browser: a landing page around the one line that starts a task."""
    if not CONFIG.lite:
        raise HTTPException(404, "not found")
    return HTMLResponse(landing.landing(f"curl -fsSL {CONFIG.public_url}/install.sh | sh"), headers=HEADERS)


@router.get("/how")
async def how_page():
    if not CONFIG.lite:
        raise HTTPException(404, "not found")
    return HTMLResponse(landing.how(f"curl -fsSL {CONFIG.public_url}/install.sh | sh"), headers=HEADERS)


@router.get("/{code}")
async def invite_page(code: str, accept: str = Header("")):
    if not CODE.fullmatch(code):
        raise HTTPException(404, "not found")
    if "text/html" not in accept:  # curl -fsSL LINK | sh: the link itself is the installer and joins with itself
        return PlainTextResponse(script(f"{CONFIG.public_url}/{code}"), headers={"cache-control": "no-store"})
    command = f"curl -fsSL {CONFIG.public_url}/{code} | sh"
    if CONFIG.lite:
        steps = "<li>It asks for your name, which your teammates see, and joins the task.</li>" + AFTER
    else:
        steps = ("<li>It asks for your name, which your teammates see, and joins the task.</li>"
                 "<li>Then start Claude Code with <b>__CLI__</b> instead of <b>claude</b>.</li>")
    return page("Join on collab", "You are invited to a task on collab", command, steps,
                "<p>The link works once, within 24 hours. Do not share it.</p>")
