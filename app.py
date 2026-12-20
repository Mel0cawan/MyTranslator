"""Servidor local: recebe os vídeos, processa um por vez e entrega a interface."""
import hashlib
import json
import logging
import queue
import re
import shutil
import socket
import stat
import subprocess
import sys
import threading
import time
import traceback
import urllib.request
import uuid
import webbrowser
from typing import Annotated, Literal
from pathlib import Path

import uvicorn
import gaming
from fastapi import Body, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel
from starlette.requests import ClientDisconnect

from documents import DOCUMENTS, translate_document
from images import translate_images
from live import listen, program_name, programs
from pipeline import LANGUAGES, ROOT, UserError, check_tools, list_link, process, save, translation_session

PORT = 8765
URL = f"http://127.0.0.1:{PORT}"
VIDEOS = ROOT / "videos"
# a tela é a de quando o programa abriu: tela nova com servidor antigo pede coisas que ele não sabe fazer
PAGE = (ROOT / "index.html").read_bytes()
VERSION = hashlib.sha1(b"".join(p.read_bytes() for p in sorted(ROOT.glob("*.py"))) + PAGE).hexdigest()[:12]
FILES = re.compile(r"original\.mp4|dubbed\.mp4|original\.vtt|(translated|dubbed)\.(vtt|srt)|pages\.json"
                   r"|(original|translated)-\d{1,5}\.png|translated\.(cbz|pdf|epub|docx|txt)")
RUN = {"video": process, "image": translate_images, "document": translate_document}  # o tipo de cada tarefa da fila

jobs: dict[str, dict] = {}
restore_warnings: list[str] = []
todo: queue.Queue[str] = queue.Queue()
saving = threading.RLock()  # serializa inclusão, gravação e exclusão de job.json
gpu = threading.Lock()  # a placa de vídeo é uma só: tradução de vídeos e legenda ao vivo se revezam
live = {"on": False, "status": "", "error": "", "target": "", "program": "", "lines": []}  # só na memória, nunca no disco
live_stop = threading.Event()
game = {"on": False, "status": "", "error": "", "count": 0, "detected": 0, "hotkey": False}
game_stop = threading.Event()
game_preparing = threading.Lock()


class Cancelled(Exception):
    pass


def local_only(request: Request):
    """Impede que sites abertos no navegador usem este servidor."""
    if request.headers.get("host") != f"127.0.0.1:{PORT}" or request.headers.get("origin", URL) != URL:
        raise HTTPException(403)


app = FastAPI(dependencies=[Depends(local_only)], docs_url=None, redoc_url=None, openapi_url=None)


def save_job(job):
    with saving:
        save(VIDEOS / job["id"] / "job.json", json.dumps(job, ensure_ascii=False))


def enqueue(job, *, persist=True):
    with saving:
        queued = dict(job, status="queued", step="prepare", progress=0, error=None)
        if persist:
            try:
                save_job(queued)
            except OSError as exc:
                raise HTTPException(507, "Não foi possível salvar a tarefa. Confira o espaço e as permissões da pasta videos.") from exc
        jobs[queued["id"]] = queued
        todo.put(queued["id"])
        return queued.copy()


def new_job(name, target, voice, course, **extra):
    if target not in LANGUAGES or voice not in ("f", "m"):
        raise HTTPException(422)
    course = course.strip()[:200]
    return {"id": uuid.uuid4().hex, "name": name.strip()[:200] or "Aula sem nome", "course": course,
            "order": next_order(course), "target": target, "voice": voice, "created": time.time(), **extra}


def next_order(course):
    """Posição logo depois da última aula do curso."""
    with saving:
        return max((j["order"] for j in jobs.values() if j["course"] == course), default=-1) + 1


def find(video_id):
    if video_id not in jobs:
        raise HTTPException(404)
    return jobs[video_id]


