"""Offline tests: every fixture is built in code, no ffmpeg needed."""
import array
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import cue_sync as cs  # noqa: E402

PROBE = {"streams": [
    {"codec_type": "video", "r_frame_rate": "30000/1001",
     "avg_frame_rate": "30000/1001", "start_time": "0.000000"},
    {"codec_type": "audio", "start_time": "0.021333"}]}


def audio(bursts, seconds=2.0, rate=8000, amp=16000):
    samples = array.array("h", [0]) * int(seconds * rate)
    for start in bursts:
        first = round(start * rate)
        for n in range(min(rate // 50, len(samples) - first)):
            samples[first + n] = amp if n % 2 == 0 else -amp
    return samples


def video(cut_at=25, n=50):
    return [bytes([0 if i < cut_at else 200] * 4) for i in range(n)]


def changes(frames):
    return cs.detect_changes(cs.frame_differences(frames), 25)


@pytest.mark.parametrize("samples,expected", [
    (audio([1.0]), [1.0]),
    (audio([]), []),
    (audio([1.0], amp=500), []),
    (array.array("h", [16000, -16000] * 8000), [0.0]),
    (audio([0.5, 1.0]), [0.5, 1.0]),
    (audio([0.5, 0.53]), [0.5]),
])
def test_onsets(samples, expected):
    assert cs.detect_onsets(samples, 8000) == expected


def test_picture_changes():
    flash = [bytes([255 if i == 25 else 0] * 4) for i in range(50)]
    assert changes([bytes(4)] * 50) == []
    assert changes(video()) == [1.0]
    assert changes(flash) == [1.0]
    assert cs.detect_changes([0.0] + [0.2] * 49, 25) == []


def check(onsets, picture, tolerance=42):
    cues = [{"id": "a", "time": 1.0}]
    return cs.check_cues(cues, onsets, picture, 25, tolerance, 250)[0]


@pytest.mark.parametrize("sound,status,offset", [
    (1.08, "late", 80), (0.92, "early", -80), (1.02, "ok", 20), (1.042, "ok", 42),
])
def test_match(sound, status, offset):
    row = check([sound], [1.0])
    assert row["status"] == status
    assert row["offset_ms"] == pytest.approx(offset)
    assert row["offset_frames"] == pytest.approx(offset / 40)


@pytest.mark.parametrize("onsets,picture,missing", [
    ([], [1.0], ["sound"]),
    ([1.0], [], ["picture"]),
    ([], [], ["sound", "picture"]),
    ([1.3], [1.0], ["sound"]),
])
def test_missing(onsets, picture, missing):
    row = check(onsets, picture)
    assert (row["status"], row["missing"]) == ("missing", missing)
    assert row["offset_ms"] is None and row["offset_frames"] is None


def test_nearest():
    assert cs.nearest([0.75, 1.25], 1.0, 0.25) == 0.75
    assert cs.nearest([], 1.0, 0.25) is None


def test_cue_frame():
    sheet = cs.parse_cue_sheet({"cues": [{"id": "a", "frame": 25}]}, 25)
    assert sheet["cues"] == [{"id": "a", "time": 1.0}]
    assert sheet["tolerance_ms"] is None and sheet["window_ms"] is None


@pytest.mark.parametrize("cues", [
    [],
    [{"id": "a", "time": 1}, {"id": "a", "time": 2}],
    [{"id": "a", "time": 1, "frame": 1}],
    [{"id": "a"}],
    [{"id": "a", "time": -1}],
    [{"id": "a", "time": True}],
    [{"id": "a", "time": float("nan")}],
    [{"id": "a", "frame": 1.5}],
    [{"id": "a", "frame": 10 ** 400}],
    [{"id": "", "time": 1}],
])
def test_bad_cue_sheet(cues):
    with pytest.raises(cs.SyncError):
        cs.parse_cue_sheet({"cues": cues}, 25)


def test_probe():
    info = cs.parse_probe(PROBE)
    assert info["fps"] == pytest.approx(29.97, abs=0.001)
    assert info["audio_start"] == 0.021333


@pytest.mark.parametrize("streams", [
    PROBE["streams"][:1],
    [dict(PROBE["streams"][0], r_frame_rate="60/1"), PROBE["streams"][1]],
    [dict(PROBE["streams"][0], avg_frame_rate="0/0"), PROBE["streams"][1]],
])
def test_bad_probe(streams):
    with pytest.raises(cs.SyncError):
        cs.parse_probe({"streams": streams})


@pytest.fixture
def run(tmp_path, monkeypatch):
    def go(burst, *options, audio_start=0.0, sheet=None):
        clip, cues = tmp_path / "film.mp4", tmp_path / "cues.json"
        clip.write_bytes(b"")
        cues.write_text(sheet or json.dumps(
            {"tolerance_ms": 42, "cues": [{"id": "a", "time": 1.0}]}))
        info = {"fps": 25.0, "video_start": 0.0, "audio_start": audio_start}
        monkeypatch.setattr(cs, "probe", lambda path, tool: info)
        monkeypatch.setattr(cs, "decode_audio",
                            lambda path, tool: audio([burst], rate=48000))
        monkeypatch.setattr(cs, "decode_frames", lambda path, tool: iter(video()))
        return cs.main([str(clip), str(cues), *options])
    return go


def test_end_to_end_ok(run, capsys):
    assert run(1.0) == 0
    assert "1 of 1 cues ok (tolerance 42 ms" in capsys.readouterr().out


def test_end_to_end_late_and_override(run, capsys):
    assert run(1.08, "--json") == 1
    row = json.loads(capsys.readouterr().out)["cues"][0]
    assert (row["status"], row["offset_ms"]) == ("late", 80.0)
    assert run(1.08, "--tolerance-ms", "100") == 0


def test_end_to_end_audio_start(run, capsys):
    assert run(1.0, "--json", audio_start=0.1) == 1
    assert json.loads(capsys.readouterr().out)["cues"][0]["offset_ms"] == 100.0


def test_end_to_end_bad_json(run, capsys):
    assert run(1.0, sheet="{nope") == 2
    captured = capsys.readouterr()
    assert captured.err.startswith("error:") and captured.out == ""


@pytest.mark.parametrize("options", [["--window-ms", "0"], ["--min-rise", "nan"]])
def test_bad_option(run, capsys, options):
    with pytest.raises(SystemExit) as exit_info:
        run(1.0, *options)
    assert exit_info.value.code == 2
    assert capsys.readouterr().err.startswith("error:")


@pytest.mark.parametrize("decoder", [cs.decode_audio,
                                     lambda p, t: list(cs.decode_frames(p, t))])
def test_missing_executable(tmp_path, decoder):
    with pytest.raises(cs.SyncError, match="cannot run"):
        decoder(str(tmp_path / "film.mp4"), str(tmp_path / "no-such-tool"))
