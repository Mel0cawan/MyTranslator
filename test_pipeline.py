"""Rode com: .venv\\Scripts\\python test_pipeline.py"""
import tempfile
from pathlib import Path

import pipeline
from pipeline import MAX_SPEED, group_sentences, schedule, shorten, subtitle_cues, write_subtitles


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


def test_shorten_rewrites_only_lines_that_do_not_fit():
    sentences = [{"start": 0, "text": "a", "translation": "frase que cabe"},
                 {"start": 2, "text": "b", "translation": "frase comprida demais para o tempo"},
                 {"start": 4, "text": "c", "translation": "outra frase bem longa aqui"},
                 {"start": 6, "text": "d", "translation": "mais uma"}]
    replies = ["frase longa para o tempo", "x", "resposta maior que a frase original"]
    asked, replies = [], iter(replies)

    def fake_ollama(route, **body):
        if route == "chat":
            asked.append(body["messages"][-1]["content"])
            return {"message": {"content": next(replies)}}

    pipeline.ollama, real = fake_ollama, pipeline.ollama
    try:
        changed = shorten(sentences, [1.5, 3, 3, 3], 9, "pt", lambda f: None)
    finally:
        pipeline.ollama = real
    # a 1a cabe; a 3a foi cortada demais e a 4a voltou maior, então as duas ficam como estavam
    assert changed == [1] and len(asked) == 3
    assert [s["translation"] for s in sentences[1:]] == [
        "frase longa para o tempo", "outra frase bem longa aqui", "mais uma"]
    assert "Rewrite with about 4 words." in asked[0]  # 6 palavras * (2 s livres * 1.1 / 3 s de fala)


def test_organize_renames_reorders_and_moves_lessons():
    import json
    import app
    from fastapi import HTTPException
    with tempfile.TemporaryDirectory() as folder:
        app.VIDEOS, real = Path(folder), app.VIDEOS
        try:
            for i, (name, course) in enumerate([("a", "A"), ("b", "A"), ("c", "A"), ("x", "B"), ("s", "")]):
                (app.VIDEOS / name).mkdir()
                app.jobs[name] = {"id": name, "name": name, "course": course, "order": app.next_order(course), "created": i}
            try:
                app.organize([app.Lesson(id="a", name="novo", course="C"), app.Lesson(id="b", name=" ", course="C")])
                raise AssertionError("aceitou aula sem nome")
            except HTTPException as e:
                assert e.status_code == 422 and app.jobs["a"]["name"] == "a"  # nada foi salvo
            # curso A vira C, com a ordem invertida, e a aula b vai para o fim do curso B
            app.organize([app.Lesson(id="c", name=" Intro ", course="C"), app.Lesson(id="b", name="b", course="B"),
                          app.Lesson(id="a", name="a", course="C")])
            assert [(j["course"], j["name"]) for j in app.list_videos()] == [
                ("B", "x"), ("B", "b"), ("C", "Intro"), ("C", "a"), ("", "s")]
            assert json.loads((app.VIDEOS / "c" / "job.json").read_text("utf-8"))["name"] == "Intro"
        finally:
            app.VIDEOS = real
            app.jobs.clear()


def test_link_errors_explain_protected_sites():
    from pipeline import link_error
    udemy = link_error("https://www.udemy.com/course/x/learn/lecture/1", "ERROR: [udemy:course] course: Unable to extract course id", "abrir")
    assert udemy.startswith("A Udemy não deixa programas baixarem")
    assert "DRM" in link_error("https://site.com/v", "ERROR: [generic] This video is DRM protected", "baixar")
    assert "pede login" in link_error("https://youtu.be/x", "ERROR: [youtube] x: Private video. Sign in if you've been granted access", "abrir")
    assert "pede login" in link_error("https://site.com/v", "ERROR: Unable to download webpage: HTTP Error 403: Forbidden", "abrir")
    other = link_error("https://notudemy.com/v", "ERROR: Unsupported URL: https://notudemy.com/v", "abrir")  # domínio parecido não conta
    assert other.startswith("Não foi possível abrir esse link.") and "Unsupported URL" in other


def test_live_cuts_at_pauses_with_3_to_6_seconds_of_speech():
    from live import RATE, chunk_end
    s = lambda a, b: {"start": int(a * RATE), "end": int(b * RATE)}  # trecho com fala, em segundos
    assert chunk_end([], 5 * RATE) is None
    assert chunk_end([s(0, 1), s(1.4, 2.5)], int(2.5 * RATE)) is None  # ainda falando, menos de 3 s
    # a pausa em 1 s deixaria um pedaço curto demais; a de 3,5 s serve; o último trecho ainda não terminou
    assert chunk_end([s(0, 1), s(1.4, 3.5), s(3.9, 4.2)], int(4.2 * RATE)) == int(3.5 * RATE)
    assert chunk_end([s(0, 3.2), s(3.6, 5.5), s(5.9, 7)], 7 * RATE) == int(5.5 * RATE)  # a mais tardia até 6 s
    # frase curta: aparece depois de 0,8 s de silêncio, sem esperar mais fala
    assert chunk_end([s(0.5, 1.5)], int(2.2 * RATE)) is None
    assert chunk_end([s(0.5, 1.5)], int(2.4 * RATE)) == int(1.5 * RATE)
    # fala corrida além de 6 s: a última pausa antes disso; sem pausa nenhuma, corta em 6 s
    assert chunk_end([s(0, 2), s(2.3, 7)], 7 * RATE) == 2 * RATE
    assert chunk_end([s(1, 7.5)], int(7.5 * RATE)) == 7 * RATE


def test_live_joins_a_piece_that_stops_mid_sentence_with_the_next():
    from live import join
    assert join("", "This is a full sentence.") == ("This is a full sentence.", "")
    assert join("", "So what we are going to do") == ("", "So what we are going to do")
    assert join("So what we are going to do", "is open the settings.") == (
        "So what we are going to do is open the settings.", "")
    assert join("first part", "second part") == ("first part second part", "")  # espera só um pedaço
    assert join("half a sentence", "") == ("half a sentence", "")  # silêncio solta o que esperava
    assert join("", "") == ("", "")


def test_live_names_the_program_it_listens_to():
    import os
    from live import program_name
    assert program_name(os.getpid()) == "Python"  # a descrição do .exe, como o Windows mostra
    assert program_name(999999) == "Programa 999999"  # nenhum processo tem número ímpar


def test_live_mode_is_refused_while_a_video_uses_the_gpu():
    import app
    from fastapi import HTTPException
    try:
        app.live_start("pt", -1)
        raise AssertionError("aceitou programa inválido")
    except HTTPException as e:
        assert e.status_code == 422
    with app.gpu:  # o worker segura a placa enquanto traduz um vídeo
        try:
            app.live_start("pt")
            raise AssertionError("ligou com a placa ocupada")
        except HTTPException as e:
            assert e.status_code == 409 and "traduzido" in e.detail and not app.live["on"]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
