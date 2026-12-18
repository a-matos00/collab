#!/bin/sh
# Finishes a rendered reel for Instagram: takes the cover still at a settled moment, makes it frame 0 (the thumbnail
# every player grabs), and brings the sound to about -14 LUFS, Instagram's playback level.
# Usage: tools/finish.sh RENDER.mp4 COVER_SECONDS OUT.mp4 COVER.png
# Then tools/remux_audio.py gives OUT.mp4 its final sound (music bed + SFX, limited), copying this video as is.
set -eu
render=$1; at=$2; out=$3; cover=$4
ffmpeg -loglevel error -y -ss "$at" -i "$render" -frames:v 1 "$cover"
dur=$(ffprobe -v error -select_streams v:0 -show_entries stream=duration -of csv=p=0 "$render")
ffmpeg -loglevel error -y -i "$render" -i "$cover" -t "$dur" \
  -filter_complex "[0:v][1:v]overlay=0:0:enable='eq(n,0)'[v];[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]" \
  -map "[v]" -map "[a]" -c:v libx264 -crf 17 -preset slow -pix_fmt yuv420p -r 30 \
  -c:a aac -b:a 192k -movflags +faststart "$out"
