"""Gives a finished reel its sound: mixes the project's music bed (assets/music/bed.wav, from compose_music.py) with
its sound effects (assets/sfx/sfx-mix.wav, from mix_sfx.py), brings the mix to -14 LUFS (Instagram's playback level)
with a 4x-oversampled peak limiter at -2 dBFS so it stays under -1.5 dBTP, and muxes it with the reel's video.

The video stream is copied untouched, so the cover that tools/finish.sh baked into frame 0 stays frame 0.
Usage: python3 tools/remux_audio.py <project dir> <finished video.mp4> <out.mp4>"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

TARGET = -14.0
LIMIT = "alimiter=limit=0.794:attack=1:release=80:level=disabled"  # 0.794 = -2 dBFS


def ffmpeg(*args):
    return subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-y", *args], capture_output=True, text=True,
                          check=True)


def loudness(path):
    err = ffmpeg("-i", str(path), "-af", "loudnorm=print_format=json", "-f", "null", "-").stderr
    d = json.loads(err[err.rindex("{"):])
    return float(d["input_i"]), float(d["input_tp"])


def main():
    project, video, out = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3])
    dur = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=duration",
                          "-of", "csv=p=0", str(video)], capture_output=True, text=True, check=True).stdout.strip()
    with tempfile.TemporaryDirectory() as tmp:
        premix, final = Path(tmp) / "premix.wav", Path(tmp) / "final.wav"
        ffmpeg("-i", str(project / "assets/music/bed.wav"), "-i", str(project / "assets/sfx/sfx-mix.wav"),
               "-filter_complex", f"[0:a][1:a]amix=inputs=2:normalize=0:duration=longest,atrim=0:{dur}[a]",
               "-map", "[a]", "-c:a", "pcm_f32le", str(premix))
        gain = TARGET - loudness(premix)[0]
        for _ in range(4):  # the limiter takes a little loudness off; nudge the gain until the result is on target
            ffmpeg("-i", str(premix), "-af", f"volume={gain:.2f}dB,aresample=192000,{LIMIT},aresample=48000",
                   "-c:a", "pcm_f32le", str(final))
            i, tp = loudness(final)
            if abs(i - TARGET) < 0.1:
                break
            gain += TARGET - i
        ffmpeg("-i", str(video), "-i", str(final), "-map", "0:v:0", "-map", "1:a:0", "-c:v", "copy",
               "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-t", dur, "-movflags", "+faststart", str(out))
    print(f"{out}: {dur} s, mix {i:.1f} LUFS, {tp:.1f} dBTP before AAC")


if __name__ == "__main__":
    main()