def worker():
    while True:
        video_id = todo.get()
        if video_id not in jobs:
            continue

        def report(step, fraction, **data):
            if jobs.get(video_id) is not job:
                raise Cancelled
            job.update(step=step, progress=round(fraction, 3), **data)

        with gpu, translation_session():  # com a legenda ao vivo ligada, o vídeo espera na fila
            with saving:
                job = jobs.get(video_id)
                if not job or job["status"] != "queued":  # cancelada enquanto esperava a GPU
                    continue
                job["status"] = "processing"
            try:
                RUN[job.get("kind", "video")](VIDEOS / video_id, job, report)
                job["status"] = "ready"
            except Cancelled:
                pass
            except UserError as e:
                job.update(status="error", error=str(e))
            except Exception as e:
                traceback.print_exc()
                job.update(status="error", error=f"Esta etapa falhou. Tente de novo. Detalhe técnico: {str(e)[:300]}")
        with saving:
            if video_id not in jobs:
                shutil.rmtree(VIDEOS / video_id, ignore_errors=True)
            elif jobs[video_id] is job:
                try:
                    save_job(job)
                except OSError:
                    logging.exception("Falha ao salvar a tarefa %s", video_id)
                    job.update(status="error", error="Não foi possível salvar a tarefa. Confira o espaço e as permissões da pasta videos.")


class SavedJob(BaseModel, strict=True, allow_inf_nan=False):
    id: str
    name: str
    target: str
    kind: Literal["video", "image", "document"] = "video"
    status: Literal["queued", "processing", "ready", "error"]
    created: float
    course: str = ""
    order: int = 0
    voice: str = ""
    ext: str = ""
    pages: int = 1
    duration: float = 0
    progress: float = 0


def read_job(folder):
    job = json.loads((folder / "job.json").read_text("utf-8"))
    saved = SavedJob.model_validate(job)
    # Campos extras também vão para a resposta JSON da lista inteira.
    json.dumps(job, allow_nan=False, ensure_ascii=False).encode("utf-8")
    if saved.id != folder.name or saved.target not in LANGUAGES:
        raise ValueError("Identificador ou idioma inválido")
    if saved.kind == "video" and saved.voice not in ("f", "m"):
        raise ValueError("Voz inválida")
    if saved.kind == "document" and saved.ext not in DOCUMENTS:
        raise ValueError("Formato inválido")
    # Preserva os campos específicos de cada etapa e aceita aulas anteriores às playlists.
    job.setdefault("course", saved.course)
    job.setdefault("order", saved.order)
    return job


def restore():
    """Retoma tarefas válidas sem apagar nem regravar arquivos durante a leitura."""
    VIDEOS.mkdir(exist_ok=True)
    restore_warnings.clear()
    saved = []
    for folder in VIDEOS.iterdir():
        try:
            info = folder.lstat()
            linked = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            if not stat.S_ISDIR(info.st_mode) or linked:
                continue
            if not (folder / "job.json").exists() and not re.fullmatch(r"[a-f0-9]{32}", folder.name):
                continue
            saved.append(read_job(folder))
        except (OSError, ValueError, RecursionError, OverflowError) as exc:
            restore_warnings.append(folder.name)
            logging.warning("Falha ao carregar %s: %s", folder, exc)
    for job in sorted(saved, key=lambda j: j["created"]):
        if job["status"] in ("ready", "error"):
            jobs[job["id"]] = job
        else:
            enqueue(job, persist=False)


@app.get("/api/restore-warnings")
def recovery_warnings():
    return restore_warnings


@app.get("/")
def index():
    return Response(PAGE, media_type="text/html", headers={"Cache-Control": "no-cache"})


@app.get("/api/version")
def version():
    return {"version": VERSION}


@app.get("/api/languages")
def languages():
    return {code: names[0] for code, names in LANGUAGES.items()}


@app.get("/api/videos")
def list_videos():
    # cursos em ordem alfabética, "Sem curso" no fim; aulas na ordem escolhida
    with saving:
        snapshot = [job.copy() for job in jobs.values()]
    return sorted(snapshot, key=lambda j: (j["course"] == "", j["course"].lower(), j["order"], j["created"]))


