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


def test_empty_translation_is_retried_without_context_and_loses_quotes():
    replies, calls = iter(["", '"O gato comeu a chave!"']), []
    real = pipeline.ollama
    pipeline.ollama = lambda route, **body: calls.append(len(body["messages"])) or {"message": {"content": next(replies)}}
    try:
        previous = [{"text": "Where are my keys?", "translation": "Cadê minhas chaves?"}]
        assert pipeline.translate_line("猫が鍵を食べた！", previous, "pt", "comic") == "O gato comeu a chave!"
        assert calls == [4, 2]  # com o balão anterior, depois sozinho
    finally:
        pipeline.ollama = real


def test_lines_of_one_bubble_become_one_block():
    from images import group
    # o que o detector achou numa tirinha de teste: 2 balões de 2 linhas, uma coluna em japonês e um "Meow." perto dela
    lines = [[71, 64, 250, 87], [809, 56, 840, 255], [393, 75, 538, 96], [81, 92, 238, 115], [379, 102, 549, 125],
             [698, 293, 754, 313]]
    boxes = sorted(b["box"] for b in group(lines))
    assert boxes == [[71, 64, 250, 115], [379, 75, 549, 125], [698, 293, 754, 313], [809, 56, 840, 255]]


def test_all_caps_comic_text_is_translated_in_sentence_case():
    from images import sentence_case
    assert sentence_case("MEANWHILE, AT THE OLD LIGHTHOUSE... WHO IS THERE?") == "Meanwhile, at the old lighthouse... Who is there?"


def test_translation_shrinks_until_it_fits_the_bubble():
    from images import COMIC, FONTS, fit
    area = [0, 0, 160, 60]
    font, lines, line_height = fit("ONDE VOCÊ COLOCOU AS MINHAS CHAVES DE CASA?", area, FONTS / COMIC, 30, False)
    assert font.size < 30 and len(lines) * line_height <= 60 and all(font.getlength(l) <= 160 for l in lines)
    font, lines, _ = fit("猫が鍵を食べた", [0, 0, 40, 200], FONTS / "YuGothB.ttc", 30, True)  # japonês quebra em letras
    assert len(lines) > 1 and all(font.getlength(l) <= 40 for l in lines)


def test_documents_come_back_in_the_same_format_with_every_paragraph_translated():
    import zipfile
    import docx
    import pymupdf
    import documents
    real, documents.translate_line = documents.translate_line, lambda text, previous, target, kind: f"PT {text}"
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
            assert translated.tables[0].cell(0, 0).text == "PT In a table"

            def book(f):
                with zipfile.ZipFile(f, "w") as z:
                    z.writestr("mimetype", "application/epub+zip")
                    z.writestr("OEBPS/c1.xhtml", '<html xmlns="http://www.w3.org/1999/xhtml"><body><h1>Title</h1>'
                               '<p>Some <em>nice</em> text<img src="a.png"/></p><div><p>Inner</p></div></body></html>')
            with zipfile.ZipFile(run(".epub", book)) as z:
                assert z.namelist()[0] == "mimetype" and z.getinfo("mimetype").compress_type == zipfile.ZIP_STORED
                page = z.read("OEBPS/c1.xhtml").decode()
            assert "<h1>PT Title</h1>" in page and '<p>PT Some nice text<img src="a.png"/></p>' in page and "PT Inner" in page

            def pdf(f):
                d = pymupdf.open()
                d.new_page().insert_text((72, 72), "A sentence in English.", fontsize=12)
                d.save(f)
            assert "PT A sentence in English." in " ".join(pymupdf.open(run(".pdf", pdf))[0].get_text().split())
            assert (folder / "pdf" / "translations.json").exists()  # o que já foi traduzido fica guardado para continuar
    finally:
        documents.translate_line = real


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
            job = asyncio.run(app.upload_files(Upload(b"abc", b"de", b"fg"), "image", "pt", "pag 1.png", "4,3"))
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


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print("ok", name)
