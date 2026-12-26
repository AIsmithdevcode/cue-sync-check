# SPEC: cue-sync-check

## 1. Purpose

`cue-sync-check` measures whether sound hits in a rendered film land on the picture events they were meant to match.

The input is a video file and a small JSON cue sheet of intended hit times. For each cue, the tool finds a sound onset and a sharp picture change near that time, then reports the offset between them in milliseconds and frames. It flags each cue as `ok`, `late`, `early` or `missing`, and exits non-zero if any cue is not `ok`.

It only measures. It gives no creative direction and never edits the video.

It is packaged as an Agent Skill: a folder with a `SKILL.md` that a coding agent reads, plus one script. It also works as an ordinary command line tool.

## 2. Constraints

- Python 3.11, standard library only, for the script.
- `pytest` is needed only to run the tests.
- `ffmpeg` and `ffprobe` (version 5.1 or newer) are needed only to analyze real videos. They are not needed for tests.
- No network access, in the tool or the tests.
- Licence: Apache-2.0.
- Size target: about 390 lines across the script, tests, `SKILL.md` and README, not counting `LICENSE`. This is a guide, not a hard limit.

## 3. Files to create

Create exactly these five files.

| File | Content |
|---|---|
| `SKILL.md` | Agent Skill instructions (section 9) |
| `scripts/cue_sync.py` | The whole tool, one module (sections 4 to 7) |
| `tests/test_cue_sync.py` | Offline tests (section 8) |
| `README.md` | See section 10 |
| `LICENSE` | The standard, unmodified Apache License 2.0 text |

## 4. Command line interface

```
python3 scripts/cue_sync.py VIDEO CUES.json [options]
```

| Option | Default | Meaning |
|---|---|---|
| `--tolerance-ms N` | 42 | Largest absolute offset that still counts as `ok` |
| `--window-ms N` | 250 | How far from the cue time to search, on each side |
| `--min-rise X` | 0.05 | Audio onset sensitivity, fraction of full scale. Lower finds more |
| `--min-change X` | 0.04 | Picture change sensitivity, 0 to 1. Lower finds more |
| `--json` | off | Print JSON instead of the text table |
| `--ffmpeg PATH` | `ffmpeg` | ffmpeg executable |
| `--ffprobe PATH` | `ffprobe` | ffprobe executable |

For tolerance and window, a command line value overrides the cue sheet value, which overrides the default. All numeric options must be finite and greater than 0, except tolerance, which may be 0.

### Exit codes

- `0`: every cue is `ok`.
- `1`: at least one cue is `late`, `early` or `missing`.
- `2`: bad arguments, unreadable or invalid input, or a failure in ffmpeg or ffprobe. Print one line starting `error:` to stderr and no report. No traceback for expected errors.

### Cue sheet format

This format belongs to this project.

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

Rules:

- The top level is an object. `cues` is a non-empty list.
- `tolerance_ms` and `window_ms` are optional.
- Each cue is an object with a unique, non-empty string `id`.
- Each cue has exactly one of `time` (seconds, number, at least 0) or `frame` (integer, at least 0, counted from 0). `frame` converts to seconds as `frame / fps`.
- JSON booleans are not accepted as numbers. NaN and infinity are rejected.
- Unknown keys are ignored.

All times are measured from the start of the video stream.

### Text output

One header line, one row per cue in cue sheet order, then a summary line. Missing values print as `-`. Offsets carry a sign. Column widths may adapt to the content.

```
id           cue_s  sound_s  picture_s  offset_ms  offset_fr  status
door-slam    1.000    1.080      1.000      +80.0      +2.00  late
glass-break  3.000        -      3.000          -          -  missing (sound)
0 of 2 cues ok (tolerance 42 ms, window 250 ms, 25.000 fps)
```

### JSON output