@app.post("/api/videos")
async def upload(request: Request, name: str, target: str, voice: str, course: str = ""):
    # shortcut: copia o vídeo para a pasta do programa; usar o caminho original se o espaço em disco apertar
    job = new_job(Path(name).stem, target, voice, course)
    folder = VIDEOS / job["id"]
    folder.mkdir()
    try:
        with open(folder / "source", "wb") as f:
            async for chunk in request.stream():
                f.write(chunk)
    except (ClientDisconnect, OSError) as e:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(507, "Não foi possível copiar o vídeo. Confira o espaço livre no disco.") from e
    return enqueue(job)


@app.post("/api/links")
def add_link(url: str = Body(), target: str = Body(), voice: str = Body(), course: str = Body("")):
    if not url.startswith(("http://", "https://")):
        raise HTTPException(422, "Cole um link completo, começando com http.")
    try:
        playlist, entries = list_link(url)
    except UserError as e:
        raise HTTPException(422, str(e))
    added = []
    for name, link in entries:
        job = new_job(name, target, voice, course.strip() or playlist, url=link)
        (VIDEOS / job["id"]).mkdir()
        added.append(enqueue(job))
    return added


@app.post("/api/files")
async def upload_files(request: Request, kind: str, target: str, name: str, sizes: str,
                       direction: Literal["auto", "ltr", "rtl"] = "auto"):
    """Imagens e documentos. Várias imagens (as páginas de um capítulo) chegam juntas, uma depois da outra, e
    sizes diz onde cada uma termina."""
    try:
        sizes = [int(s) for s in sizes.split(",")]
    except ValueError:
        raise HTTPException(422)
    ext = Path(name).suffix.lower()
    if kind not in RUN or kind == "video" or target not in LANGUAGES or not sizes:
        raise HTTPException(422)
    if min(sizes) < 1:
        raise HTTPException(422, "O arquivo está vazio.")
    if len(sizes) > 2000:
        raise HTTPException(422, "Envie no máximo 2000 imagens de uma vez.")
    if kind == "document" and (ext not in DOCUMENTS or len(sizes) > 1):
        raise HTTPException(422, "Envie um PDF, EPUB, Word (.docx) ou texto (.txt).")
    job = {"id": uuid.uuid4().hex, "kind": kind, "name": Path(name).stem.strip()[:200] or "Sem nome", "ext": ext,
           "target": target, "course": "", "order": 0, "created": time.time()}
    if kind == "image":
        job["direction"] = direction
    folder = VIDEOS / job["id"]
    folder.mkdir()
    left, index, out = list(sizes), 0, None
    try:
        async for chunk in request.stream():
            while chunk:
                if out is None or not left[index]:
                    if out:
                        out.close()
                        index += 1
                    if index == len(sizes):
                        raise ValueError("chegou mais do que o combinado")
                    out = open(folder / f"source-{index}", "wb")
                part = chunk[:left[index]]
                out.write(part)
                left[index] -= len(part)
                chunk = chunk[len(part):]
        if index != len(sizes) - 1 or left[index]:
            raise ValueError("chegou menos do que o combinado")
    except (ClientDisconnect, OSError, ValueError) as e:
        if out:
            out.close()
        shutil.rmtree(folder, ignore_errors=True)
        if isinstance(e, ValueError):
            raise HTTPException(422, "O envio chegou incompleto. Tente de novo.") from e
        raise HTTPException(507, "Não foi possível copiar o arquivo. Confira o espaço livre no disco.") from e
    out.close()
    return enqueue(job)


class Lesson(BaseModel):
    id: str
    name: str
    course: str


