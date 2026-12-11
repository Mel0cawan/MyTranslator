"""Rode com: .venv\\Scripts\\python test_pipeline.py"""
import tempfile
from pathlib import Path

from pipeline import MAX_SPEED, group_sentences, schedule, subtitle_cues, write_subtitles


def test_sentences_split_on_punctuation_and_pauses():
    words = [(i * 0.3, i * 0.3 + 0.2, w) for i, w in enumerate(
        " This is the first full sentence of the lesson. And here is another one".split(" ")[1:])]
    words = [(a, b, " " + w) for a, b, w in words] + [(20, 20.5, " Later.")]
    result = group_sentences(words)
    assert [s["text"] for s in result] == [
        "This is the first full sentence of the lesson.", "And here is another one", "Later."]
    assert result[2]["start"] == 20


def test_schedule_never_overlaps_and_recovers():
    # a 1a e a 2a não cabem nem aceleradas; a pausa antes da 3a absorve o atraso
    starts, durations = [0, 2, 20], [6, 3, 2]
    plan = schedule(starts, durations, 30)
    ends = [at + d / speed for (at, speed), d in zip(plan, durations)]
    assert plan[0] == (0, MAX_SPEED)
    assert all(nxt[0] >= end for nxt, end in zip(plan[1:], ends))
    assert plan[2] == (20, 1.0)


def test_subtitles_are_short_ordered_and_escaped():
    text = "se a < b então " * 20
    cues = list(subtitle_cues([{"start": 1, "end": 21, "t": text.strip()}], "t", "pt"))
    assert all(len(c[2]) <= 84 for c in cues) and len(cues) >= 4
    assert cues[0][0] == 1 and abs(cues[-1][1] - 21) < 1e-6
    assert list(subtitle_cues([{"start": 0, "end": 1, "t": ""}], "t", "pt")) == []
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "x.vtt"
        write_subtitles([{"start": 3661.5, "end": 3662, "t": "a < b"}], "t", "pt", path)
        assert "01:01:01.500 --> 01:01:02.000\na &lt; b" in path.read_text("utf-8")
        assert "01:01:01,500 --> 01:01:02,000\na < b" in path.with_suffix(".srt").read_text("utf-8")


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
