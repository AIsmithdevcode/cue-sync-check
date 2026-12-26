#!/usr/bin/env python3
"""Measure how far sound hits in a rendered film land from picture events."""
import argparse
import array
import json
import math
import os
import statistics
import subprocess
import sys
import tempfile
from fractions import Fraction
from operator import sub

FRAME_BYTES = 64 * 36


class SyncError(Exception):
    """An expected failure: bad input or a failing external tool."""


def _number(value: object, name: str, allow_zero: bool = True) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            result = float(value)
        except OverflowError:
            result = math.inf
        if math.isfinite(result) and (result > 0 or (allow_zero and result == 0)):
            return result
    bound = "at least 0" if allow_zero else "greater than 0"
    raise SyncError(f"{name} must be a finite number {bound}")


def parse_cue_sheet(data: object, fps: float) -> dict:
    if not isinstance(data, dict):
        raise SyncError("cue sheet must be a JSON object")
    items = data.get("cues")
    if not isinstance(items, list) or not items:
        raise SyncError("cues must be a non-empty list")
    cues, seen = [], set()
    for item in items:
        if not isinstance(item, dict):
            raise SyncError("each cue must be an object")
        cue_id = item.get("id")
        if not isinstance(cue_id, str) or not cue_id:
            raise SyncError("each cue needs a non-empty string id")
        if cue_id in seen:
            raise SyncError(f"duplicate cue id {cue_id!r}")
        seen.add(cue_id)
        if ("time" in item) == ("frame" in item):
            raise SyncError(f"cue {cue_id!r} needs exactly one of time or frame")
        if "time" in item:
            time = _number(item["time"], f"time of cue {cue_id!r}")
        else:
            if not isinstance(item["frame"], int):
                raise SyncError(f"frame of cue {cue_id!r} must be an integer")
            time = _number(item["frame"], f"frame of cue {cue_id!r}") / fps
        cues.append({"id": cue_id, "time": time})
    sheet = {"cues": cues}
    for key, allow_zero in (("tolerance_ms", True), ("window_ms", False)):
        sheet[key] = _number(data[key], key, allow_zero) if key in data else None
    return sheet


def _rate(value: object) -> float:
    try:
        return float(Fraction(str(value)))
    except (ValueError, ZeroDivisionError, OverflowError):
        return 0.0


def _start(stream: dict) -> float:
    value = stream.get("start_time", "N/A")
    if value == "N/A":
        return 0.0
    try:
        result = float(value)
    except (TypeError, ValueError):
        result = math.nan
    if not math.isfinite(result):
        raise SyncError(f"invalid start_time {value!r}")
    return result


def parse_probe(data: dict) -> dict:
    streams = {}
    try:
        for stream in data["streams"]:
            streams.setdefault(stream.get("codec_type"), stream)
    except (KeyError, TypeError, AttributeError):
        raise SyncError("unexpected ffprobe output") from None
    for kind in ("video", "audio"):
        if kind not in streams:
            raise SyncError(f"no {kind} stream found")
    video = streams["video"]
    fps = _rate(video.get("avg_frame_rate"))
    if fps <= 0:
        raise SyncError("video frame rate is missing or zero")
    nominal = _rate(video.get("r_frame_rate"))
    if nominal > 0 and abs(nominal - fps) > 0.005 * fps:
        raise SyncError("variable frame rate is not supported")
    return {"fps": fps, "video_start": _start(video),
            "audio_start": _start(streams["audio"])}