@app.post("/api/organize")
def organize(lessons: list[Lesson]):
    """Grava a tela Editar playlist: nome, playlist e posição de cada vídeo, na ordem recebida."""
    with saving:
        for lesson in lessons:
            find(lesson.id)
            if not lesson.name.strip():
                raise HTTPException(422, "Todo vídeo precisa de um nome.")
        for position, lesson in enumerate(lessons):
            job, course = jobs[lesson.id], lesson.course.strip()[:200]
            order = position if course == job["course"] else next_order(course)
            changes = dict(name=lesson.name.strip()[:200], course=course, order=order)
            try:
                save_job({**job, **changes})
            except OSError as exc:
                raise HTTPException(507, "Não foi possível salvar todas as alterações da playlist.") from exc
            job.update(changes)


@app.post("/api/videos/{video_id}/retry")
def retry(video_id: str):
    with saving:
        job = find(video_id)
        if job["status"] != "error":
            raise HTTPException(409)
        return enqueue(job)


@app.delete("/api/videos/{video_id}")
def delete(video_id: str):
    with saving:
        job = find(video_id)
        try:
            (VIDEOS / video_id / "job.json").unlink(missing_ok=True)
        except OSError as exc:
            raise HTTPException(409, "Não foi possível excluir a tarefa. Confira as permissões da pasta videos.") from exc
        del jobs[video_id]
        if job["status"] != "processing":  # em andamento: quem apaga é o worker, ao parar
            shutil.rmtree(VIDEOS / video_id, ignore_errors=True)


@app.get("/api/videos/{video_id}/{file}")
def get_file(video_id: str, file: str, download: bool = False):
    job = find(video_id)
    path = VIDEOS / video_id / file
    if file in ("dubbed.vtt", "dubbed.srt") and not path.exists():
        # Vídeos antigos têm apenas a tradução nos tempos originais.
        path = path.with_name("translated" + path.suffix)
    if not FILES.fullmatch(file) or not path.exists():
        raise HTTPException(404)
    page = re.fullmatch(r"translated-(\d+)\.png", file) if job.get("pages", 1) > 1 else None
    name = f"{job['name']}{f' - página {page[1]}' if page else ''} ({LANGUAGES[job['target']][0]}){path.suffix}"
    return FileResponse(path, filename=name if download else None)


def run_live(target, pid):
    try:
        listen(target, pid, live_stop, live)
    except UserError as e:
        live["error"] = str(e)
    except Exception as e:
        traceback.print_exc()
        live["error"] = f"A legenda ao vivo parou. Ligue de novo. Detalhe técnico: {str(e)[:300]}"
    finally:
        live.update(on=False, status="")
        gpu.release()


@app.get("/api/live")
def live_state(response: Response):
    response.headers["Cache-Control"] = "no-store"  # o navegador não guarda o texto da aula no disco
    return live


@app.get("/api/live/programs")
def live_programs():
    try:
        found = programs()
    except OSError:  # sem saída de som ligada
        found = {}
    return sorted(({"pid": pid, "name": name} for pid, name in found.items()), key=lambda p: p["name"].lower())


@app.post("/api/live")
def live_start(target: Annotated[str, Body()], pid: Annotated[int, Body()] = 0):  # pid 0: todo o som
    if target not in LANGUAGES or pid < 0:
        raise HTTPException(422)
    if live["on"]:
        raise HTTPException(409, "A legenda ao vivo ainda está desligando. Espere um instante e tente de novo.")
    if game["on"]:
        raise HTTPException(409, "Desligue o Modo Gaming antes de iniciar a legenda ao vivo.")
    if not gpu.acquire(blocking=False):
        raise HTTPException(409, "Um vídeo está sendo traduzido agora, e os dois usam a placa de vídeo. "
                                 "Ligue a legenda ao vivo quando ele terminar, ou cancele a tradução.")
    try:
        check_tools()
    except UserError as e:
        gpu.release()
        raise HTTPException(422, str(e))
    live_stop.clear()
    live.update(on=True, status="loading", error="", target=target, program=program_name(pid) if pid else "", lines=[])
    threading.Thread(target=run_live, args=(target, pid), daemon=True).start()


@app.delete("/api/live")
def live_end():
    if live["on"]:
        live["status"] = "stopping"
        live_stop.set()


