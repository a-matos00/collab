"""Short invite links: https://SERVER/CODE opens a page with one line that installs collab and joins with the link.

The code is the invite's id and its secret; the page and the script only repeat what the link already holds, so the
server learns nothing from serving them. The secret never reaches the server: the joining laptop turns it into the key
that unlocks the invite (e2e.short_invite_key)."""
import base64
import functools
import hashlib
import importlib.metadata
import io
import json
import re
import zipfile
from pathlib import Path

from fastapi import APIRouter, Header, HTTPException
from fastapi.responses import HTMLResponse, PlainTextResponse, Response

from . import landing
from .config import CONFIG, INSTALL_SOURCE, INVITE_ALPHABET

router = APIRouter()
CODE = re.compile(rf"[{INVITE_ALPHABET}]{{16}}")
# the page must not tell other sites the link: no outside resources, no referrer
HEADERS = {"referrer-policy": "no-referrer", "cache-control": "no-store", "x-robots-tag": "noindex",
           "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"}

SCRIPT = r"""#!/bin/sh
# collab: installs what is missing (uv, Claude Code, GitHub's gh, collab) and starts it. curl -fsSL LINK | sh
# Claude Code and gh install in the background while uv and collab do, and Claude Code goes on downloading while
# collab asks its questions; what is there already is not touched, and collab is reinstalled only when this server
# runs another version.
set -eu
link="${1:-__LINK__}"
case "$(uname -s)" in
  Linux | Darwin) ;;
  *) echo "collab runs on macOS and Linux." >&2; exit 1 ;;
esac
PATH="$HOME/.local/bin:$PATH"
export PATH
if [ -t 1 ] && [ -z "${NO_COLOR:-}" ] && [ "${TERM:-dumb}" != dumb ]; then
  ok=$(printf '\033[32m✓\033[0m'); bad=$(printf '\033[31m✗\033[0m'); dim=$(printf '\033[2m'); off=$(printf '\033[0m')
else
  ok='✓'; bad='✗'; dim=''; off=''
fi
say() { printf '  %s %s%s%s\n' "$ok" "$1" "$dim" "${2:+  $2}$off"; }
fail() { printf '  %s %s\n' "$bad" "$1" >&2; [ -f "${2:-}" ] && sed 's/^/    /' "$2" | tail -n 15 >&2; exit 1; }
tmp=$(mktemp -d)

install_gh() {
  # from GitHub's releases into ~/.local/bin, no sudo; the latest version is read from a redirect, not the
  # rate-limited API (an office behind one address would hit its limit)
  os=linux; ext=tar.gz
  [ "$(uname -s)" = Darwin ] && { os=macOS; ext=zip; }
  case "$(uname -m)" in
    x86_64 | amd64) arch=amd64 ;;
    arm64 | aarch64) arch=arm64 ;;
    *) return 1 ;;
  esac
  v=$(curl -fsSLI -o /dev/null -w '%{url_effective}' https://github.com/cli/cli/releases/latest | sed -n 's|.*/tag/v||p')
  [ -n "$v" ] || return 1
  curl -fsSL -o "$tmp/gh.$ext" "https://github.com/cli/cli/releases/download/v$v/gh_${v}_${os}_${arch}.$ext"
  if [ "$ext" = zip ]; then unzip -q "$tmp/gh.$ext" -d "$tmp/gh"; else mkdir "$tmp/gh"; tar -xzf "$tmp/gh.$ext" -C "$tmp/gh"; fi
  mkdir -p "$HOME/.local/bin"
  cp "$tmp"/gh/gh_*/bin/gh "$HOME/.local/bin/gh"
}

install_collab() {
__INSTALL__
}

claude_pid=''; gh_pid=''
if ! command -v claude >/dev/null 2>&1; then
  printf '  %sInstalling Claude Code…%s\n' "$dim" "$off"
  claude_log=$(mktemp)
  (curl -fsSL https://claude.ai/install.sh | bash) >"$claude_log" 2>&1 &
  claude_pid=$!
fi
if ! command -v gh >/dev/null 2>&1; then
  install_gh >"$tmp/gh.log" 2>&1 &
  gh_pid=$!
fi
if ! command -v uv >/dev/null 2>&1; then
  printf '  %sInstalling uv…%s\n' "$dim" "$off"
  curl -LsSf https://astral.sh/uv/install.sh | sh -s -- --quiet >"$tmp/uv.log" 2>&1 || fail "Could not install uv" "$tmp/uv.log"
fi
installed=$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' \
  "$(uv tool dir 2>/dev/null)"/claude-collab/lib/python*/site-packages/collab/marketplace/plugins/collab/.claude-plugin/plugin.json \
  2>/dev/null | head -n 1 || true)
if [ "$installed" = "__VERSION__" ] && command -v __CLI__ >/dev/null 2>&1; then
  say "collab __VERSION__" "up to date"
else
  printf '  %s%s collab…%s\n' "$dim" "$([ -n "$installed" ] && echo Updating || echo Installing)" "$off"
  install_collab >"$tmp/collab.log" 2>&1 || fail "Could not install collab" "$tmp/collab.log"
  uv tool update-shell >/dev/null 2>&1 || true
  say "collab __VERSION__"
fi
if [ -n "$gh_pid" ]; then
  if wait "$gh_pid"; then say "GitHub CLI"; else printf '  %sNo GitHub CLI: collab works without it, but code is not shared on GitHub%s\n' "$dim" "$off"; fi
fi
rm -rf "$tmp"
if [ -z "$link" ]; then
  if [ -n "$claude_pid" ]; then
    wait "$claude_pid" || fail "Could not install Claude Code (https://claude.ai/install.sh)" "$claude_log"
    rm -f "$claude_log"
    command -v claude >/dev/null 2>&1 || fail "Claude Code was installed but is not on PATH; open a new terminal and paste the line again"
    say "Claude Code"
  fi
  echo "collab is installed. Join with: __CLI__ join LINK"
  exit 0
fi
if [ -n "$claude_pid" ]; then
  # collab asks its questions while Claude Code downloads, then waits for this process (still its child) and its log
  COLLAB_CLAUDE_INSTALL="$claude_pid $claude_log"
  export COLLAB_CLAUDE_INSTALL
fi
# piped into sh, this script's input is the download: the questions are read from the terminal
if (exec </dev/tty) 2>/dev/null; then
  exec __CLI__ __JOIN__"$link" </dev/tty
fi
exec __CLI__ __JOIN__"$link"
"""