```json
{
  "fps": 25.0,
  "tolerance_ms": 42.0,
  "window_ms": 250.0,
  "passed": false,
  "cues": [
    {"id": "door-slam", "cue_s": 1.0, "sound_s": 1.08, "picture_s": 1.0,
     "offset_ms": 80.0, "offset_frames": 2.0, "status": "late", "missing": []}
  ]
}
```

Round times to 4 decimals, `offset_ms` to 1 and `offset_frames` to 2. Unavailable values are `null`. `missing` is `[]`, `["sound"]`, `["picture"]` or `["sound", "picture"]`.

## 5. Public functions

These names and signatures are the interface the tests use.

```python
class SyncError(Exception): ...

def parse_cue_sheet(data: object, fps: float) -> dict
# -> {"cues": [{"id": str, "time": float}], "tolerance_ms": float | None, "window_ms": float | None}
# Raises SyncError on any rule in section 4.

def parse_probe(data: dict) -> dict
# -> {"fps": float, "video_start": float, "audio_start": float}

def detect_onsets(samples, rate: int, min_rise: float = 0.05) -> list[float]
# samples: sequence of signed 16-bit mono integers. Returns onset times in seconds.

def frame_differences(frames) -> list[float]
# frames: iterable of equal-length bytes (8-bit grayscale). One value per frame.

def detect_changes(diffs: list[float], fps: float, min_change: float = 0.04) -> list[float]
# Returns change times in seconds.

def nearest(times: list[float], target: float, window_s: float) -> float | None

def check_cues(cues, onsets, changes, fps, tolerance_ms, window_ms) -> list[dict]
# Returns one row per cue with the keys of the JSON output (unrounded).

def probe(path: str, ffprobe: str) -> dict              # runs ffprobe, returns parse_probe(...)
def decode_audio(path: str, ffmpeg: str) -> array.array # typecode "h", mono, 48000 Hz
def decode_frames(path: str, ffmpeg: str)               # yields bytes of length 64 * 36

def main(argv: list[str] | None = None) -> int
```

`main` returns the exit code (argparse usage errors may raise `SystemExit(2)`). It must call `probe`, `decode_audio` and `decode_frames` as module globals so tests can replace them. The script ends with `raise SystemExit(main())` under the usual `__name__` guard.

## 6. Algorithms

### 6.1 Audio onsets

1. Block length is `rate // 1000` samples (1 ms). Drop a trailing partial block.
2. The level `e[i]` of block `i` is its largest absolute sample divided by 32768.
3. The background `bg[i]` is the sum of the previous 50 levels divided by 50. Blocks before the start count as 0.
4. Block `i` is a candidate when all of these hold: `e[i] >= 0.05`, `e[i] - bg[i] >= min_rise`, and `e[i] >= 2 * bg[i]`.
5. Accept a candidate only if it is at least 80 blocks after the last accepted one.
6. The onset time is `i * (rate // 1000) / rate`.

Use a running sum so the cost stays linear.

### 6.2 Picture changes

1. `d[0] = 0`. For `i >= 1`, `d[i]` is the mean absolute pixel difference between frames `i` and `i-1`, divided by 255. Keep only the previous frame in memory.
2. For each `i`, `m` is the median of `d` over indexes `i-8` to `i+8`, excluding `i` and anything out of range. If there are none, `m = 0`.
3. Frame `i` is a candidate when `d[i] >= min_change` and `d[i] - m >= 0.03`.
4. Let `r = max(1, round(0.08 * fps))`. Accept a candidate only if it is more than `r` frames after the last accepted one.
5. The change time is `i / fps`, the first frame that shows the change.

The median step stops steady motion from counting as an event.

### 6.3 Matching and status

For each cue:

1. `sound_s` is the onset nearest the cue time within the window. `picture_s` is the change nearest the cue time within the window. The window edge is included (allow `1e-9` s for float error). On a tie, take the earlier time.
2. If either is absent, the status is `missing`, the offsets are null, and `missing` lists what was absent. Still report the one that was found.
3. Otherwise `offset_ms = (sound_s - picture_s) * 1000`. Positive means the sound comes after the picture.
4. Round `offset_ms` to 3 decimals before comparing. Above `tolerance_ms` is `late`, below `-tolerance_ms` is `early`, anything else is `ok`.
5. `offset_frames = offset_ms / 1000 * fps`.

