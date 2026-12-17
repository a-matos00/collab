"""Mixes a reel's sound effects into one track: assets/sfx/sfx-mix.wav, from the cue list in sfx.json.

sfx.json: {"duration": seconds, "cues": [{"t": seconds, "file": "interface/click_003.ogg", "vol": 0.8}, ...]}
A cue may instead give "type": {"start": s, "chars": n, "cps": c, "every": k, "vol": v} for typing: one keypress
every k characters, cycling through the keyboard set. Files are read from SFX_DIR (the brag skill's sfx folder) and
copied into assets/sfx/src so the project keeps what it uses.
Usage: python3 tools/mix_sfx.py <project dir> [sfx dir]"""
import json
import shutil
import subprocess
import sys
from pathlib import Path

project = Path(sys.argv[1])
sfx_dir = Path(sys.argv[2]) if len(sys.argv) > 2 else Path.home() / ".claude/plugins/cache/brag/brag/0.3.0/skills/brag/assets/sfx"
spec = json.loads((project / "sfx.json").read_text())
cues = []
for c in spec["cues"]:
    if "type" in c:
        ty = c["type"]
        for k, i in enumerate(range(0, ty["chars"], ty.get("every", 2))):
            cues.append({"t": ty["start"] + i / ty["cps"], "file": f"keyboard/keypress-{(ty.get('seed', 0) + k * 7) % 32 + 1:03d}.wav",
                         "vol": ty.get("vol", 0.35)})
    else:
        cues.append(c)
src = project / "assets/sfx/src"
src.mkdir(parents=True, exist_ok=True)
args, filters = [], []
for i, c in enumerate(cues):
    local = src / c["file"].replace("/", "_")
    if not local.exists():
        shutil.copy(sfx_dir / c["file"], local)
    args += ["-i", str(local)]
    ms = int(round(c["t"] * 1000))
    filters.append(f"[{i}:a]aresample=48000,aformat=channel_layouts=stereo,volume={c['vol']},adelay={ms}|{ms}[s{i}]")
mix = "".join(f"[s{i}]" for i in range(len(cues)))
filters.append(f"{mix}amix=inputs={len(cues)}:normalize=0:dropout_transition=0,apad,atrim=0:{spec['duration']}[out]")
out = project / "assets/sfx/sfx-mix.wav"
subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args, "-filter_complex", ";".join(filters), "-map", "[out]",
                "-ar", "48000", "-c:a", "pcm_s16le", str(out)], check=True)
print(f"{out}: {len(cues)} cues")