def detect_onsets(samples, rate: int, min_rise: float = 0.05) -> list[float]:
    size = rate // 1000
    peaks, onsets = [], []
    total, last = 0, -80
    for i in range(len(samples) // size):
        block = samples[i * size:(i + 1) * size]
        peak = max(max(block), -min(block))
        level, background = peak / 32768, total / (50 * 32768)
        if (level >= 0.05 and level - background >= min_rise
                and level >= 2 * background and i - last >= 80):
            onsets.append(i * size / rate)
            last = i
        peaks.append(peak)
        # Integer running sum of the previous 50 peaks, so there is no drift.
        total += peak - (peaks[i - 50] if i >= 50 else 0)
    return onsets


def frame_differences(frames) -> list[float]:
    diffs, previous = [], None
    for frame in frames:
        if previous is None:
            diffs.append(0.0)
        else:
            total = sum(map(abs, map(sub, frame, previous)))
            diffs.append(total / (len(frame) * 255))
        previous = frame
    return diffs


def detect_changes(diffs: list[float], fps: float,
                   min_change: float = 0.04) -> list[float]:
    gap = max(1, round(0.08 * fps))
    changes, last = [], None
    for i in range(1, len(diffs)):
        around = diffs[max(0, i - 8):i] + diffs[i + 1:i + 9]
        median = statistics.median(around) if around else 0.0
        if (diffs[i] >= min_change and diffs[i] - median >= 0.03
                and (last is None or i - last > gap)):
            changes.append(i / fps)
            last = i
    return changes


def nearest(times: list[float], target: float, window_s: float) -> float | None:
    found = [t for t in times if abs(t - target) <= window_s + 1e-9]
    # Rounding the distance lets float noise still count as a tie.
    return min(found, key=lambda t: (round(abs(t - target), 9), t), default=None)


def check_cues(cues, onsets, changes, fps, tolerance_ms, window_ms) -> list[dict]:
    rows = []
    for cue in cues:
        sound = nearest(onsets, cue["time"], window_ms / 1000)
        picture = nearest(changes, cue["time"], window_ms / 1000)
        missing = [name for name, value in
                   (("sound", sound), ("picture", picture)) if value is None]
        offset = frames = None
        status = "missing"
        if not missing:
            offset = (sound - picture) * 1000
            judged = round(offset, 3)
            status = ("late" if judged > tolerance_ms
                      else "early" if judged < -tolerance_ms else "ok")
            frames = offset / 1000 * fps
        rows.append({"id": cue["id"], "cue_s": cue["time"], "sound_s": sound,
                     "picture_s": picture, "offset_ms": offset,
                     "offset_frames": frames, "status": status,
                     "missing": missing})
    return rows


def _failure(tool: str, code: int, stderr: bytes) -> SyncError:
    lines = stderr.decode("utf-8", "replace").strip().splitlines()
    reason = f"exit status {code}" if code else "no output"
    detail = f": {lines[-1]}" if lines else ""
    return SyncError(f"{tool} failed ({reason}){detail}")


def _run(command: list[str]) -> bytes:
    try:
        done = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL)
    except OSError as exc:
        raise SyncError(f"cannot run {command[0]}: {exc.strerror}") from None
    if done.returncode or not done.stdout:
        raise _failure(command[0], done.returncode, done.stderr)
    return done.stdout


def probe(path: str, ffprobe: str) -> dict:
    output = _run([ffprobe, "-v", "error", "-show_streams", "-of", "json", path])
    try:
        data = json.loads(output)
    except ValueError:
        raise SyncError("ffprobe did not return valid JSON") from None
    return parse_probe(data)


def decode_audio(path: str, ffmpeg: str) -> array.array:
    raw = _run([ffmpeg, "-v", "error", "-nostdin", "-i", path, "-map", "0:a:0",
                "-ac", "1", "-ar", "48000", "-f", "s16le", "-"])
    samples = array.array("h")
    samples.frombytes(raw[:len(raw) // 2 * 2])
    if not samples:
        raise SyncError("ffmpeg returned no audio samples")
    if sys.byteorder == "big":
        samples.byteswap()
    return samples


def decode_frames(path: str, ffmpeg: str):
    command = [ffmpeg, "-v", "error", "-nostdin", "-i", path, "-map", "0:v:0",
               "-vf", "scale=64:36,format=gray", "-fps_mode", "passthrough",
               "-f", "rawvideo", "-"]
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=errors)
        except OSError as exc:
            raise SyncError(f"cannot run {ffmpeg}: {exc.strerror}") from None
        count = 0
        try:
            while len(frame := process.stdout.read(FRAME_BYTES)) == FRAME_BYTES:
                count += 1
                yield frame
            code = process.wait()
        finally:
            process.stdout.close()
            if process.poll() is None:
                process.kill()
                process.wait()
        if code or not count:
            errors.seek(0)
            raise _failure(ffmpeg, code, errors.read())


class _Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, f"error: {' '.join(message.split())}\n")