The judged offset is sound against picture. The cue time only says where to look.

### 6.4 Putting both on one clock

In `main`, add `audio_start - video_start` to every onset time before matching. Picture times need no shift.

## 7. External tools and formats

Run all commands with `subprocess` and an argument list, never a shell. Pass the video as `os.path.abspath(VIDEO)`, after checking that it is an existing file, so a name is never read as an option or a URL. A missing executable, a non-zero exit, or empty decoded output raises `SyncError`, including the last line of stderr when there is one.

### 7.1 ffprobe: stream information

```
ffprobe -v error -show_streams -of json VIDEO
```

It prints JSON with a `streams` list. The fields used here look like this:

```json
{"streams": [
  {"codec_type": "video", "r_frame_rate": "30000/1001",
   "avg_frame_rate": "30000/1001", "start_time": "0.000000"},
  {"codec_type": "audio", "start_time": "0.021333"}
]}
```

Rates are fraction strings and start times are decimal strings.

`parse_probe` rules:

- Use the first video stream and the first audio stream. Either one missing is a `SyncError`.
- `fps` is `avg_frame_rate`. A missing, zero or `0/0` value is a `SyncError`.
- If `r_frame_rate` is present and non-zero and differs from `avg_frame_rate` by more than 0.5 percent, raise a `SyncError` saying variable frame rate is not supported.
- A missing or `N/A` `start_time` counts as 0.

### 7.2 ffmpeg: audio

```
ffmpeg -v error -nostdin -i VIDEO -map 0:a:0 -ac 1 -ar 48000 -f s16le -
```

Standard output is raw signed 16-bit little-endian mono samples with no header. For example, the bytes `00 00 ff 7f 00 80` are the samples 0, 32767 and -32768. Load them into `array.array("h")`, ignore a trailing odd byte, and byteswap on a big-endian host.

### 7.3 ffmpeg: frames

```
ffmpeg -v error -nostdin -i VIDEO -map 0:v:0 -vf scale=64:36,format=gray -fps_mode passthrough -f rawvideo -
```

Standard output is frames back to back with no header, one byte per pixel (0 is black, 255 is white), 2304 bytes per frame. Read it in frame-sized chunks from a pipe and ignore a trailing partial chunk. Send stderr to a temporary file so a full pipe cannot stall the process.

## 8. Test plan

Run with `python3 -m pytest -q`. Tests must not use the network, ffmpeg or ffprobe. Build all fixtures in code; commit no media. Import the script by adding `scripts/` to `sys.path`.

### Fixtures

- `audio(bursts, seconds=2.0, rate=8000, amp=16000)`: an `array("h")` of zeros. For each burst start time, write 20 ms of samples alternating `+amp` and `-amp`.
- `video(cut_at=25, n=50)`: a list of 4-byte frames, value 0 before index `cut_at` and 200 from it on.
- Use 25 fps (40 ms per frame) unless stated.

### Cases