PACKAGE = Path(__file__).resolve().parents[1]
PLUGIN_JSON = PACKAGE / "marketplace" / "plugins" / "collab" / ".claude-plugin" / "plugin.json"


@functools.cache
def version() -> str:
    """The version laptops install: collab's plugin version, which changes with every release of collab."""
    return json.loads(PLUGIN_JSON.read_text())["version"]


@functools.cache
def wheel() -> tuple[str, bytes] | None:
    """This server's own collab as a wheel, its name and bytes: laptops install the version the server runs, from the
    address they already trust, without cloning a repository or building. None when collab is not installed as a
    distribution (its metadata and commands are missing)."""
    try:
        dist = importlib.metadata.distribution("claude-collab")
        metadata, entry_points = dist.read_text("METADATA"), dist.read_text("entry_points.txt")
    except importlib.metadata.PackageNotFoundError:
        return None
    if not metadata or not entry_points:
        return None
    info = f"claude_collab-{dist.version}.dist-info"
    files = {f"collab/{p.relative_to(PACKAGE).as_posix()}": p.read_bytes() for p in sorted(PACKAGE.rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".pyc"}
    files[f"{info}/METADATA"] = metadata.encode()
    files[f"{info}/entry_points.txt"] = entry_points.encode()
    files[f"{info}/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: collab\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    files[f"{info}/RECORD"] = ("".join(
        f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()},{len(data)}\n"
        for path, data in files.items()) + f"{info}/RECORD,,\n").encode()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for path, data in files.items():
            entry = zipfile.ZipInfo(path, (1980, 1, 1, 0, 0, 0))  # the same bytes, so the same hash, every time
            entry.external_attr, entry.compress_type = 0o644 << 16, zipfile.ZIP_DEFLATED
            z.writestr(entry, data)
    return f"claude_collab-{dist.version}-py3-none-any.whl", out.getvalue()


