# cue-sync-check

cue-sync-check measures whether sound hits in a rendered film land on the
picture events they were meant to match. You give it a video and a short list of
intended hit times, and it reports the offset for each one in milliseconds and
frames. It only measures and never edits the video.

## Requirements

- Python 3.11 (the script uses only the standard library)
- ffmpeg and ffprobe, version 5.1 or newer

## Install

Copy this folder into your agent's skills directory, for example
`~/.claude/skills/cue-sync-check`. It also works as an ordinary command line tool.

## Usage

Write a cue sheet, here `cues.json`:

```json
{
  "tolerance_ms": 42,
  "window_ms": 250,
  "cues": [
    {"id": "door-slam", "time": 1.0},
    {"id": "glass-break", "frame": 75}
  ]
}
```

Each cue needs a unique `id` and exactly one of `time` (seconds) or `frame`
(counted from 0). All times are measured from the start of the video stream.

```
python3 scripts/cue_sync.py film.mp4 cues.json
```

Sample output:

```
id           cue_s  sound_s  picture_s  offset_ms  offset_fr  status
door-slam    1.000    1.080      1.000      +80.0      +2.00  late
glass-break  3.000        -      3.000          -          -  missing (sound)
0 of 2 cues ok (tolerance 42 ms, window 250 ms, 25.000 fps)
```

| Option | Default | Meaning |
|---|---|---|
| `--tolerance-ms N` | 42 | Largest absolute offset that still counts as ok |
| `--window-ms N` | 250 | How far from the cue time to search, on each side |
| `--min-rise X` | 0.05 | Audio onset sensitivity, fraction of full scale. Lower finds more |
| `--min-change X` | 0.04 | Picture change sensitivity, 0 to 1. Lower finds more |
| `--json` | off | Print JSON instead of the table |
| `--ffmpeg PATH` | `ffmpeg` | ffmpeg executable |
| `--ffprobe PATH` | `ffprobe` | ffprobe executable |

For tolerance and window, the command line wins over the cue sheet, which wins
over the default.

## Exit codes

- `0`: every cue is ok.
- `1`: at least one cue is late, early or missing.
- `2`: bad arguments or input, or ffmpeg or ffprobe failed. One line starting
  `error:` is printed to stderr.

## How it measures

- Onsets: the audio is mixed to mono and split into 1 ms blocks. A block is an
  onset when its peak rises clearly above the previous 50 ms. An absolute floor
  of 0.05 of full scale also applies. Onsets are at least 80 ms apart.
- Frame changes: each frame is reduced to 64 by 36 gray pixels and compared with
  the one before. A change must stand out from its neighbors, so steady motion
  is not counted.
- Matching: for each cue, the nearest onset and the nearest change within the
  window are taken. The cue time only says where to look.
- Sign: the offset is sound time minus picture time. A positive value means the
  sound comes after the picture.

## Limits

- Picture times are only as fine as one frame.
- Slow fades in sound or picture are usually not detected.
- Small on-screen events can be too weak at 64 by 36 pixels.
- Dense music or constant cutting can cause the wrong event to be matched.
- Mixing to mono can cancel stereo channels that are out of phase.
- Only the first video and audio streams are read, at constant frame rate.

## Tests

```
python3 -m pytest -q
```

The tests need pytest but no network or ffmpeg.

## Inspired by

> [jamesdimachkie/make-the-film](https://github.com/jamesdimachkie/make-the-film)
>
> This project adds a per cue measurement of how far each sound hit in a finished film lands from its picture event.

## License

Apache-2.0, see `LICENSE`.