| Area | Input | Expected |
|---|---|---|
| Onset | one burst at 1.0 s | `[1.0]` |
| Onset | silence | `[]` |
| Onset | burst with `amp=500` | `[]` |
| Onset | alternating signal for all 2 s | `[0.0]` |
| Onset | bursts at 0.5 and 1.0 s | `[0.5, 1.0]` |
| Onset | bursts at 0.5 and 0.53 s | `[0.5]` |
| Picture | 50 identical frames | `[]` |
| Picture | `video()` | `[1.0]` |
| Picture | black except a single white frame at index 25 | `[1.0]` |
| Picture | `diffs = [0.0] + [0.2] * 49` | `[]` |
| Match | sound 1.08, picture 1.0 | `late`, +80 ms, +2 frames |
| Match | sound 0.92, picture 1.0 | `early`, -80 ms |
| Match | sound 1.02, picture 1.0 | `ok` |
| Match | sound 1.042, picture 1.0, tolerance 42 | `ok` |
| Match | no onsets; no changes; neither | `missing` with the right list |
| Match | onset 0.3 s from the cue, window 250 | `missing` |
| Nearest | times `[0.75, 1.25]`, target 1.0, window 0.25 | `0.75` |
| Cue sheet | `{"id": "a", "frame": 25}` at 25 fps | time 1.0 |
| Cue sheet | empty list, duplicate id, both `time` and `frame`, neither, negative, boolean, NaN | `SyncError` |
| Probe | canned JSON from 7.1 | fps about 29.97, `audio_start` 0.021333 |
| Probe | no audio stream; variable frame rate; `0/0` | `SyncError` |

### End to end

Replace `probe`, `decode_audio` and `decode_frames` with `monkeypatch`. The fake `decode_audio` returns a 48000 Hz fixture. Write the cue sheet and an empty placeholder video to `tmp_path`.

1. Burst at 1.0, cut at frame 25, cue at 1.0: exit 0.
2. Burst at 1.08: exit 1, and `--json` output parses with status `late` and `offset_ms` 80.0.
3. Same input with `--tolerance-ms 100`: exit 0, showing the command line overrides the sheet.
4. Burst at 1.0 with `audio_start` 0.1: exit 1 with offset 100.0.
5. Malformed cue JSON: exit 2, stderr starts with `error:`.

## 9. SKILL.md

Begin with YAML front matter between `---` lines, containing `name` and `description`:

```
---
name: cue-sync-check
description: Measure whether sound hits in a rendered film land on their picture events. Use after exporting a video that has audio, when you know the intended hit times.
---
```

The body is short (under 60 lines) and covers:

1. When to use it: on the final exported file, not on sources.
2. How to write the cue sheet from the film's own timeline.
3. The command, with the script path relative to the skill folder.
4. How to read `ok`, `late`, `early`, `missing` and the exit codes.
5. What to do on a failure: fix timing in the source, render again, measure again. Do not loosen the tolerance just to pass.
6. On `missing`: inspect the frames and audio around the cue. It can mean the event is too soft or small to detect, not that it is absent. Say so when reporting.
7. The tool measures only. It does not judge whether the film or its sound is good.

## 10. README outline

Writing rules: plain words, no emojis, no em or en dashes, no hype.

1. `# cue-sync-check`: two or three sentences on what it does.
2. `## Requirements`: Python 3.11, ffmpeg and ffprobe 5.1 or newer.
3. `## Install`: copy the folder into the agent's skills directory, for example `~/.claude/skills/cue-sync-check`.
4. `## Usage`: example cue sheet, command, sample output, options table.
5. `## Exit codes`.
6. `## How it measures`: onsets, frame changes, matching, sign of the offset.
7. `## Limits`, stating each of these:
   - Picture times are only as fine as one frame.
   - Slow fades in sound or picture are usually not detected.
   - Small on-screen events can be too weak at 64 by 36 pixels.
   - Dense music or constant cutting can cause the wrong event to be matched.
   - Mixing to mono can cancel stereo channels that are out of phase.
   - Only the first video and audio streams are read, at constant frame rate.
8. `## Tests`: `python3 -m pytest -q`, no network or ffmpeg needed.
9. `## Inspired by`: use this text.

   > [jamesdimachkie/make-the-film](https://github.com/jamesdimachkie/make-the-film)
   >
   > This project adds a per cue measurement of how far each sound hit in a finished film lands from its picture event.

10. `## License`: Apache-2.0, see `LICENSE`.

## 11. Done when

- The five files exist and `python3 -m pytest -q` passes.
- The script imports only the standard library.
- The README follows the writing rules and contains the "Inspired by" section.
- If ffmpeg is available, one manual run on a real video is recorded in the handover note. If it is not, the note says this was not checked.