def _option(allow_zero: bool = False):
    def convert(text: str) -> float:
        try:
            return _number(float(text), "value", allow_zero)
        except (ValueError, SyncError):
            bound = "at least 0" if allow_zero else "greater than 0"
            raise argparse.ArgumentTypeError(
                f"must be a finite number {bound}") from None
    return convert


def _arguments(argv):
    parser = _Parser(prog="cue_sync.py", description=__doc__)
    parser.add_argument("video")
    parser.add_argument("cues")
    parser.add_argument("--tolerance-ms", type=_option(True))
    parser.add_argument("--window-ms", type=_option())
    parser.add_argument("--min-rise", type=_option(), default=0.05)
    parser.add_argument("--min-change", type=_option(), default=0.04)
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    return parser.parse_args(argv)


def _round(value, digits):
    return None if value is None else round(value, digits) + 0.0  # no -0.0


def _report(rows, fps, tolerance_ms, window_ms) -> str:
    def show(value, spec):
        return "-" if value is None else format(value, spec)

    table = [["id", "cue_s", "sound_s", "picture_s", "offset_ms", "offset_fr",
              "status"]]
    for row in rows:
        status = row["status"]
        if row["missing"]:
            status += f" ({', '.join(row['missing'])})"
        table.append([
            row["id"], show(row["cue_s"], ".3f"), show(row["sound_s"], ".3f"),
            show(row["picture_s"], ".3f"),
            show(_round(row["offset_ms"], 1), "+.1f"),
            show(_round(row["offset_frames"], 2), "+.2f"), status])
    widths = [max(map(len, column)) for column in zip(*table)]
    lines = []
    for cells in table:
        middle = [c.rjust(w) for c, w in zip(cells[1:-1], widths[1:-1])]
        lines.append("  ".join([cells[0].ljust(widths[0]), *middle, cells[-1]]))
    ok = sum(row["status"] == "ok" for row in rows)
    lines.append(f"{ok} of {len(rows)} cues ok (tolerance {tolerance_ms:g} ms, "
                 f"window {window_ms:g} ms, {fps:.3f} fps)")
    return "\n".join(lines)


def _run_check(args) -> int:
    for path, label in ((args.video, "video"), (args.cues, "cue sheet")):
        if not os.path.isfile(path):
            raise SyncError(f"{label} is not an existing file: {path}")
    try:
        with open(args.cues, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, ValueError, RecursionError) as exc:
        raise SyncError(f"cannot read cue sheet: {exc}") from None
    video = os.path.abspath(args.video)
    info = probe(video, args.ffprobe)
    fps = info["fps"]
    sheet = parse_cue_sheet(data, fps)
    settings = {}
    for key, default in (("tolerance_ms", 42.0), ("window_ms", 250.0)):
        chosen = (getattr(args, key), sheet[key], default)
        settings[key] = next(value for value in chosen if value is not None)
    shift = info["audio_start"] - info["video_start"]
    samples = decode_audio(video, args.ffmpeg)
    onsets = [t + shift for t in detect_onsets(samples, 48000, args.min_rise)]
    diffs = frame_differences(decode_frames(video, args.ffmpeg))
    changes = detect_changes(diffs, fps, args.min_change)
    rows = check_cues(sheet["cues"], onsets, changes, fps, **settings)
    passed = all(row["status"] == "ok" for row in rows)
    if args.json:
        digits = {"cue_s": 4, "sound_s": 4, "picture_s": 4, "offset_ms": 1,
                  "offset_frames": 2}
        for row in rows:
            for key, places in digits.items():
                row[key] = _round(row[key], places)
        print(json.dumps({"fps": fps, **settings, "passed": passed,
                          "cues": rows}, indent=2))
    else:
        print(_report(rows, fps, **settings))
    return 0 if passed else 1


def main(argv: list[str] | None = None) -> int:
    args = _arguments(argv)
    try:
        return _run_check(args)
    except SyncError as exc:
        print(f"error: {' '.join(str(exc).split())}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