class GamingOptions(BaseModel):
    source: str
    target: str
    area: Literal["full", "bottom"] = "full"
    background: Literal["blur", "dark"] = "blur"
    fast: bool = False


def prepare_gaming():
    try:
        gaming.prepare()
    except Exception:
        # O início normal tenta carregar novamente e informa qualquer erro na interface.
        traceback.print_exc()
    finally:
        game_preparing.release()


@app.get("/api/gaming/sources")
def gaming_sources(response: Response):
    response.headers["Cache-Control"] = "no-store"
    if not game["on"] and game_preparing.acquire(blocking=False):
        threading.Thread(target=prepare_gaming, daemon=True).start()
    return [{"id": item["id"], "name": item["name"]} for item in gaming.win.sources()]


@app.get("/api/gaming")
def gaming_state(response: Response):
    response.headers["Cache-Control"] = "no-store"
    snapshot = game.copy()
    if snapshot["on"] and game_stop.is_set():
        snapshot["status"] = "stopping"
    elif snapshot["on"] and snapshot.get("blocked"):
        snapshot["status"] = "blocked"
    return snapshot


def run_game(session):
    try:
        session.run()
    except UserError as exc:
        game["error"] = str(exc)
    except Exception:
        traceback.print_exc()
        game["error"] = "A tradução de tela parou. Confira o Ollama e tente novamente em janela sem bordas."
    finally:
        game.update(on=False, status="", count=0, detected=0, hotkey=False, recent=[])
        gpu.release()


@app.post("/api/gaming")
def gaming_start(options: GamingOptions):
    if options.fast and options.target != "pt":
        raise HTTPException(422, "O modo rápido traduz do inglês para português.")
    source = next((s for s in gaming.win.sources() if s["id"] == options.source), None)
    if source is None or options.target not in LANGUAGES:
        raise HTTPException(422, "Atualize a lista e selecione uma janela ou monitor e um idioma.")
    if not gpu.acquire(blocking=False):
        raise HTTPException(409, "Já existe uma tradução em andamento. Aguarde o término ou desligue o modo ativo.")
    try:
        game_stop.clear()
        game.update(on=True, status="loading", error="", count=0, detected=0, hotkey=False, blocked=False, addon=False, recent=[],
                    previews=0, preview_error=False, review_slow=False, fast=options.fast,
                    source=options.source, target=options.target, area=options.area, background=options.background)
        session = gaming.Session(source, options.target, options.area, game, game_stop, options.background, options.fast)
        threading.Thread(target=run_game, args=(session,), daemon=True).start()
    except Exception:
        game["on"] = False
        gpu.release()
        raise


@app.delete("/api/gaming")
def gaming_end():
    if game["on"]:
        game_stop.set()


def open_window():
    for folder in (r"C:\Program Files (x86)", r"C:\Program Files"):
        edge = Path(folder, r"Microsoft\Edge\Application\msedge.exe")
        if edge.exists():
            subprocess.Popen([edge, f"--app={URL}"])  # janela própria, sem abas nem barra de endereço
            return
    webbrowser.open(URL)


def running_version():
    """A versão do MyTranslator que já está aberto; None se ele é de antes de existir /api/version."""
    try:
        with urllib.request.urlopen(URL + "/api/version", timeout=5) as response:
            return json.load(response)["version"]
    except (OSError, ValueError, KeyError):
        return None


def main():
    with socket.socket() as s:
        already_open = s.connect_ex(("127.0.0.1", PORT)) == 0
    if already_open:
        if running_version() != VERSION:  # o programa foi atualizado com a versão anterior ainda aberta
            print("Uma versão anterior do MyTranslator ainda está aberta, sem as novidades.\n"
                  "Feche a outra janela preta do MyTranslator e abra de novo. O que estava na fila continua de onde parou.")
            sys.exit(1)
        open_window()
        return
    restore()
    threading.Thread(target=worker, daemon=True).start()
    threading.Timer(1, open_window).start()
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="warning")


if __name__ == "__main__":
    main()
