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


def test_schedule_borrows_only_available_silence_and_keeps_a_breath():
    starts, durations = [0.5, 2, 4], [1.7, 0.7, 1]
    plan = schedule(starts, durations, 5)
    assert all(abs(speed - 1) < 1e-8 for _, speed in plan)
    assert all(abs(at - start) <= pipeline.SYNC_MARGIN + 1e-8 for (at, _), start in zip(plan, starts))
    assert plan[1][0] - (plan[0][0] + durations[0]) >= pipeline.BREATH - 1e-8
    assert plan[2] == (4, 1.0)
    # Sem folga, duas falas seguidas não devem atrasar a terceira para abrir uma pausa.
    tight = schedule([0, 1, 2], [MAX_SPEED] * 3, 3)
    assert tight == [(0, MAX_SPEED), (1, MAX_SPEED), (2, MAX_SPEED)]


def test_voice_gain_is_bounded_and_fades_only_the_edges():
    import numpy as np
    def adjusted(level):
        pcm = np.full(pipeline.RATE, level, dtype="<i2")
        result = np.frombuffer(pipeline.balance_voice(pcm.tobytes()), dtype="<i2")
        assert len(result) == len(pcm) and result[0] == result[-1] == 0
        return int(result[len(result) // 2])
    assert adjusted(0) == 0
    assert 1000 < adjusted(1000) <= 1585
    assert 6300 < adjusted(10000) < 10000
    assert adjusted(-32768) >= -30000


def test_voice_timing_uses_recorded_samples_and_leaves_intro_audible():
    import wave
    import numpy as np
    from unittest.mock import patch
    rate = pipeline.RATE
    lines = [{"start": 1, "end": 1.9, "translation": "Primeira"},
             {"start": 2, "end": 2.9, "translation": "Segunda"}]
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        (folder / "0.pcm").write_bytes(b"\x00\x10" * (rate * 2))
        (folder / "1.pcm").write_bytes(b"\x00\x10" * (rate // 2))
        # A saída do ajuste ultrapassa o instante previsto para a segunda frase.
        with patch.object(pipeline, "ffmpeg", return_value=b"\x00\x10" * (rate * 2)):
            timed = pipeline.build_voice_track(lines, folder, 4, folder)
        assert timed[0]["end"] == timed[1]["start"] > 2
        assert lines[1]["start"] == 2
        with wave.open(str(folder / "voice.wav")) as voice:
            assert timed[-1]["end"] == voice.getnframes() / rate
        with wave.open(str(folder / "volume.wav")) as background:
            level = np.frombuffer(background.readframes(5000), "<i2") / 32767
            assert level[0] > 0.99 and level[1000] < 0.06 and level[4500] > 0.99


def test_legacy_video_uses_existing_subtitles_when_dubbed_track_is_missing():
    from unittest.mock import patch
    import app
    with tempfile.TemporaryDirectory() as tmp, patch.multiple(
        app, VIDEOS=Path(tmp), jobs={"v": {"name": "Teste", "target": "pt"}}
    ):
        folder = Path(tmp) / "v"
        folder.mkdir()
        for suffix in ("srt", "vtt"):
            original, dubbed = folder / f"translated.{suffix}", folder / f"dubbed.{suffix}"
            original.touch()
            assert app.get_file("v", dubbed.name).path == original
            dubbed.touch()
            assert app.get_file("v", dubbed.name).path == dubbed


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
    assert "Rewrite with about 5 words." in asked[0]  # usa também 140 ms da pausa anterior


def test_restore_preserves_files_and_resumes_only_valid_pending_jobs():
    import json
    import queue
    from unittest.mock import patch
    import app

    with tempfile.TemporaryDirectory() as tmp, patch.multiple(
        app, VIDEOS=Path(tmp), jobs={}, todo=queue.Queue(), restore_warnings=[]
    ), patch.object(app.logging, "warning"):
        root = Path(tmp)
        (root / "backup").mkdir()
        (root / "backup" / "aula.txt").write_text("original")
        missing = "a" * 32
        (root / missing).mkdir()
        (root / missing / "source").write_bytes(b"video")
        for i, (name, status) in enumerate([("z", "processing"), ("a", "queued"),
                                             ("ok", "ready"), ("failed", "error")]):
            job = dict(id=name, name=name, target="pt", voice="f", created=i, status=status)
            (root / name).mkdir()
            (root / name / "job.json").write_text(json.dumps(job))
        invalid = {"broken": "{", "empty": "[]", "wrong": json.dumps(job),
                   "bad-order": json.dumps(dict(job, id="bad-order", order="x")),
                   "bad-number": json.dumps(dict(job, id="bad-number", total=float("nan")))}
        for name, content in invalid.items():
            (root / name).mkdir()
            (root / name / "job.json").write_text(content)

        def snapshot():
            return {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}

        before = snapshot()
        app.restore()
        assert snapshot() == before
        assert set(app.recovery_warnings()) == set(invalid) | {missing}
        assert [j["status"] for j in app.list_videos()] == ["queued", "queued", "ready", "error"]
        assert [app.todo.get_nowait(), app.todo.get_nowait()] == ["z", "a"]
        assert app.todo.empty()
        assert app.jobs["z"]["course"] == "" and app.jobs["z"]["order"] == 0


def test_failed_queue_write_never_publishes_or_loses_a_job():
    import queue
    from unittest.mock import patch
    from fastapi import HTTPException
    import app

    old = {"id": "old", "status": "error", "error": "interrompida", "name": "Original", "course": ""}
    with patch.multiple(app, jobs={"old": old}, todo=queue.Queue()), \
            patch.object(app, "save_job", side_effect=OSError("disk full")):
        for action in (lambda: app.enqueue({"id": "new"}), lambda: app.retry("old"),
                       lambda: app.organize([app.Lesson(id="old", name="Nova", course="")])):
            try:
                action()
                raise AssertionError("aceitou uma gravação que falhou")
            except HTTPException as error:
                assert error.status_code == 507
        assert set(app.jobs) == {"old"} and app.todo.empty()
        assert old["status"] == "error" and old["error"] == "interrompida" and old["name"] == "Original"


def test_cancelled_job_never_runs_after_waiting_for_gpu():
    from contextlib import contextmanager
    from unittest.mock import Mock, patch
    import app

    @contextmanager
    def wait_for_gpu():
        app.delete("job")
        yield

    pending, process = Mock(), Mock()
    pending.get.side_effect = ["job", StopIteration]
    with tempfile.TemporaryDirectory() as tmp, patch.multiple(
        app, VIDEOS=Path(tmp), gpu=wait_for_gpu(), jobs={"job": {"id": "job", "status": "queued"}},
        todo=pending, RUN={"video": process}
    ):
        (Path(tmp) / "job").mkdir()
        try:
            app.worker()
        except StopIteration:
            pass
        process.assert_not_called()
        assert not app.jobs and not (Path(tmp) / "job").exists()


def test_worker_continues_after_save_failure():
    from unittest.mock import Mock, patch
    import app

    jobs = {name: {"id": name, "status": "queued"} for name in ("first", "next")}
    pending = Mock()
    pending.get.side_effect = ["first", "next", StopIteration]
    with patch.multiple(app, jobs=jobs, todo=pending, RUN={"video": Mock()}), \
            patch.object(app, "save_job", side_effect=[OSError("disk full"), None]), \
            patch.object(app.logging, "exception"):
        try:
            app.worker()
        except StopIteration:
            pass
    assert jobs["first"]["status"] == "error"
    assert jobs["next"]["status"] == "ready"


def test_video_resumes_translation_with_previous_context():
    import json
    from unittest.mock import patch

    data = {"language": "en", "sentences": [{"text": str(i)} for i in range(13)]}
    calls = []

    def fake(text, previous, target):
        calls.append(text)
        assert [p["translation"] for p in previous] == [
            f"PT {i}" for i in range(max(0, int(text) - 4), int(text))]
        if len(calls) == 12:
            raise InterruptedError
        return "PT " + text

    with tempfile.TemporaryDirectory() as tmp, patch.object(pipeline, "translate_line", fake):
        path = Path(tmp) / "transcript.json"
        try:
            pipeline.translate(data, "pt", path, lambda f: None)
        except InterruptedError:
            pass
        saved = json.loads(path.read_text("utf-8"))
        assert sum("translation" in s for s in saved["sentences"]) == 10
        progress = []
        pipeline.translate(saved, "pt", path, progress.append)
        assert calls[12:] == ["10", "11", "12"]
        assert progress == [11 / 13, 12 / 13, 1]
        assert json.loads(path.read_text("utf-8"))["sentences"][-1]["translation"] == "PT 12"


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


def test_translation_memory_is_scoped_and_requires_identical_context():
    from unittest.mock import patch
    history = [{"text": "The account", "translation": "A conta"}]
    with patch.object(pipeline, "translation_request", side_effect=["A", "B", "C", "D", "E", "F"]) as ask:
        with pipeline.translation_session():
            assert pipeline.translate_line("Open", history, "pt") == "A"
            assert pipeline.translate_line("Open", history, "pt") == "A"
            history[0]["translation"] = "O cadastro"
            assert pipeline.translate_line("Open", history, "pt") == "B"
            assert pipeline.translate_line("Open", [], "pt") == "C"
            assert pipeline.translate_line("Open", [], "pt", "sign") == "D"
            assert pipeline.translate_line("Open", [], "es") == "E"
        with pipeline.translation_session():
            assert pipeline.translate_line("Open", [], "pt") == "F"
        assert ask.call_count == 6


def test_image_translation_memory_and_idle_timeout():
    import json
    from unittest.mock import patch
    requests = []

    def send(request, timeout):
        import io
        requests.append(json.loads(request.data))
        return io.BytesIO(b'{"message":{"content":"Oi"}}')

    with patch.object(pipeline.urllib.request, "urlopen", send):
        with pipeline.translation_session():
            for source in ("en", "en", "es"):
                assert pipeline.translate_plain("Hey", source, "pt") == "Oi"
        assert len(requests) == 2
        assert all(r["keep_alive"] == "45s" and r["options"]["num_gpu"] == 16 for r in requests)
        pipeline.translate_line("Hey", [], "pt")
        assert "keep_alive" not in requests[-1]  # ao vivo


def test_duplicate_voice_clips_are_synthesized_once_and_resumed():
    import asyncio
    from unittest.mock import patch
    import edge_tts
    calls, progress = [], []

    class Voice:
        def __init__(self, text, voice):
            calls.append(text)
            self.data = text.encode()

        async def stream(self):
            await asyncio.sleep(0)
            yield {"type": "audio", "data": self.data}

    with tempfile.TemporaryDirectory() as tmp, patch.object(edge_tts, "Communicate", Voice), \
            patch.object(pipeline, "ffmpeg", side_effect=lambda *a, stdin: stdin):
        folder = Path(tmp)
        (folder / "2.pcm").write_bytes(b"saved")
        texts = ["a", "b", "old", "a", "old", "c", "d", "e"]
        asyncio.run(pipeline.speak(texts, "voice", folder, progress.append))
        assert sorted(calls) == list("abcde")
        assert [(folder / f"{i}.pcm").read_bytes() for i in range(len(texts))] == [
            b"a", b"b", b"saved", b"a", b"saved", b"c", b"d", b"e"]
        assert progress == sorted(progress) and progress[-1] == 1


def test_translation_retries_lost_details_and_preserves_context_on_first_attempt():
    from unittest.mock import patch
    previous = [{"text": "Ready?", "translation": "Tudo pronto?"}]
    text = "Wait 1.5 seconds, then run `npm run build`."
    for bad in ["Espere 15 segundos e rode npm run build.", "Aguarde 1,5 segundos.",
                "Okay, understood. Let's begin.", "", "<text>1,5 npm run build</text>"]:
        replies = [{"message": {"content": bad}},
                   {"message": {"content": '{"translation":"Espere [X1] segundos e rode [X2]."}'}}]
        with patch.object(pipeline, "ollama", side_effect=replies) as chat:
            assert pipeline.translate_line(text, previous, "pt") == "Espere 1.5 segundos e rode `npm run build`."
            first, second = [call.kwargs for call in chat.call_args_list]
            assert first["messages"][2]["content"] == "Tudo pronto?"
            assert first["messages"][-1]["content"].endswith(f"<text>\n{text}\n</text>")
            assert len(second["messages"]) == 2 and second["format"] == pipeline.TRANSLATION
            assert "Wait [X1] seconds, then run [X2]." in second["messages"][-1]["content"]


def test_translation_avoids_unnecessary_calls_and_rejects_truncated_text():
    from unittest.mock import patch
    with patch.object(pipeline, "ollama") as chat:
        for text in ("...", "42", "https://example.org/x", "`npm run build`"):
            assert pipeline.translate_line(text, [], "pt") == text
        chat.assert_not_called()
        chat.return_value = {"message": {"content": "Aguarde 1,5 segundos."}}
        assert pipeline.translate_line("Wait 1.5 seconds.", [], "pt") == "Aguarde 1,5 segundos."
        assert chat.call_count == 1
        chat.return_value = {"message": {"content": '{"translation":"Aguarde"}'}, "done_reason": "length"}
        try:
            pipeline.translate_line("Wait here.", [], "pt", "document")
            raise AssertionError("aceitou resposta truncada")
        except pipeline.IncompleteTranslation:
            pass
        assert pipeline.translate_line("Wait here.", [], "pt", "comic") == "Wait here."


def test_translation_preserves_values_and_exact_links():
    assert pipeline.preserves_details("Set to -1.5", "Defina como −1,5")
    assert not pipeline.preserves_details("Set to -1.5", "Defina como 1,5")
    assert not pipeline.preserves_details("Run --test", "Rode --testing")
    assert not pipeline.preserves_details("Go to https://example.org/a", "Abra https://example.org/abc")
    assert pipeline.preserves_details("Use https://example.org/a.", "Acesse https://example.org/a!")


def test_shortening_keeps_numbers_negation_and_code():
    from unittest.mock import patch
    original = "Não espere 30 segundos para rodar `npm run build`."
    for bad in ("Espere 30 segundos e rode npm run build.", "Não espere 3 s para rodar npm run build.",
                "Não espere 30 segundos para compilar."):
        lines = [{"text": "Don't wait 30 seconds to run `npm run build`.", "start": 0, "translation": original}]
        with patch.object(pipeline, "ollama", return_value={"message": {"content": bad}}):
            assert shorten(lines, [5], 3, "pt", lambda f: None) == []
            assert lines[0]["translation"] == original


def test_empty_translation_is_retried_without_context_and_loses_quotes():
    replies, calls = iter(['{"translation": ""}', '{"translation": "\\"O gato comeu a chave!\\""}']), []
    real = pipeline.ollama
    pipeline.ollama = lambda route, **body: calls.append(len(body["messages"])) or {"message": {"content": next(replies)}}
    try:
        previous = [{"text": "Where are my keys?", "translation": "Cadê minhas chaves?"}]
        assert pipeline.translate_line("猫が鍵を食べた！", previous, "pt", "comic") == "O gato comeu a chave!"
        assert calls == [4, 2]  # com o balão anterior, depois sozinho
    finally:
        pipeline.ollama = real


def test_only_a_loaded_model_is_unloaded():
    import json
    calls, models = [], [["translategemma:12b"], []]

    class Reply:
        def __init__(self, models):
            self.models = models
        def __enter__(self):
            return self
        def __exit__(self, *a):
            pass
        def read(self, *a):
            return json.dumps({"models": [{"name": m} for m in self.models]}).encode()
    real = pipeline.ollama, pipeline.urllib.request.urlopen
    pipeline.ollama = lambda route, **body: calls.append(body["model"])
    pipeline.urllib.request.urlopen = lambda url, timeout: Reply(models.pop(0) if models else [])
    try:
        pipeline.unload("translategemma:12b")  # aberto: pede para sair e espera
        pipeline.unload("translategemma:12b")  # fechado: pedir abriria o modelo
        assert calls == ["translategemma:12b"]
    finally:
        pipeline.ollama, pipeline.urllib.request.urlopen = real


def test_json_that_never_closes_is_asked_again_as_plain_text():
    import urllib.error

    def fake(route, **body):
        if "format" in body or "Hello" in body["messages"][-1]["content"]:  # o Ollama corta a resposta sem fim
            raise urllib.error.HTTPError("", 500, "Internal Server Error", {}, None)
        return {"message": {"content": "“Que força, hein?”"}}
    real, pipeline.ollama = pipeline.ollama, fake
    try:
        assert pipeline.translate_line("The orfe force!!", [], "pt", "comic") == "Que força, hein?"
        try:
            pipeline.translate_line("Hello", [], "pt", "video")  # vídeo não pede JSON: o erro continua erro
            raise AssertionError("engoliu o erro")
        except urllib.error.HTTPError:
            pass
    finally:
        pipeline.ollama = real


def test_lines_join_only_inside_the_same_bubble_or_on_the_same_background():
    from images import group

    def line(rect, bubble=None, bg=(255, 255, 255), angle=0, ink=(0, 0, 0)):
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        return {"rect": rect, "thick": min(w, h), "length": w, "tall": h, "bubble": bubble, "bg": bg, "angle": angle, "ink": ink}
    purple, teal = (170, 145, 200), (130, 160, 185)
    lines = [line([400, 167, 471, 202], 7), line([405, 120, 420, 150], 7),  # "I" e "win..." no mesmo balão
             line([0, 0, 276, 281]),  # efeito gigante ao lado do balão
             line([60, 300, 200, 320]), line([70, 324, 190, 344]),  # duas linhas de narração, uma embaixo da outra
             line([60, 350, 400, 420]),  # texto bem maior logo abaixo: outro bloco
             line([560, 300, 770, 373], bg=purple),  # placa roxa colada numa placa azul: placas diferentes
             line([800, 300, 980, 390], bg=teal), line([815, 395, 940, 428], bg=teal),  # "OPEN" e "FOR PRIZE"
             line([560, 440, 700, 470], angle=20), line([560, 474, 700, 504]),  # inclinações diferentes
             # legenda de meme sobre foto: o fundo muda atrás de cada linha, a letra branca é a mesma
             line([1000, 600, 1300, 640], bg=(90, 90, 90), ink=(250, 250, 250)),
             line([1020, 645, 1280, 685], bg=(160, 150, 140), ink=(250, 250, 250)),
             line([1050, 690, 1250, 730], bg=(60, 70, 60), ink=(250, 250, 250)),
             # título no meio e dois rótulos lado a lado logo abaixo, cada um de um lado
             line([364, 1016, 700, 1065]), line([80, 1116, 357, 1167]), line([612, 1117, 896, 1167])]
    blocks = sorted(sorted(l["rect"] for l in members) for members in group(lines))
    assert blocks == sorted([[[0, 0, 276, 281]], [[60, 300, 200, 320], [70, 324, 190, 344]], [[60, 350, 400, 420]],
                      [[400, 167, 471, 202], [405, 120, 420, 150]], [[560, 300, 770, 373]], [[560, 440, 700, 470]],
                      [[560, 474, 700, 504]], [[800, 300, 980, 390], [815, 395, 940, 428]],
                      [[1000, 600, 1300, 640], [1020, 645, 1280, 685], [1050, 690, 1250, 730]],
                      [[364, 1016, 700, 1065]], [[80, 1116, 357, 1167]], [[612, 1117, 896, 1167]]])


def test_bubble_text_and_drawn_text_are_erased_without_touching_the_art():
    import numpy as np
    from PIL import Image, ImageDraw, ImageFont
    from images import COMIC, FONTS, draw_page, find_blocks
    page = Image.new("RGB", (700, 500), "white")
    pen = ImageDraw.Draw(page)
    pen.rectangle((400, 320, 470, 480), fill="black")  # o desenho: uma sombra grossa que entra um pouco no efeito
    pen.ellipse((470, 60, 680, 220), fill="white", outline="black", width=4)
    font = ImageFont.truetype(str(FONTS / COMIC), 26)
    pen.text((575, 125), "WHERE ARE", font=font, fill="black", anchor="mm")
    pen.text((575, 158), "MY KEYS?", font=font, fill="black", anchor="mm")
    effect = Image.new("RGBA", (420, 170))
    ImageDraw.Draw(effect).text((10, 0), "BOOM", font=ImageFont.truetype(str(FONTS / "arialbd.ttf"), 140), fill="black")
    effect = effect.rotate(20, expand=True)
    page.paste(effect, (0, 150), effect)
    blocks = find_blocks(page)
    assert sorted(b["where"] for b in blocks) == ["bubble", "free"], blocks
    for b in blocks:
        b["translation"] = "CADÊ MINHAS CHAVES?" if b["where"] == "bubble" else "BUM"
    before, after = np.asarray(page), np.asarray(draw_page(page, blocks, "pt"))
    assert (after[340:480, 400:471] == 0).all()  # a sombra não foi apagada junto com as letras
    assert (after[140, 470:476] < 80).any() and (after[140, 675:681] < 80).any()  # o contorno do balão continua
    bubble = after[90:190, 500:650]
    assert (bubble < 100).any() and not np.array_equal(bubble, before[90:190, 500:650])  # o texto foi trocado


def test_text_follows_both_parts_of_an_l_shaped_panel_and_fills_an_oval_once():
    import cv2
    import numpy as np
    from images import text_areas
    panel = np.zeros((410, 189), np.uint8)
    panel[0:276, 74:189] = 1  # parte de cima, à direita
    panel[126:410, 0:109] = 1  # parte de baixo, à esquerda
    top, bottom = text_areas(panel)
    assert top[1] < bottom[1] and top[0] > bottom[0] and min(top[2], bottom[2]) > 60
    for cx, cy, w, h in (top, bottom):
        assert panel[int(cy - h / 2):int(cy + h / 2), int(cx - w / 2):int(cx + w / 2)].all()
    oval = np.zeros((200, 300), np.uint8)
    cv2.ellipse(oval, (150, 100), (140, 90), 0, 0, 360, 1, -1)
    (cx, cy, w, h), = text_areas(oval)
    assert w > 150 and h > 90 and oval[int(cy - h / 2):int(cy + h / 2), int(cx - w / 2):int(cx + w / 2)].all()


def test_truncated_image_revision_does_not_replace_the_complete_draft():
    from unittest.mock import patch
    from images import pick
    with patch.object(pipeline, "ollama", return_value={"message": {"content": "O gato"}, "done_reason": "length"}):
        revision = pipeline.translate_plain("The cat ran away", "en", "pt")
        assert pick("The cat ran away", "O gato fugiu", revision) == "O gato fugiu"


def test_image_translator_gets_its_exact_prompt_and_loses_quotes():
    asked = []

    def fake_ollama(route, timeout=300, **body):
        asked.append(body)
        return {"message": {"content": '"Por que isso parece tão bravo?"\n'}}

    pipeline.ollama, real = fake_ollama, pipeline.ollama
    try:
        translation = pipeline.translate_plain("why dis look so mad", "en", "pt")
    finally:
        pipeline.ollama = real
    assert translation == "Por que isso parece tão bravo?"
    prompt = asked[0]["messages"][0]["content"]
    assert asked[0]["model"] == pipeline.IMAGE_TRANSLATOR and len(asked[0]["messages"]) == 1
    assert prompt.startswith("You are a professional English (en) to Brazilian Portuguese (pt-BR) translator.")
    assert prompt.endswith("into Brazilian Portuguese:\n\n\nwhy dis look so mad")

    # interjeição curta: ele lista alternativas, e fica a primeira
    pipeline.ollama = lambda route, timeout=300, **body: {"message": {"content": "Hein? Ou: Como? Ou: O quê?"}}
    try:
        assert pipeline.translate_plain("Huh?", "en", "pt") == "Hein?"
        assert pipeline.translate_plain("Note: open", "en", "pt") == "Hein? Ou: Como? Ou: O quê?"  # ":" do original fica
        pipeline.ollama = lambda route, timeout=300, **body: {"message": {"content": "- obrigado(a)"}}
        assert pipeline.translate_plain("-thank u", "en", "pt") == "- obrigado"
        pipeline.ollama = lambda route, timeout=300, **body: {"message": {"content": "Que transtorno.\nQue saco.\n"}}
        assert pipeline.translate_plain("WHAT A PAIN IN THE ASS.", "en", "pt") == "Que transtorno."
    finally:
        pipeline.ollama = real


def test_pages_are_decoded_on_demand_in_natural_order():
    import zipfile
    from unittest.mock import patch
    from PIL import Image
    import images

    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with zipfile.ZipFile(folder / "source-0", "w") as archive:
            for n in (10, 2):
                archive.writestr(f"{n}.png", images.png(Image.new("RGB", (3, 3), (n, 0, 0))))
        with patch.object(images, "open_image", wraps=images.open_image) as decode:
            pages = images.load_pages(folder)
            assert next(pages).getpixel((0, 0)) == (2, 0, 0)
            assert decode.call_count == 1
            assert [page.getpixel((0, 0)) for page in pages] == [(10, 0, 0)]


def test_every_page_is_read_before_the_first_translation():
    import json
    import zipfile
    from PIL import Image
    import images

    def run(better, draft="É pornô!"):
        log = []
        fakes = {
            "find_blocks": lambda image: [{"sure": 1.0, "ocr": "", "where": "free", "box": [0, 0, 10, 10]}],
            "read_text": lambda image, block: (log.append("read") or ("THIS IS PORN!", "sign")),
            "reading_order": lambda blocks, height, direction: blocks,
            "has_model": lambda name: True,
            "source_language": lambda texts: (log.append(f"language of {len(texts)}") or "en"),
            "translate_line": lambda text, previous, target, kind: (log.append(f"draft {kind}") or draft),
            "translate_plain": lambda text, source, target: (log.append("better") or better()),
            "draw_page": lambda image, blocks, target: (log.append("draw") or image),
        }
        real = {name: getattr(images, name) for name in fakes}
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            for n in (1, 2):
                Image.new("RGB", (20, 20), "white").save(folder / f"original-{n}.png")
            (folder / "pages.json").write_text(json.dumps({"count": 2, "pages": {}}))
            for name, fake in fakes.items():
                setattr(images, name, fake)
            try:
                images.translate_images(folder, {"target": "pt"}, lambda *a, **k: None)
            finally:
                for name, function in real.items():
                    setattr(images, name, function)
            data = json.loads((folder / "pages.json").read_text("utf-8"))
            with zipfile.ZipFile(folder / "translated.cbz") as book:
                assert book.namelist() == ["0001.png", "0002.png"]
                assert book.read("0002.png") == (folder / "translated-2.png").read_bytes()
        assert data["read"] == {} and data["source"] == "en"
        return log, [b["translation"] for n in ("1", "2") for b in data["pages"][n]]

    # o Gemma lê e traduz tudo, e só então o TranslateGemma traduz; placa em maiúsculas continua assim
    log, translations = run(lambda: "Isto é pornô!")
    assert log == ["read", "read", "language of 2", "draft sign", "draft sign", "better", "better", "draw", "draw"]
    assert translations == ["ISTO É PORNÔ!", "ISTO É PORNÔ!"]

    # o modelo grande não abre (falta memória de vídeo): fica a tradução do Gemma, sem tentar de novo
    def broken():
        raise OSError("HTTP Error 500")
    log, translations = run(broken)
    assert log[5:] == ["better", "draw", "draw"]
    assert translations == ["É PORNÔ!", "É PORNÔ!"]

    # nome curto que o Gemma deixou igual: fica o dele, sem esperar o TranslateGemma
    log, translations = run(lambda: "ISTO É PORNÔ!", draft="THIS IS PORN!")
    assert "better" not in log and translations == ["THIS IS PORN!", "THIS IS PORN!"]


def test_the_better_translation_is_kept_unless_it_is_a_name_untranslated_or_rambling():
    from images import pick
    assert pick("Level 12", "Nível 12", "Nível 2") == "Nível 12"
    assert pick("why dis look so mad", "Por que isso tá tão mal?", "Por que você parece tão bravo?") \
        == "Por que você parece tão bravo?"
    assert pick("TACHYON!", "TACHYON!", "TÁCHION!") == "TACHYON!"  # o Gemma viu que é nome
    assert pick("CAT", "GATO", "CAT") == "GATO"  # o TranslateGemma não traduziu
    assert pick("U=ma2", "U=ma2", "U = aceleração gravitacional ao quadrado") == "U=ma2"
    assert pick("きしゃきキャン", "Piu piu", "Desculpe, não consigo encontrar informações sobre kishaki kan. "
                "Poderia me dar mais contexto sobre o que isso significa?") == "Piu piu"
    assert pick("敬愛するアネゴと最愛のオルと踊れることを", "x", "Poder dançar com a irmã que eu admiro e a Orl que eu amo") \
        == "Poder dançar com a irmã que eu admiro e a Orl que eu amo"  # japonês fica mais longo traduzido
    assert pick("Huh?", "Hã?", None) == "Hã?"
    # frase que o Gemma devolveu igual: não é nome, ele só não traduziu
    assert pick("PÚBLICA ESTA DATAKU HELIOS SI VES", "PÚBLICA ESTA DATAKU HELIOS SI VES",
                "SE VOCÊ VIR ESTE DATAKU HELIOS, PUBLIQUE-O") == "SE VOCÊ VIR ESTE DATAKU HELIOS, PUBLIQUE-O"


def test_all_caps_comic_text_is_translated_in_sentence_case():
    from images import sentence_case
    assert sentence_case("MEANWHILE, AT THE OLD LIGHTHOUSE... WHO IS THERE?") == "Meanwhile, at the old lighthouse... Who is there?"


def test_manga_direction_is_independent_of_page_bands_and_signs():
    from images import reading_order
    a = dict(box=[10, 34, 80, 84], text="Hello")
    b = dict(box=[120, 42, 200, 92], text="Hi")
    c = dict(box=[140, 100, 210, 132], text="Later")
    assert reading_order([b, c, a], 1000) == [a, b, c]
    assert reading_order([a, c, b], 1000, "rtl") == [b, a, c]
    b["text"], c["kind"] = "こんにちは", "sign"
    assert reading_order([a, c, b], 1000) == [b, a, c]
    assert reading_order([a, c, b], 1000, "ltr") == [a, b, c]


def test_tiny_sign_is_bounded_and_japanese_punctuation_stays_with_text():
    from PIL import Image, ImageFont
    from images import FONTS, SIGN, wrap, write
    plan = {"areas": [((50, 50), 44, 24)], "angle": 0, "ink": (255, 255, 255), "outline": (100, 100, 100)}
    page = Image.new("RGB", (100, 100))
    write(page, "EXTRAORDINARIAMENTE", plan, FONTS / SIGN, 22, 30, False)
    left, top, right, bottom = page.getbbox()
    assert 28 <= left < right <= 72 and 38 <= top < bottom <= 62
    font = ImageFont.truetype(str(FONTS / "YuGothB.ttc"), 20)
    lines = wrap("日本語。", font, font.getlength("日本語"), True)
    assert "".join(lines) == "日本語。" and not lines[-1].startswith("。")


def test_document_markers_fall_back_without_losing_format_or_context():
    import documents
    from unittest.mock import patch
    with patch.object(documents, "translate_line", side_effect=["Clique aqui", "Clique", "aqui"]) as ask, \
            patch.object(documents, "ollama", return_value={"message": {"content": "Frase ⟦S⟧ diferente"}}):
        assert documents.translate_parts(["Click ", "here"], [], "pt") == ["Clique", "aqui"]
        assert ask.call_args.args[1] == [{"text": "Click", "translation": "Clique"}]
    with patch.object(documents, "translate_line", return_value="Ela estava certa.") as ask, \
            patch.object(documents, "ollama", return_value={"message": {"content": "Ela estava ⟦S⟧ certa."}}):
        assert documents.translate_parts(["She was ", "right."], [], "pt") == ["Ela estava", "certa."]
        assert ask.call_count == 1
    with patch.object(documents, "translate_line", side_effect=lambda text, *args: text) as ask:
        text = "One sentence. " * 200
        assert documents.translate_parts([text], [], "pt") == [text.strip()]
        assert ask.call_count > 1 and all(len(c.args[0]) <= documents.PASSAGE for c in ask.call_args_list)


def test_translation_shrinks_until_it_fits_the_bubble():
    from images import COMIC, FONTS, fit
    font, (lines,), line_height = fit("ONDE VOCÊ COLOCOU AS MINHAS CHAVES DE CASA?", [((0, 0), 160, 60)], FONTS / COMIC,
                                      30, False)
    assert font.size < 30 and len(lines) * line_height <= 60 and all(font.getlength(l) <= 160 for l in lines)
    font, (lines,), _ = fit("猫が鍵を食べた", [((0, 0), 40, 200)], FONTS / "YuGothB.ttc", 30, True)  # japonês quebra em letras
    assert len(lines) > 1 and all(font.getlength(l) <= 40 for l in lines)


def test_epub_spine_and_text_encoding_on_resume():
    import documents
    import zipfile
    from unittest.mock import patch
    from lxml import etree
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        with zipfile.ZipFile(folder / "book", "w") as book:
            book.writestr("META-INF/container.xml", '<container><rootfile full-path="O/content.opf"/></container>')
            book.writestr("O/content.opf", '<package xmlns="urn:opf"><manifest><item id="a" href="a%201.xhtml"/>'
                          '<item id="b" href="b.xhtml"/></manifest><spine><itemref idref="b"/>'
                          '<itemref idref="a"/></spine></package>')
        with zipfile.ZipFile(folder / "book") as book:
            pages = ["O/a 1.xhtml", "O/b.xhtml"]
            assert documents.chapter_order(book, pages, etree.XMLParser()) == pages[::-1]
        source, out = folder / "source", folder / "out"
        source.write_bytes("Hello\r\n\r\nWorld\r\n".encode("utf-8-sig"))
        with patch.object(documents, "translate_line", side_effect=["Olá", "Mundo", "Texto"]) as ask:
            for _ in range(2):
                documents.text(source, out, "pt", folder, lambda *a, **k: None)
                assert out.read_bytes() == "Olá\r\n\r\nMundo\r\n".encode("utf-8-sig")
            assert ask.call_count == 2
            source.write_text("Text")
            documents.text(source, out, "pt", folder, lambda *a, **k: None)
            assert out.read_text("utf-8") == "Texto"


def test_documents_come_back_in_the_same_format_with_every_paragraph_translated():
    import zipfile
    import docx
    import pymupdf
    import documents
    real, documents.translate_line = documents.translate_line, lambda text, previous, target, kind: f"PT {text}"
    release, documents.release_model = documents.release_model, lambda model: None
    try:
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)

            def run(ext, write):
                job = folder / ext.strip(".")
                job.mkdir()
                write(job / "source-0")
                documents.translate_document(job, {"ext": ext, "target": "pt"}, lambda *a, **k: None)
                return job / f"translated{ext}"

            out = run(".txt", lambda f: f.write_bytes("Hello world.\n\n  12  \n\nSecond paragraph\nwraps here.".encode()))
            assert out.read_text("utf-8") == "PT Hello world.\n\n12\n\nPT Second paragraph wraps here."

            def word(f):
                d = docx.Document()
                d.add_heading("Chapter one", 1)
                p = d.add_paragraph("Plain and ")
                p.add_run("bold").bold = True
                d.add_table(1, 1).cell(0, 0).text = "In a table"
                d.save(f)
            translated = docx.Document(run(".docx", word))
            assert [p.text for p in translated.paragraphs] == ["PT Chapter one", "PT Plain and bold"]
            assert translated.paragraphs[1].runs[1].bold and translated.paragraphs[1].runs[1].text == "bold"
            assert translated.tables[0].cell(0, 0).text == "PT In a table"

            def book(f):
                with zipfile.ZipFile(f, "w") as z:
                    z.writestr("mimetype", "application/epub+zip")
                    z.writestr("OEBPS/c1.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Title</h1>'
                               '<p>Some <em>nice</em> text<img src="a.png"/></p><div><p>Inner</p></div>'
                               '<p><a href="chapter.xhtml">Read</a> <code>code()</code></p></body></html>')
            with zipfile.ZipFile(run(".epub", book)) as z:
                assert z.namelist()[0] == "mimetype" and z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
                page = z.read("OEBPS/c1.xhtml").decode()
            assert "<h1>PT Title</h1>" in page and '<p>PT Some <em>nice</em> text<img src="a.png"/></p>' in page and "PT Inner" in page
            assert '<a href="chapter.xhtml">PT Read</a> <code>code()</code>' in page

            def pdf(f):
                d = pymupdf.open()
                page = d.new_page()
                page.insert_text((72, 72), "A sentence in English.", fontsize=12)
                page.insert_link({"kind": pymupdf.LINK_URI, "from": pymupdf.Rect(72, 59, 140, 77),
                                  "uri": "https://example.org/"})
                d.save(f)
            with pymupdf.open(run(".pdf", pdf)) as output:
                assert "PT A sentence in English." in " ".join(output[0].get_text().split())
                assert [link["uri"] for link in output[0].get_links()] == ["https://example.org/"]
            assert (folder / "pdf" / "translations.json").exists()  # o que já foi traduzido fica guardado para continuar
    finally:
        documents.translate_line = real
        documents.release_model = release


def test_pages_sent_together_are_split_by_size():
    import asyncio
    import app
    from fastapi import HTTPException

    class Upload:
        def __init__(self, *chunks):
            self.chunks = chunks

        async def stream(self):
            for chunk in self.chunks:
                yield chunk

    with tempfile.TemporaryDirectory() as folder:
        app.VIDEOS, real = Path(folder), app.VIDEOS
        try:
            job = asyncio.run(app.upload_files(Upload(b"abc", b"de", b"fg"), "image", "pt", "pag 1.png", "4,3", "rtl"))
            assert job["direction"] == "rtl"
            assert [(app.VIDEOS / job["id"] / f"source-{i}").read_bytes() for i in (0, 1)] == [b"abcd", b"efg"]
            for chunks, sizes in (((b"abc",), "4"), ((b"abcdef",), "4")):  # faltando ou sobrando
                try:
                    asyncio.run(app.upload_files(Upload(*chunks), "image", "pt", "x.png", sizes))
                    raise AssertionError("aceitou envio incompleto")
                except HTTPException as e:
                    assert e.status_code == 422
            assert len(list(app.VIDEOS.iterdir())) == 1  # o envio que falhou não deixou pasta
        finally:
            app.VIDEOS = real
            app.jobs.clear()
            while not app.todo.empty():
                app.todo.get()


def game_ocr(*rows):
    from types import SimpleNamespace
    return SimpleNamespace(
        boxes=[[(x, y), (r, y), (r, b), (x, b)] for x, y, r, b, _ in rows],
        txts=[row[-1] for row in rows], scores=[.98] * len(rows))


def test_game_groups_dialogue_without_joining_buttons():
    import gaming
    found = game_ocr((284, 70, 502, 114, "the station?"), (127, 67, 298, 116, "Where is"),
                     (15, 150, 130, 180, "New game"), (15, 192, 130, 222, "Continue"),
                     (310, 160, 518, 190, "We have to go back"),
                     (310, 197, 510, 227, "before sunrise."), (600, 190, 640, 208, "123"))
    lines = gaming.blocks(found, (700, 340))
    assert [line["text"] for line in lines] == ["Where is the station?", "New game",
                                                 "We have to go back before sunrise.", "Continue"]
    assert lines[0]["box"] == (127, 67, 502, 116)
    layer = gaming.paint((700, 340), [(lines[0], "Onde fica a estação?")], "pt")
    assert layer.getbbox() == (124, 65, 505, 118)
    assert layer.getpixel((0, 0))[3] == 0


def test_game_motion_repairs_only_recent_local_ocr_losses():
    import gaming
    from collections import deque
    history = deque(maxlen=3)
    def scan(text, y=30):
        item = dict(text=text, line=40, box=(50, y, 400, y+40))
        gaming.stabilize_subtitles([item], history)
        return item["text"]
    original = "I'm running so fast!"
    scan(original)
    scan(original)
    assert scan("I'm runing so fast!", 34) == original
    assert scan("I'm running sofast!") == original
    assert scan("I'm running sofast!", 100) != original
    assert scan("I'm not running so fast!") != original
    assert scan("Wait for 10 seconds!") != scan("Wait for 1 seconds!")
    original = "I... I can keep going till tomorrow!"
    scan(original)
    assert scan("l... I can keep goingtill tomorrow!") == original
    assert scan("I..I can keep going till tomorrow!") == original
    assert scan("I... I can't keep going till tomorrow!") != original
    assert scan("HIII, CASTLE!") == scan("HIII,CASTLE!")
    assert scan("TElO! Did you see that?") == "TEIO! Did you see that?"
    assert scan("l've got to focus!") == "I've got to focus!"
    assert scan("AlCapone") == "AlCapone"


def test_game_reading_time_keeps_last_line_separate():
    import gaming
    reading = gaming.ReadingTime()
    rect = (0, 0, 1000, 400)
    def line(text, out):
        return [({"box": (20, 220, 900, 290), "line": 55, "text": text}, out)]
    a = line("Come here!", "Venha aqui!")
    b = line("Where are you?", "Onde você está?")
    assert reading.extend(a, rect, 0) == a
    result = reading.extend(b, rect, 1)
    assert result[0] == b[0] and result[1][1] == "Anterior · Venha aqui!"
    assert result[1][0]["box"][3] < b[0][0]["box"][1]
    assert reading.extend(b, rect, 2.6) == b
    assert not reading.extend([], rect, 4)
    long_line = line("We have a long way to go!", "Vamos! " * 16)
    reading.extend(long_line, rect, 5)
    held = reading.extend([], rect, 12.5)
    assert held[0][0]["reading"]
    assert gaming.paint((1000, 400), held, "pt", []).getbbox()
    assert not reading.extend([], rect, 13)


def test_game_reading_time_preserves_split_dialogue_and_short_replies():
    import gaming
    reading = gaming.ReadingTime()
    rect = (0, 0, 1000, 400)
    def line(y, source, target):
        return ({"box": (100, y, 900, y + 40), "line": 40, "text": source}, target)
    first = line(200, "Ready for the next round?", "Tudo pronto para a próxima rodada?")
    second = line(250, "Yes!", "Sim!")
    third = line(220, "Go!", "Vai!")
    assert reading.extend([first, second], rect, 0) == [first, second]
    labels = reading.extend([third], rect, 1)
    assert labels[0] == third and [item["text"] for item, _ in labels[1:]] == [
        first[0]["text"], second[0]["text"]]
    assert labels[1][0]["box"][3] < labels[2][0]["box"][1]
    # A perda de um quadro não elimina a fala anterior nem reinicia seu prazo.
    assert reading.extend([first, second], rect, 1.2)[-1][0]["text"] == "Go!"
    assert len(reading.extend([third], rect, 2.6)) == 2
    assert reading.extend([third], rect, 3.1) == [third]
    assert not reading.extend([], rect, 3.6)


def test_game_reading_time_does_not_duplicate_progressive_text():
    import gaming
    reading = gaming.ReadingTime()
    rect = (0, 0, 1000, 400)
    partial = {"box": (100, 215, 850, 280), "text": "Wait!"}
    full = dict(partial, text="Wait! Don't leave!")
    reading.extend([(partial, "Espere!")], rect, 1)
    final = [(full, "Espere! Não vá!")]
    assert reading.extend(final, rect, 1.5) == final
    icon = [({"box": (0, 0, 55, 40), "text": "On"}, "Ativo")]
    assert len(reading.extend(icon, rect, 2)) == 2
    menu = [({"box": (230, 0, 710, 60), "text": "Options"}, "Opções")]
    assert reading.extend(menu, rect, 2.1)[1][0]["box"][1] > 60
    menu[0][0]["box"] = (230, 0, 710, 125)
    assert reading.extend(menu, rect, 2.2) == menu


def test_game_brazilian_progressive_keeps_nouns():
    from gaming_fast import brazilian
    assert brazilian("She is running!", "Ela está a correr!") == "Ela está correndo!"
    assert brazilian("Here she is!", "Aqui está a mulher!") == "Aqui está a mulher!"
    assert brazilian("Can you wait 5 minutes?", "Podes esperar 5 minutos?") == "Você pode esperar 5 minutos?"
    assert brazilian("She'll go all out!", "Ela vai dar tudo certo!") == "Ela vai dar o máximo!"
    assert brazilian("It'll all work out!", "Vai dar tudo certo!") == "Vai dar tudo certo!"
    assert brazilian("Fight tooth and nail!", "Lute contra dentes e pregos!") == "Lute com unhas e dentes!"
    assert brazilian("It's an eye-opener.", "Isso abriu meus olhos.") == "Isso abriu meus olhos."


def test_game_fast_keeps_small_last_word_with_dialogue():
    import gaming
    from collections import deque
    head = "I noticed it during the race. She wasn't running particularly"
    for left, count in [(30, 1), (250, 2)]:
        lines = gaming.blocks(game_ocr((30, 100, 750, 160, head),
                                      (left, 164, left+80, 198, "fast.")), (900, 300))
        gaming.stabilize_subtitles(lines, deque(maxlen=3))
        assert len(lines) == count
        if count == 1:
            assert lines[0]["text"] == head + " fast."
            assert lines[0]["box"] == (30, 100, 750, 198)


def test_game_progressive_dialogue_shows_complete_sentences_immediately():
    import gaming
    line = {"text": "Wait! Dr. Reed is here. She's", "box": (0, 10, 400, 50)}
    assert not gaming.ready_subtitles([line], set())
    first, = gaming.ready_subtitles([line], set(), progressive=True)
    assert first == dict(line, text="Wait! Dr. Reed is here.", partial=True)
    assert line["text"].endswith("She's")
    assert gaming.ready_subtitles([line], {line["text"]}, progressive=True) == [line]
    assert not gaming.ready_subtitles([{"text": "Dr. Reed"}], set(), progressive=True)


def test_game_partial_lines_wait_for_confirmation():
    import gaming
    items = [{"text": t} for t in ("I can't bel", "Run!", "Inventory")]
    assert gaming.ready_subtitles(items, {"I can't", "Inventory"}) == items[1:]
    assert gaming.ready_subtitles(items, {i["text"] for i in items}) == items
    raw = game_ocr((30, 10, 410, 70, "They were heavy, weren't"), (29, 55, 115, 115, "they?"))
    assert gaming.blocks(raw, (500, 180))[0]["text"] == "They were heavy, weren't they?"


def test_game_preview_filters_and_validates_each_result():
    import gaming_fast
    from unittest.mock import Mock
    from types import SimpleNamespace
    preview = gaming_fast.Preview.__new__(gaming_fast.Preview)
    preview.tokenizer, preview.engine, preview.cache = Mock(), Mock(), {}
    preview.tokenizer.encode.return_value = [["We", "go"], ["Stay", "here"]]
    preview.tokenizer.decode.side_effect = ["Vamos▁agora!", "Fique 12 aqui."]
    preview.engine.translate_batch.return_value = [SimpleNamespace(hypotheses=[[word]]) for word in ("Vamos", "Fique")]
    lines = ["We go now!", "Stay here", "We go now!", "Olá!", "https://example.org"]
    for _ in range(2):
        assert preview.translate(lines) == {"We go now!": "Vamos agora!"}
    preview.engine.translate_batch.assert_called_once()
    assert gaming_fast.candidates(["¡Hola!", "こんにちは", "Bonjour"]) == []


def test_game_fast_reuses_sentences_in_progressive_dialogue():
    import gaming_fast
    from unittest.mock import Mock
    from types import SimpleNamespace
    preview = gaming_fast.Preview.__new__(gaming_fast.Preview)
    preview.tokenizer, preview.engine, preview.cache = Mock(), Mock(), {}
    preview.tokenizer.encode.return_value = [["word"]]
    preview.tokenizer.decode.side_effect = ["Espere!", "Vamos!", "AAA ou BBB?", "Só AAA."]
    preview.engine.translate_batch.return_value = [SimpleNamespace(hypotheses=[["word"]])]
    assert preview.translate(["Wait!"]) == {"Wait!": "Espere!"}
    line = "Wait! Let's go!"
    assert preview.translate([line]) == {line: "Espere! Vamos!"}
    preview.tokenizer.encode.assert_called_with(["Let's go!"], out_type=str)
    line = "Wait! Just leave it to me!"
    assert preview.translate([line]) == {line: "Espere! Pode deixar comigo!"}
    assert preview.engine.translate_batch.call_count == 2
    assert gaming_fast.idiom("Leave me alone!") is None
    sounds = "Mnnngh! Gasp!Hnnngh! Wheeze!"
    assert preview.translate([sounds], english=True)[sounds] == "Mnnngh! *Ofega*! Hnnngh! *Respira com dificuldade*!"
    assert gaming_fast.idiom("Gasp for air!") is None
    assert gaming_fast.idiom("Huff, huff...") == "Huff, huff..."
    assert gaming_fast.idiom("Don't get so down about it!") == "Não desanime por isso!"
    assert gaming_fast.sentences("Wheeze...I can't run.") == ["Wheeze...", "I can't run."]
    assert gaming_fast.idiom("Haha, leave this to me!") == "Haha, pode deixar comigo!"
    line = "Pace chaser or front runner?"
    assert preview.translate([line], english=True) == {line: "Pace Chaser ou Front Runner?"}
    assert not preview.translate(["Late surger and end closer."])
    assert gaming_fast.protect_styles("The front runner wins.")[1] == {}


def test_game_fast_splits_dialogue_and_preserves_speaker_names():
    import gaming
    import gaming_fast
    assert gaming_fast.sentences("Dr. Reed! Are you ready? I'm here.") == ["Dr. Reed!", "Are you ready?", "I'm here."]
    lines = gaming.blocks(game_ocr((20, 10, 200, 50, "Winter Rose"), (15, 105, 310, 145, "Let's get going!")), (400, 200))
    assert gaming.speaker_label(lines[0], lines)
    assert not gaming.speaker_label(lines[1], lines)


def test_game_fast_path_skips_ollama_and_keeps_recent_dialogue():
    import gaming
    from PIL import Image
    from threading import Event
    from unittest.mock import Mock, patch
    session = gaming.Session({}, "pt", "bottom", {}, Event(), fast=True)
    session.scene = (0, 0, 320, 90)
    session.preview = Mock()
    session.preview.translate.return_value = {"Are we there yet?": "Já chegamos?"}
    def capture(rect):
        if session.output:
            session.stop.set()
        return Image.new("RGB", (320, 90), "white")
    with patch.object(gaming.win, "bounds", return_value=session.scene), patch.object(gaming.win, "capture", capture), \
            patch.object(gaming.win, "capture_blocked", return_value=False), patch.object(gaming, "ollama") as chat, \
            patch.object(gaming, "translate_line") as translate:
        session.scan(lambda *a, **kw: game_ocr((5, 20, 300, 58, "Are we there yet?")))
    assert session.state["recent"] == ["Já chegamos?"] and not session.state["previews"]
    assert session.output[1][0][1] == "Já chegamos?"
    chat.assert_not_called()
    translate.assert_not_called()


def test_game_preview_yields_to_review_and_never_revives_stale_text():
    import gaming
    from threading import Event
    session = gaming.Session({}, "pt", "full", {}, Event())
    box = (0, 0, 300, 40)
    detected = [{"text": "Are you sure?", "box": box, "preview": "Tem certeza?"}]
    originals = {box: None}
    session.publish(None, detected, originals, {})
    assert session.state["previews"] == 1
    session.publish(None, detected, originals, {"Are you sure?": "Você tem certeza?"})
    assert not session.state["previews"] and session.output[1][0][1] == "Você tem certeza?"
    session.latest = (None, None, [], {})
    session.publish(None, session.latest[2], {}, {})
    session.publish(None, detected, originals, {})
    assert not session.output[1]


def test_game_preview_survives_timeout_and_is_replaced_after_retry():
    import gaming
    from threading import Event
    from unittest.mock import patch
    session = gaming.Session({}, "pt", "full", {}, Event())
    session.scene = (0, 0, 300, 60)
    session.preview = object()
    box = (0, 0, 300, 40)
    def batch():
        return (session.scene, None, [{"text": "Go now!", "box": box, "preview": "Vá!"}], {box: None})
    session.latest = batch()
    session.ready.set()
    def retry(delay):
        assert session.state["review_slow"] and session.output[1][0][1] == "Vá!"
        session.latest = batch()
        session.ready.set()
    def wait(timeout):
        if not session.ready.is_set():
            session.stop.set()
        return session.ready.is_set()
    with patch.object(session.stop, "wait", side_effect=retry), patch.object(session.ready, "wait", side_effect=wait), \
            patch.object(gaming.win, "bounds", return_value=session.scene), patch.object(gaming.win, "capture", return_value=None), \
            patch.object(gaming, "translate_line", side_effect=[TimeoutError(), "Vá agora!"]):
        session.translate_latest()
    assert not session.state["review_slow"] and session.output[1][0][1] == "Vá agora!"


def test_game_compact_translation_preserves_context_and_checks_details():
    from unittest.mock import patch
    previous = [{"text": "Here!", "translation": "Aqui!"}]
    with patch.object(pipeline, "ollama", return_value={"message": {"content": '"Vamos embora!"'}}) as call:
        assert pipeline.translate_line("Let's go!", previous, "pt", "game") == "Vamos embora!"
        assert call.call_args.kwargs["format"] == {"type": "string"}
        assert call.call_args.kwargs["messages"][2]["content"] == '"Aqui!"'
    with patch.object(pipeline, "ollama", return_value={"message": {"content": '{"translation":"Abrir o mapa."}'}}) as call:
        pipeline.translate_line("Open the Map.", previous, "pt", "game")
        assert call.call_args.kwargs["format"] == pipeline.TRANSLATION
    with patch.object(pipeline, "ollama", side_effect=[
            {"message": {"content": '"Espere 5 segundos."'}},
            {"message": {"content": '{"translation":"Aguarde um pouco."}'}}]) as call:
        assert pipeline.translate_line("Wait a moment.", [], "pt", "game") == "Aguarde um pouco."
        assert call.call_args.kwargs["format"] == pipeline.TRANSLATION


def test_game_reuses_only_ink_on_moving_backgrounds():
    import gaming
    from PIL import Image
    from unittest.mock import patch
    label = {"box": (0, 0, 160, 40), "line": 28}
    cache = {}
    def render(color, text="Tudo bem?"):
        return gaming.paint((160, 40), [(label, text)], "pt", [Image.new("RGB", (160, 40), color)], ink_cache=cache)
    with patch.object(gaming, "fit", wraps=gaming.fit) as fit:
        first = render("red")
        second = render("blue")
        assert first != second and fit.call_count == 1
        assert render("blue", "Espere!") != second and fit.call_count == 2


def test_game_handles_fractional_centered_text_bounds():
    import gaming
    from unittest.mock import patch
    label = {"box": (0, 0, 100, 60), "line": 24}
    with patch.object(gaming.ImageDraw.ImageDraw, "multiline_textbbox", return_value=(-1.5, 2, 80, 42)):
        page = gaming.paint((100, 60), [(label, "Voltar ao menu")], "pt")
    assert page.getbbox()


def test_game_blurs_only_the_original_text_and_checks_repeated_labels():
    from unittest.mock import patch
    from PIL import Image, ImageDraw
    import gaming
    sample = Image.new("RGB", (150, 40), (35, 78, 190))
    ImageDraw.Draw(sample).rectangle((16, 0, 20, 39), fill="white")
    labels = [({"box": (10, y, 160, y + 40), "line": 40}, "Ir") for y in (10, 60)]
    captured = Image.new("RGB", (168, 108), (35, 78, 190))
    captured.paste(sample, (9, 9))
    captured.paste(Image.new("RGB", sample.size), (9, 59))
    with patch.object(gaming.win, "capture", return_value=captured) as capture:
        valid, backgrounds = gaming.refresh_labels((100, 200, 300, 320), labels, [sample, sample], True)
        capture.assert_called_once_with((101, 201, 269, 309))
    assert len(valid) == 1 and valid[0][0]["box"] == labels[0][0]["box"]
    assert valid[0][0]["background_box"] == (1, 1, 169, 59)
    assert "background_box" not in labels[0][0]
    page = gaming.paint((170, 60), valid, "pt", backgrounds)
    assert page.getbbox() == (1, 1, 169, 59)
    assert page.getpixel((30, 20)) == (35, 78, 190, 255)
    assert 0 < page.getpixel((1, 20))[3] < 255
    assert gaming.paint((170, 60), labels[:1], "pt").getpixel((30, 20)) == (10, 16, 24, 245)
    assert page.getchannel("R").getextrema()[1] == 255
    assert not gaming.still_visible(Image.new("RGB", sample.size, "white"), Image.new("RGB", sample.size))


def test_game_blur_preserves_scene_and_clips_to_selected_area():
    import gaming
    from PIL import Image
    item = {"box": (0, 0, 80, 40), "line": 40}
    assert gaming.with_margin(item, (-80, 500, 0, 540))["background_box"] == item["box"]
    for color in ((255, 255, 255), (140, 190, 60), (8, 20, 40)):
        layer = gaming.blur_text(Image.new("RGB", (80, 40), color), 40)
        assert layer.getpixel((40, 20)) == (*color, 255)
    assert gaming.blur_text(Image.new("RGB", (1, 1)), 1).size == (1, 1)


def test_game_hotkey_stops_reader_and_closes_overlay():
    from threading import Event
    from unittest.mock import patch
    import gaming
    stop = Event()
    session = gaming.Session({}, "pt", "full", {}, stop)
    with patch.object(gaming.win, "Overlay") as factory, patch.object(session, "read", side_effect=lambda: stop.wait(2)):
        overlay = factory.return_value.__enter__.return_value
        overlay.pump.return_value = False
        session.run()
        factory.return_value.__exit__.assert_called_once()
        assert stop.is_set() and session.state["status"] == "stopping"


def test_game_tracks_high_contrast_subtitles_on_moving_background():
    import gaming
    import numpy as np
    from PIL import Image, ImageDraw

    def render(seed, text):
        noise = np.random.default_rng(seed).integers(10, 165, (20, 150, 3), np.uint8)
        image = Image.fromarray(noise).resize((430, 50))
        ImageDraw.Draw(image).text((4, 0), text, font_size=36, fill="white", stroke_width=2, stroke_fill="black")
        return image

    original = render(1, "We have to leave now!")
    assert gaming.still_visible(original, render(2, "We have to leave now!"))
    assert not gaming.still_visible(original, render(2, "Where is the station?"))
    assert not gaming.still_visible(original, render(2, ""))


def test_game_drops_old_subtitles_and_reuses_unchanged_frames():
    import gaming
    from unittest.mock import patch
    from PIL import Image, ImageDraw
    from threading import Event
    frame = Image.new("RGB", (400, 150))
    ImageDraw.Draw(frame).rectangle((32, 22, 80, 42), fill="white")
    blank = Image.new("RGB", frame.size)
    assert gaming.unchanged(gaming.signature(frame), gaming.signature(frame.copy()))
    assert not gaming.unchanged(gaming.signature(frame), gaming.signature(blank))
    assert not gaming.still_visible(frame, blank)
    for stale in (False, True):
        state, stop = {}, Event()
        session = gaming.Session({}, "pt", "full", state, stop)
        session.scene = (0, 0, *frame.size)
        seen = []

        def capture(rect):
            seen.append(rect)
            if len(seen) == 3:
                stop.set()
            return (blank if stale and len(seen) == 2 else frame).crop(rect)

        with patch.object(gaming.win, "capture", capture), patch.object(gaming.win, "bounds", return_value=session.scene), \
                patch.object(gaming.win, "capture_blocked", return_value=False), \
                patch.object(gaming, "translate_line", return_value="Vamos!") as translate:
            session.scan(lambda *a, **kw: game_ocr((10, 10, 130, 60, "Let's go!")))
        assert translate.call_count == 1
        assert bool(session.output[1]) != stale


def test_game_context_and_window_focus():
    from unittest.mock import patch
    from threading import Event
    from PIL import Image
    import gaming
    import gaming_win as win
    source = {"id": "window:42:7"}
    with patch.object(win, "owner", return_value=7), patch.object(win.user, "GetForegroundWindow", return_value=100):
        assert win.bounds(source, "full") is None
    state, stop = {}, Event()
    session = gaming.Session(source, "pt", "bottom", state, stop)
    session.scene = (50, 200, 550, 400)
    history = []

    def translate(text, previous, target, kind):
        assert target == "pt" and kind == "game"
        history.append(previous)
        return "Tradução"

    def capture(rect):
        if len(history) == 3:
            stop.set()
        return Image.new("RGB", (rect[2] - rect[0], rect[3] - rect[1]), "gray")

    with patch.object(win, "capture", capture), patch.object(win, "bounds", return_value=session.scene), \
            patch.object(win, "capture_blocked", return_value=False), \
            patch.object(gaming, "translate_line", translate):
        session.scan(lambda *a, **kw: game_ocr((10, 10, 300, 40, "The door is locked."),
                                              (10, 80, 300, 110, "Can you open it?"),
                                              (10, 140, 100, 170, "Options")))
    assert history == [[], [{"text": "The door is locked.", "translation": "Tradução"}], []]


def test_game_checks_display_ownership_and_closes_adapter():
    import gaming_win as win
    from unittest.mock import patch
    with patch.object(win.user, "MonitorFromRect", return_value=1), \
            patch.object(win.user, "GetMonitorInfoW", return_value=True), \
            patch.object(win.gdi, "D3DKMTOpenAdapterFromGdiDisplayName", return_value=0), \
            patch.object(win.gdi, "D3DKMTCheckVidPnExclusiveOwnership",
                         side_effect=[0, 0xC01E0342, -1, win.c.c_long(0xC01E0006).value]), \
            patch.object(win.gdi, "D3DKMTCloseAdapter") as close:
        assert [win.capture_blocked((0, 0, 1920, 1080)) for _ in range(4)] == [False, True, False, True]
        assert close.call_count == 4


def test_game_reshade_pixels_ack_and_timeout():
    import gaming_addon as addon
    import mmap
    import struct
    from unittest.mock import patch
    from PIL import Image
    assert addon.connect({"id": "screen:1"}, "full") is None
    with patch.object(addon, "CAPACITY", 16), patch.object(addon, "time") as clock:
        clock.monotonic.side_effect = [2, 2.1, 2.4, 3.5]
        data = mmap.mmap(-1, addon.HEADER + 32)
        channel = addon.Channel(data, "bottom")
        rect = (40, 20, 42, 22)
        assert not channel.poll(rect) and data[44] == 1
        data[48] = 1
        data[64:80] = bytes([90, 54, 23, 0]) * 4
        struct.pack_into("<3I", data, 8, 1, 2, 2)
        channel.show(1, 0, Image.new("RGBA", (1, 1), "red"))
        assert channel.poll(rect) and channel.frame.getpixel((0, 0)) == (23, 54, 90)
        assert struct.unpack_from("<4I", data, 28) == (1, 0, 1, 1)
        assert data[80:84] == bytes([255, 0, 0, 255])
        channel.hide()
        assert channel.poll(rect) and data[36] == 1
        data[24] = data[20]
        assert not channel.poll(rect) and data[36] == 0
        channel.close()
        assert data.closed


def test_game_reshade_focus_and_return_to_desktop():
    import gaming
    from threading import Event
    from unittest.mock import Mock, patch
    session = gaming.Session({"id": "window:22:7"}, "pt", "full", {}, Event())
    rect = (0, 0, 1920, 1080)
    channel = Mock()
    channel.poll.return_value = True
    transitions = []
    def pump():
        transitions.append((session.scene, session.channel))
        return len(transitions) < 5
    with patch.object(gaming.win, "Overlay") as factory, \
            patch.object(gaming.win, "covers_monitor", return_value=False), \
            patch.object(gaming.win, "bounds", side_effect=[rect, rect, None, rect]), \
            patch.object(gaming.win, "capture_blocked", side_effect=[False, True, False]), \
            patch.object(gaming.gaming_addon, "connect", return_value=channel), \
            patch.object(gaming, "time") as clock, patch.object(session, "read", side_effect=lambda: session.stop.wait(2)):
        clock.monotonic.side_effect = iter(range(50))
        factory.return_value.__enter__.return_value.pump.side_effect = pump
        session.run()
    assert transitions[1:] == [(rect, None), (rect, channel), (None, None), (rect, None)]
    channel.close.assert_called_once()


def test_game_reshade_fullscreen_without_driver_block_and_stalled_addon():
    import gaming
    from threading import Event
    from unittest.mock import Mock, patch
    rect = (0, 648, 1920, 1080)
    full = (0, 0, 1920, 1080)
    source = {"id": "window:22:7"}
    session = gaming.Session(source, "pt", "bottom", {}, Event())
    channel = Mock()
    channel.poll.side_effect = [False, True, False, False]
    with patch.object(gaming.win, "capture_blocked", return_value=False), \
            patch.object(gaming.win, "bounds", return_value=full), \
            patch.object(gaming.win, "covers_monitor", return_value=True) as covers, \
            patch.object(gaming.gaming_addon, "connect", return_value=channel) as connect:
        assert session.capture_source(rect, 0) is None
        covers.assert_called_once_with(full)
        assert session.capture_source(rect, 1) == rect and session.state["addon"]
        assert session.capture_source(rect, 2.5) is None
        assert session.capture_source(rect, 3) == rect and not session.state["addon"]
        assert session.capture_source(rect, 90) == rect
        connect.assert_called_once_with(source, "bottom")
        channel.close.assert_called_once()
        session.capture_source(None, 91)
        channel.poll.side_effect = [True]
        assert session.capture_source(rect, 92) == rect and session.state["addon"]


def test_game_skips_model_loading_when_capture_is_blocked():
    import gaming
    from threading import Event
    from unittest.mock import patch
    session = gaming.Session({}, "pt", "full", {}, Event())
    with patch.object(gaming.win, "Overlay") as factory, \
            patch.object(gaming.win, "bounds", return_value=(0, 0, 1920, 1080)), \
            patch.object(gaming.win, "capture_blocked", return_value=True), patch.object(session, "read") as read:
        factory.return_value.__enter__.return_value.pump.side_effect = [True, True, False]
        session.run()
        read.assert_not_called()
        assert session.state["blocked"] and session.scene is None


def test_game_pauses_and_recovers_from_exclusive_display():
    import gaming
    from threading import Event
    from unittest.mock import patch
    session = gaming.Session({}, "pt", "full", {}, Event())
    rect = (0, 0, 1920, 1080)
    scenes = []
    def pump():
        scenes.append((session.scene, session.state.get("blocked")))
        return len(scenes) < 5

    with patch.object(gaming.win, "Overlay") as factory, \
            patch.object(gaming.win, "bounds", side_effect=[rect, rect, None, rect]), \
            patch.object(gaming.win, "capture_blocked", side_effect=[False, True, False]), \
            patch.object(gaming, "time") as clock, patch.object(session, "read", side_effect=lambda: session.stop.wait(2)):
        clock.monotonic.side_effect = iter(range(50))
        factory.return_value.__enter__.return_value.pump.side_effect = pump
        session.run()
    assert scenes[1:] == [(rect, False), (None, True), (None, True), (rect, False)]


def test_game_skips_menu_after_scene_change():
    import gaming
    from threading import Event
    from unittest.mock import patch
    from PIL import Image
    session = gaming.Session({}, "pt", "full", {}, Event())
    session.scene = (0, 0, 300, 200)
    def capture(rect):
        return Image.new("RGB", (80, 20), "black")
    def ocr(*a, **kw):
        return game_ocr(*[(10, y, 90, y+20, label) for y, label in
                          zip((10, 60, 110, 160), ("Play", "Equipment", "Map", "Exit"))])
    detected = gaming.blocks(ocr(), (300, 200))
    originals = {item["box"]: Image.new("RGB", (80, 20), "white") for item in detected}
    session.latest = (session.scene, None, detected, originals)
    session.ready.set()
    def wait(timeout):
        if not session.ready.is_set():
            session.stop.set()
        return session.ready.is_set()
    with patch.object(gaming.win, "bounds", return_value=session.scene), \
            patch.object(gaming.win, "capture", capture), patch.object(session.ready, "wait", side_effect=wait), \
            patch.object(gaming, "translate_line", return_value="Jogar") as translate:
        session.translate_latest()
    translate.assert_called_once_with("Play", [], "pt", "game")
    assert not session.output[1]


def test_game_reuses_shifted_line_only_after_ocr_confirms_it():
    import gaming
    from PIL import Image
    from threading import Event
    from unittest.mock import patch
    session = gaming.Session({}, "pt", "full", {}, Event())
    session.scene = (0, 0, 300, 200)
    def batch(y):
        box = (10, y, 250, y + 30)
        return session.scene, None, [{"box": box, "text": "Wait for me!"}], {box: Image.new("RGB", (240, 30), "white")}
    session.latest = batch(10)
    session.ready.set()
    def wait(timeout):
        if session.rescan.is_set() and session.latest[2][0]["box"][1] == 10:
            assert not session.output[1]
            session.latest = batch(30)
            session.ready.set()
        elif not session.ready.is_set():
            session.stop.set()
        return session.ready.is_set()
    with patch.object(session.ready, "wait", side_effect=wait), patch.object(gaming.win, "bounds", return_value=session.scene), \
            patch.object(gaming.win, "capture", return_value=Image.new("RGB", (240, 30))), \
            patch.object(gaming, "translate_line", return_value="Espere por mim!") as translate:
        session.translate_latest()
    assert translate.call_count == 1
    assert session.output[1][0][0]["box"][1] == 30


def test_game_prioritizes_live_dialogue_and_keeps_late_lines_off_screen():
    from threading import Event, Timer
    from unittest.mock import patch
    from PIL import Image
    import gaming
    stop, changed = Event(), Event()
    session = gaming.Session({}, "pt", "full", {}, stop)
    session.scene = (0, 0, 300, 200)
    calls = []
    def capture(rect):
        color = "gray" if changed.is_set() else "white"
        return Image.new("RGB", (rect[2]-rect[0], rect[3]-rect[1]), color)
    def ocr(image, **kwargs):
        if image[0, 0, 0] == 255:
            return game_ocr((5, 10, 80, 30, "Map"), (10, 140, 260, 170, "We should leave!"))
        return game_ocr((10, 140, 260, 170, "Follow me!"))
    def translate(text, context, target, kind):
        calls.append(text)
        if text == "We should leave!":
            changed.set()
            assert session.ready.wait(1), "OCR ficou bloqueado pela tradução"
            return "Vamos embora!"
        assert not session.output[1]
        assert context[-1]["text"] == "We should leave!"
        return "Siga-me!"
    publish = session.publish
    def check(*args):
        publish(*args)
        if session.output[1]:
            assert [t for _, t in session.output[1]] == ["Siga-me!"]
            stop.set()
    timer = Timer(3, stop.set)
    timer.start()
    try:
        with patch.object(gaming.win, "capture", capture), patch.object(gaming.win, "bounds", return_value=session.scene), \
                patch.object(gaming.win, "capture_blocked", return_value=False), \
                patch.object(gaming, "translate_line", translate), patch.object(session, "publish", check):
            session.scan(ocr)
    finally:
        timer.cancel()
    assert calls == ["We should leave!", "Follow me!"]
    assert session.state["recent"] == ["Siga-me!", "Vamos embora!"]
    assert session.output[1][0][1] == "Siga-me!"


def test_game_uses_shortcuts_only_in_recognizable_menus():
    import gaming
    items = [{"text": t} for t in ("Continue", "NEW GAME", "Settings", "Save me!")]
    assert gaming.menu_translations(items[:1], "pt") == {}
    assert gaming.menu_translations(items, "es") == {}
    assert gaming.menu_translations(items, "pt") == {
        "Continue": "Continuar", "NEW GAME": "Novo jogo", "Settings": "Configurações"}
    assert gaming.menu_translations([{"text": "Click to Skip"}], "pt") == {"Click to Skip": "Clique para pular"}
    assert gaming.menu_translations([{"text": "Close"}, {"text": "Help"}], "pt") == {
        "Close": "Fechar", "Help": "Ajuda"}


def test_game_keeps_waiting_buttons_ahead_of_new_text():
    import gaming
    pending = {}
    button = {"text": "Inventory"}
    for i in range(4):
        line = {"text": f"Pick up item {i}!"}
        order = gaming.translation_order([button, line], pending, i)
        assert order[0] == (line if i < 2 else button)
    assert gaming.metadata_label("Ver. 1.36.0")
    assert not gaming.metadata_label("I work at Example Inc.")


def test_game_rejects_stale_sources_and_releases_gpu_on_error():
    import app
    from fastapi import HTTPException
    from threading import Lock
    from unittest.mock import Mock, patch
    options = app.GamingOptions(source="window:42:7", target="pt")
    with patch.multiple(app, gpu=Lock(), game={"on": True}), patch.object(app.gaming.win, "sources", return_value=[]) as sources:
        for expected in (422, 409):
            try:
                app.gaming_start(options)
                raise AssertionError("aceitou uma fonte ausente ou GPU ocupada")
            except HTTPException as error:
                assert error.status_code == expected
            if expected == 422:
                assert app.gpu.acquire(False)
                sources.return_value = [{"id": options.source}]
        session = Mock()
        session.run.side_effect = app.UserError("janela fechada")
        app.run_game(session)
        assert not app.gpu.locked() and not app.game["on"] and app.game["error"] == "janela fechada"


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