def install_lines() -> str:
    """How the script installs collab: by default this server's own copy, downloaded as the script was (checked by
    the certificate authority or the pinned key) and then by its hash; otherwise from COLLAB_INSTALL_SOURCE."""
    built = wheel() if CONFIG.install_source == INSTALL_SOURCE else None
    if not built:
        return f"  uv tool install --force --quiet {CONFIG.install_source}"
    name, data = built
    curl = f"curl -fsSLk --pinnedpubkey sha256//{CONFIG.spki_pin}" if CONFIG.spki_pin else "curl -fsSL"
    return (f'  {curl} -o "$tmp/{name}" {CONFIG.public_url}/install/{name} || return 1\n'
            f'  sum=$( (sha256sum "$tmp/{name}" 2>/dev/null || shasum -a 256 "$tmp/{name}") | cut -d " " -f 1)\n'
            f'  [ "$sum" = {hashlib.sha256(data).hexdigest()} ] || {{ echo "The download does not match its checksum"; '
            f'return 1; }}\n'
            f'  uv tool install --force --quiet "$tmp/{name}"')


def script(link: str = "") -> str:
    # lite: `collab-lite LINK` (or the server's address) sets up, joins or creates a task, and opens Claude Code
    return (SCRIPT.replace("__INSTALL__", install_lines()).replace("__CLI__", cli())
            .replace("__JOIN__", "" if CONFIG.lite else "join ").replace("__VERSION__", version())
            .replace("__LINK__", link))


def address() -> str:
    """The server's address as laptops set up with it: with its certificate's pin when it uses its own."""
    return f"{CONFIG.public_url}?pin={CONFIG.pin}" if CONFIG.pin else CONFIG.public_url


def install_command(url: str) -> str:
    """The one line that downloads and runs the script at url. A server with its own certificate is checked by its
    public key, which the line carries, instead of by a certificate authority."""
    if CONFIG.spki_pin:
        return f"curl -fsSLk --pinnedpubkey sha256//{CONFIG.spki_pin} {url} | sh"
    return f"curl -fsSL {url} | sh"


def cli() -> str:
    return "collab-lite" if CONFIG.lite else "collab"


@router.get("/install.sh")
async def install_script():
    return PlainTextResponse(script(address() if CONFIG.lite else ""), headers={"cache-control": "no-store"})


@router.get("/install/{name}")
async def collab_wheel(name: str):
    built = wheel()
    if not built or name != built[0]:
        raise HTTPException(404, "not found")
    return Response(built[1], media_type="application/octet-stream", headers={"cache-control": "no-store"})


@router.get("/")
async def start_page():
    """A lite server's address opened in a browser: a landing page around the one line that starts a task."""
    if not CONFIG.lite:
        raise HTTPException(404, "not found")
    return HTMLResponse(landing.landing(install_command(f"{CONFIG.public_url}/install.sh")), headers=HEADERS)


@router.get("/how")
async def how_page():
    if not CONFIG.lite:
        raise HTTPException(404, "not found")
    return HTMLResponse(landing.how(install_command(f"{CONFIG.public_url}/install.sh")), headers=HEADERS)


@router.get("/{code}")
async def invite_page(code: str, accept: str = Header("")):
    if not CODE.fullmatch(code):
        raise HTTPException(404, "not found")
    if "text/html" not in accept:  # curl -fsSL LINK | sh: the link itself is the installer and joins with itself
        return PlainTextResponse(script(f"{CONFIG.public_url}/{code}"), headers={"cache-control": "no-store"})
    return HTMLResponse(landing.invite(install_command(f"{CONFIG.public_url}/{code}"), CONFIG.lite), headers=HEADERS)
