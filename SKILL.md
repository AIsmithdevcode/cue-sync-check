---
name: cue-sync-check
description: Measure whether sound hits in a rendered film land on their picture events. Use after exporting a video that has audio, when you know the intended hit times.
---

# cue-sync-check

## When to use

Run this on the final exported file, not on source clips or the editing
timeline. Export and encoding can move sound against picture.

## Write the cue sheet

Take the intended hit times from the film's own timeline or animation code.
Do not guess them from the rendered file. Give each cue a unique `id` and
exactly one of `time` (seconds) or `frame` (counted from 0).

```json
{"cues": [{"id": "door-slam", "time": 1.0}, {"id": "glass-break", "frame": 75}]}
```

`tolerance_ms` (default 42) and `window_ms` (default 250) are optional.

## Run

From the skill folder (needs Python 3.11, ffmpeg and ffprobe 5.1 or newer):

```
python3 scripts/cue_sync.py FILM.mp4 cues.json
```

Add `--json` for machine readable output.

## Read the result

- `ok`: the sound is within tolerance of the picture change.
- `late`: the sound comes after the picture. The offset is positive.
- `early`: the sound comes before the picture. The offset is negative.
- `missing`: no sound onset, no picture change, or neither was found near the cue.

Exit code 0 means every cue is ok, 1 means at least one is not, and 2 means
the check could not run (read the `error:` line).

## On a failure

Fix the timing in the source, render again, and measure again. Do not loosen
the tolerance just to pass.

## On missing

Inspect the frames and audio around the cue. The event may be too soft or too
small to detect, which is not the same as absent. Say so when you report it.
`--min-rise` and `--min-change` can be lowered to find weaker events.

## Scope

This tool only measures timing. It does not judge whether the film or its sound
is good, and it never edits the video.
