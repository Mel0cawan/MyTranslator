"""Modo Gaming. Captura, reconhecimento e tradução avançam sem acumular quadros antigos."""
import math
import os
import re
import threading
import time
from difflib import SequenceMatcher
from collections import deque
from functools import lru_cache

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import gaming_win as win
import gaming_addon
import gaming_fast
from images import CJK, FONT, FONTS, SIGN, fit, same_text
from pipeline import (IMAGE_TRANSLATOR, TRANSLATOR, IncompleteTranslation, UserError, has_model,
                      ollama, release_model, translate_line, translation_session)


@lru_cache(maxsize=1)
def screen_detector():
    # A configuração de quadrinhos ampliaria uma faixa de legenda até 736 px de altura.
    from rapidocr import RapidOCR
    return RapidOCR(params={"Global.log_level": "warning", "Global.text_score": .65,
                            "Det.limit_type": "max", "Det.limit_side_len": 1536,
                            "EngineConfig.onnxruntime.intra_op_num_threads": min(5, max(3, (os.cpu_count() or 1) // 3)),
                            "EngineConfig.onnxruntime.inter_op_num_threads": 1})


def prepare():
    """Carrega apenas os modelos ao abrir o painel, sem capturar a tela."""
    detector = screen_detector()
    # RapidOCR 3.10 adia a criação das sessões ONNX até a primeira imagem.
    for name in ("_load_det_model", "_load_rec_model"):
        load = getattr(detector, name, None)
        if load:
            load()
    if gaming_fast.installed():
        gaming_fast.models()


def blocks(found, size):
    """Une linhas de diálogo alinhadas, sem juntar botões ou colunas vizinhas."""
    if getattr(found, "boxes", None) is None or getattr(found, "txts", None) is None or found.scores is None:
        return []
    lines = []
    for quad, raw, score in zip(found.boxes, found.txts, found.scores):
        text = " ".join(raw.split())
        if score < 0.7 or not any(c.isalpha() for c in text):
            continue
        points = np.asarray(quad)
        x, y = np.maximum(0, np.floor(points.min(axis=0))).astype(int).tolist()
        r, b = np.minimum(size, np.ceil(points.max(axis=0))).astype(int).tolist()
        if r > x and b > y:
            lines.append((x, y, r, b, text))
    # O detector pode cortar uma frase no espaço entre palavras, em caixas até sobrepostas.
    rows = []
    for x, y, r, b, text in sorted(lines):
        for i in reversed(range(len(rows))):
            left, top, right, bottom, first = rows[i]
            small, big = sorted((bottom - top, b - y))
            if (big <= 1.5 * small and min(b, bottom) - max(y, top) >= .65 * big
                    and -.6 * small <= x - right <= .45 * small and r > right):
                space = "" if CJK.search(text + first) else " "
                rows[i] = (left, min(top, y), r, max(bottom, b), first + space + text)
                break
        else:
            rows.append((x, y, r, b, text))
    result = []
    for x, y, r, b, text in sorted(rows, key=lambda line: (line[1], line[0])):
        h = b - y
        for block in reversed(result):
            left, top, right, bottom = block["box"]
            gap = y - bottom
            aligned = min(abs(x - left), abs((x + r - left - right) / 2)) <= h
            related = len(block["text"]) >= (8 if CJK.search(block["text"]) else 18)
            overlap = .35 if text[0].islower() and abs(x - left) <= h / 2 else .2
            if (aligned and related and not block["text"].endswith((".", "!", "?", "。", "！", "？"))
                    and -overlap * h <= gap <= .65 * h and .7 <= h / block["line"] <= 1.4
                    and min(right, r) - max(left, x) >= .5 * min(r - x, right - left)):
                block["box"] = (min(left, x), top, max(right, r), b)
                block["text"] += ("" if CJK.search(text) else " ") + text
                break
        else:
            result.append({"text": text, "box": (x, y, r, b), "line": h})
    return result


def blur_text(background, line):
    """Filtra traços finos antes de desfocar para não espalhar a cor das letras pela caixa."""
    w, h = background.size
    scale = min(1, 16 / max(1, line))
    small = background.resize((max(1, round(w * scale)), max(1, round(h * scale))), Image.Resampling.NEAREST)
    clean = cv2.medianBlur(np.asarray(small), 9)
    blurred = Image.fromarray(clean).filter(ImageFilter.GaussianBlur(max(1, line * scale * .22)))
    blurred = blurred.resize((w, h), Image.Resampling.BILINEAR)
    feather = max(1, min(w / 4, h / 4, line * .14))
    dx, dy = np.arange(w, dtype=np.float32), np.arange(h, dtype=np.float32)
    distance = np.minimum(np.minimum(dx, w - 1 - dx), np.minimum(dy, h - 1 - dy)[:, None])
    alpha = np.minimum(255, (distance + .5) * (255 / feather)).astype(np.uint8)
    blurred.putalpha(Image.fromarray(alpha))
    return blurred


def paint(size, labels, target, backgrounds=None, offset=(0, 0), ink_cache=None):
    """Cobre só os retângulos reconhecidos. Usa a fonte indicada para o idioma de destino."""
    page = Image.new("RGBA", size)
    path = FONTS / FONT.get(target, SIGN)
    for i, (block, _) in enumerate(labels):
        x, y, r, b = block.get("background_box", block["box"])
        w, h = r - x, b - y
        x, y = x - offset[0], y - offset[1]
        if block.get("reading"):
            continue
        if backgrounds is None:
            ImageDraw.Draw(page).rounded_rectangle((x - 3, y - 2, x + w + 2, y + h + 1), 4, fill=(10, 16, 24, 245))
        else:
            page.alpha_composite(blur_text(backgrounds[i], block["line"]), (x, y))
    for block, translation in labels:
        x, y, r, b = block["box"]
        w, h = r - x, b - y
        x, y = x - offset[0], y - offset[1]
        key = (translation, target, w, h, block["line"], backgrounds is not None, bool(block.get("reading")))
        if ink_cache is not None and key in ink_cache:
            ink = ink_cache[key]
            page.alpha_composite(ink, (x + (w - ink.width) // 2, y + (h - ink.height) // 2))
            continue
        font, (lines,), step = fit(translation, [((0, 0), w, h)], path, block["line"] * .9, target in FONT)
        text = "\n".join(lines)
        spacing = max(1, round(step - font.size))
        stroke = (max(2, round(font.size / 12)) if block.get("reading") else
                  max(1, round(font.size / 20)) if backgrounds is not None else 0)
        opts = dict(font=font, spacing=spacing, align="center", stroke_width=stroke)
        left, top, right, bottom = ImageDraw.Draw(page).multiline_textbbox((0, 0), text, **opts)
        # O Pillow pode devolver limites fracionários em linhas centralizadas.
        ink = Image.new("RGBA", (max(1, math.ceil(right - left)), max(1, math.ceil(bottom - top))))
        ImageDraw.Draw(ink).multiline_text((-left, -top), text, fill="white", stroke_fill=(12, 16, 21, 220), **opts)
        ink.thumbnail((w, h), Image.Resampling.LANCZOS)
        if ink_cache is not None and ink.width * ink.height <= 100_000:
            if len(ink_cache) >= 48:
                ink_cache.pop(next(iter(ink_cache)))
            ink_cache[key] = ink
        page.alpha_composite(ink, (x + (w - ink.width) // 2, y + (h - ink.height) // 2))
    return page


def signature(frame):
    """Amostra em tons de cinza para dispensar OCR em telas estáticas."""
    return np.asarray(frame.convert("L").resize((max(1, frame.width // 4), max(1, frame.height // 4))))


def unchanged(a, b):
    return a is not None and a.shape == b.shape and np.count_nonzero(cv2.absdiff(a, b) > 18) < 8


def still_visible(frame, current):
    """Confere as bordas das letras, mesmo se o cenário mudou atrás da legenda."""
    if frame == current:
        return True
    kernel = np.ones((3, 3), np.uint8)
    gray = [np.asarray(image.convert("L")) for image in (frame, current)]
    # Em cenários movimentados, bordas fracas do fundo podem coincidir por acaso.
    # Isole primeiro os traços de alto contraste das legendas com contorno.
    a, b = [cv2.Canny(crop, 65, 150) for crop in gray]
    strong = cv2.morphologyEx(gray[0], cv2.MORPH_GRADIENT, kernel)
    letters = cv2.bitwise_and(a, cv2.compare(strong, 145, cv2.CMP_GT))
    if cv2.countNonZero(letters) >= max(12, a.size // 80):
        a = letters
        strong = cv2.morphologyEx(gray[1], cv2.MORPH_GRADIENT, kernel)
        b = cv2.bitwise_and(b, cv2.compare(strong, 145, cv2.CMP_GT))
    if not cv2.countNonZero(a):
        return not cv2.countNonZero(b) and np.mean(cv2.absdiff(np.asarray(frame), np.asarray(current))) < 8
    def matches(src, dst):
        matched = cv2.bitwise_and(src, cv2.dilate(dst, kernel))
        return cv2.countNonZero(matched) >= .68 * cv2.countNonZero(src)
    return matches(a, b) and matches(b, a)


def label_bounds(labels):
    left, top, right, bottom = zip(*(item.get("background_box", item["box"]) for item, _ in labels))
    return min(left), min(top), max(right), max(bottom)


def with_margin(item, scene):
    # Deixa a transição do desfoque fora das letras, sem ler além da área selecionada.
    x, y, r, b = item["box"]
    pad = max(3, round(item["line"] * .22))
    box = (max(0, x - pad), max(0, y - pad),
           min(scene[2] - scene[0], r + pad), min(scene[3] - scene[1], b + pad))
    return dict(item, background_box=box)


def refresh_labels(scene, labels, originals, blur, frame=None):
    """Valida cada ocorrência durante o OCR e a tradução, mesmo quando o modelo demora."""
    x, y = scene[:2]
    valid, backgrounds = [], [] if blur else None
    if not labels:
        return valid, backgrounds
    if blur:
        labels = [(with_margin(item, scene), text) for item, text in labels]
    # Uma única captura por atualização, mesmo em menus com muitos itens.
    dx, dy, r, b = label_bounds(labels)
    frame = frame.crop((dx, dy, r, b)) if frame is not None else win.capture((x + dx, y + dy, x + r, y + b))
    for label, original in zip(labels, originals):
        left, top, right, bottom = label[0]["box"]
        current = frame.crop((left - dx, top - dy, right - dx, bottom - dy))
        if still_visible(original, current):
            valid.append(label)
            if blur:
                l, t, r, b = label[0]["background_box"]
                backgrounds.append(frame.crop((l - dx, t - dy, r - dx, b - dy)))
    return valid, backgrounds


def is_dialogue(text):
    return len(text) >= 18 or text.endswith((".", "?", "!", "。", "？", "！"))


def dialogue_key(text):
    # O OCR alterna entre I e l no pronome inglês e perde pontos nas hesitações.
    text = re.sub(r"^[Il](?:\.{2,}\s*| )I\b", "I... I", text)
    return re.sub(r"\.{2,}", "...", text.replace(" ", ""))


def stabilize_subtitles(detected, history):
    """Recupera espaços e letras repetidas perdidos pelo OCR sem esperar outro quadro."""
    # Uma última palavra curta costuma receber uma caixa menor que as linhas acima.
    for i in range(len(detected) - 1, 0, -1):
        head, tail = detected[i-1:i+1]
        if (len(head["text"]) < 55 or not head["text"][-1].isalpha()
                or not re.fullmatch(r"[a-z]{2,16}[.!?]+", tail["text"])):
            continue
        x, y, r, b = head["box"]
        left, top, right, bottom = tail["box"]
        h = head["line"]
        if (abs(left-x) <= .65*h and right <= r and -.45*h <= top-b <= .8*h
                and bottom > b and .48*h <= tail["line"] <= 1.35*h):
            head["text"] += " " + tail["text"]
            head["box"] = (min(left, x), y, r, bottom)
            detected.pop(i)
    raw = [(item["box"], item["text"]) for item in detected]
    for item in detected:
        box, text = item["box"], item["text"]
        # Um l minúsculo entre maiúsculas costuma ser o I de um nome em caixa alta.
        text = re.sub(r"\b[A-Z]{2,}l[A-Z]+\b", lambda m: m[0].replace("l", "I"), text)
        text = re.sub(r"(?<!\w)l(?='(?:ve|ll|m|d)\b)", "I", text)
        item["text"] = text
        if len(text) < 8 or not text.isascii() or any(c.isdigit() for c in text):
            continue
        nearby = []
        for frame in history:
            match = next((s for bounds, s in frame
                          if max(abs(a - b) for a, b in zip(box, bounds)) <= .4 * item["line"]), None)
            if not match:
                break
            nearby.append(match)
        key = dialogue_key(text)
        for old in sorted(nearby, key=len, reverse=True):
            if (old != text and dialogue_key(old) == key and len(old) >= len(text)
                    and not re.search(r"(?<=[A-Z])l(?=[A-Z])|(?<!\w)l'", old)
                    and not re.search(r"\b[A-Za-z] [a-z]\b", old)
                    and (len(old) > len(text) or old.startswith("I..."))):
                item["text"] = old
                break
            if len(old) <= len(text):
                continue
            if (len(nearby) >= 2 and nearby[0] == nearby[1] == old and len(old) == len(text) + 1
                    and any(old[:m.start()] + old[m.start()+1:] == text
                            for m in re.finditer(r"([a-z])\1", old))):
                item["text"] = old
                break
    history.appendleft(raw)


def ready_subtitles(detected, previous, progressive=False):
    """Evita traduzir cada prefixo durante a animação de escrita."""
    ready = []
    for item in detected:
        text = item["text"]
        if text in previous or text.rstrip('”"’)]').endswith((".", "?", "!", "…", "。", "？", "！")):
            ready.append(item)
        elif progressive:
            # Mostra só as frases completas enquanto a última ainda está mudando.
            parts = gaming_fast.sentences(text)
            if len(parts) > 1:
                ready.append(dict(item, text=" ".join(parts[:-1]), partial=True))
    return ready


def speaker_label(item, detected):
    """Nome destacado acima da fala, como em caixas de diálogo de RPGs."""
    words = item["text"].split()
    if not 1 <= len(words) <= 3 or not all(w.isalpha() and w.istitle() for w in words):
        return False
    x, _, r, bottom = item["box"]
    height = item["line"]
    return any(.4 * height < other["box"][1] - bottom < 2.5 * height
               and other["box"][0] < r and other["box"][2] > x and is_dialogue(other["text"])
               for other in detected)


MENU_PT = {
    "new game": "Novo jogo", "continue": "Continuar", "resume": "Retomar", "resume game": "Retomar jogo",
    "load game": "Carregar jogo", "save game": "Salvar jogo", "save": "Salvar", "load": "Carregar",
    "options": "Opções", "settings": "Configurações", "controls": "Controles", "graphics": "Gráficos",
    "audio": "Áudio", "subtitles": "Legendas", "language": "Idioma", "difficulty": "Dificuldade",
    "main menu": "Menu principal", "return to title": "Voltar ao título", "back": "Voltar",
    "credits": "Créditos", "quit": "Sair", "exit": "Sair", "exit game": "Sair do jogo",
    "menu": "Menu", "help": "Ajuda", "close": "Fechar", "cancel": "Cancelar", "confirm": "Confirmar",
    "change outfit": "Trocar roupa", "to title screen": "Voltar ao título", "log": "Histórico",
    "inventory": "Inventário", "profile": "Perfil", "friends": "Amigos", "next": "Avançar",
    "account link": "Vincular conta", "data link": "Vincular dados", "enter code": "Inserir código",
    "trophy room": "Sala de troféus", "agenda": "Agenda", "glossary": "Glossário",
    "support": "Suporte", "privacy policy": "Política de privacidade", "terms of use": "Termos de uso",
    "quit game": "Sair do jogo", "exit to desktop": "Sair para a área de trabalho",
    "press any key": "Pressione qualquer tecla", "press start": "Pressione Start",
}

ACTION_PT = {
    f"{action} to {verb}": f"{prompt} para {meaning}"
    for action, prompt in (("tap", "Toque"), ("click", "Clique"), ("press any key", "Pressione qualquer tecla"))
    for verb, meaning in (("start", "iniciar"), ("continue", "continuar"), ("skip", "pular"), ("play", "jogar"))
}


def menu_translations(detected, target):
    # Rótulos isolados são ambíguos. Instruções completas não dependem do menu.
    if target != "pt":
        return {}
    found = {item["text"]: MENU_PT[item["text"].casefold()] for item in detected
             if item["text"].casefold() in MENU_PT}
    if len(set(found.values())) < 2:
        found.clear()
    for item in detected:
        key = item["text"].casefold()
        if key in ACTION_PT:
            found[item["text"]] = ACTION_PT[key]
    return found


def translation_order(detected, pending, sequence):
    """Prioriza frases e mantém a vez de textos que sobreviveram a uma nova leitura."""
    first_seen = {item["text"]: pending.get(item["text"], sequence) for item in detected}
    pending.clear()
    pending.update(first_seen)
    def priority(item):
        text = item["text"]
        age = sequence - first_seen[text]
        # Novas leituras de logotipos não devem deixar os botões esperando indefinidamente.
        sentence = text.endswith((".", "?", "!", "。", "？", "！")) or len(text.split()) >= 5
        bonus = 2 if sentence else 1 if is_dialogue(text) else 0
        return first_seen[text] - bonus, -age
    return sorted(detected, key=priority)


def metadata_label(text):
    return bool(re.fullmatch(r"(?:ver(?:sion)?\.?|v)\s*\d+(?:\.\d+)+", text, re.I)
                or text.startswith("©") or re.fullmatch(r"[\w&-]+,?\s+(?:inc|ltd|corp)\.", text, re.I))


class ReadingTime:
    """Reserva tempo de leitura independente para até duas falas recentes."""
    def __init__(self):
        self.lines = {}

    def extend(self, labels, rect, now):
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        if h < 160 or w < 320:
            return labels
        visible = {item["text"] for item, _ in labels}
        for source, (_, deadline) in list(self.lines.items()):
            if source not in visible and now >= deadline:
                del self.lines[source]
        for item, text in labels:
            source = item["text"]
            if (item["box"][1] < .35*h or not source.endswith((".", "!", "?", "…"))
                    or source in self.lines or len(text) < 3):
                continue
            # Uma frase que cresce durante a digitação substitui a sua versão parcial.
            for old in list(self.lines):
                if old not in visible and (source.startswith(old) or source.endswith(" " + old)
                        or dialogue_key(old) == dialogue_key(source) or
                        (len(old) >= 16 and SequenceMatcher(None, old, source).ratio() > .88)):
                    del self.lines[old]
            self.lines[source] = (text, now + min(12, max(2.5, .9 + len(text) / 16)))
        while len(self.lines) > 3:
            del self.lines[next(iter(self.lines))]
        held = [(s, t) for s, (t, _) in self.lines.items() if s not in visible][-2:]
        if not held:
            return labels
        # Usa só o espaço livre. Um ícone no canto não deve apagar a legenda.
        left, right = w//12, w-w//12
        limit = int(.32*h)
        top = 4
        gaps = []
        obstacles = (item.get("background_box", item["box"]) for item, _ in labels)
        for x, y, r, b in sorted(obstacles, key=lambda box: box[1]):
            if x < right and r > left and y < limit + 4:
                gaps.append((top, y - 4))
                top = max(top, b + 4)
        gaps.append((top, limit))
        top, bottom = max(gaps, key=lambda gap: gap[1] - gap[0])
        if bottom - top < .12*h:
            return labels
        if bottom - top < .24*h:
            held = held[-1:]
        result = list(labels)
        step = (bottom - top) // len(held)
        for i, (source, text) in enumerate(held):
            box = (left, top + i*step, right, top + (i+1)*step - 4)
            extra = {"box": box, "line": round(.085*h), "text": source, "reading": True}
            result.append((extra, "Anterior · " + text))
        return result


class Session:
    def __init__(self, source, target, area, state, stop, background="blur", fast=False):
        self.source, self.target, self.area = source, target, area
        self.fast = fast
        self.state, self.stop = state, stop
        self.background = background
        self.scene = None
        self.channel = None
        self.last_rect = None
        self.probe_at = self.last_frame_at = 0
        self.blocked = self.fallback = False
        self.output = None
        self.error = None
        self.latest = None
        self.ready = threading.Event()
        self.rescan = threading.Event()
        self.preview = None
        self.output_lock = threading.Lock()
        self.reviewed = {}

    def read(self):
        try:
            with win.physical_pixels(), translation_session():
                self.scan()
        except Exception as exc:
            self.error = exc
        finally:
            self.stop.set()

    def scan(self, detector=None):
        if self.fast:
            self.watch(detector)
            if self.error:
                raise self.error
            return
        # Inicializa o OCR em paralelo com o modelo. Só a thread atual chama o Ollama.
        watcher = threading.Thread(target=self.watch, args=(detector,), daemon=True)
        watcher.start()
        try:
            if detector is None:
                release_model(IMAGE_TRANSLATOR)
                if not self.stop.is_set() and not has_model(TRANSLATOR):
                    raise UserError(f"Abra o Ollama e confira se o modelo {TRANSLATOR} está instalado.")
                if not self.stop.is_set():
                    ollama("generate", model=TRANSLATOR, options={"num_ctx": 4096}, keep_alive="45s", timeout=90)
            self.translate_latest()
        finally:
            self.stop.set()
            watcher.join()
        if self.error:
            raise self.error

    def watch(self, detector):
        try:
            with win.physical_pixels():
                if detector is None and self.target == "pt" and gaming_fast.installed():
                    try:
                        self.preview = gaming_fast.Preview()
                    except (ImportError, OSError, RuntimeError, ValueError):
                        self.state["preview_error"] = True
                if self.fast and not self.preview:
                    raise UserError("Modelo rápido ausente. Execute .venv\\Scripts\\python gaming_fast.py ou use o modo com revisão.")
                self.recognize(detector if detector is not None else screen_detector())
        except Exception as exc:
            self.error = exc
            self.stop.set()
            self.ready.set()

    def recognize(self, detector):
        previous = last_scene = None
        last_texts = set()
        history = deque(maxlen=3)
        while not self.stop.is_set():
            scene = self.scene
            if scene is not last_scene:
                last_texts.clear()
                history.clear()
            if scene is not last_scene or self.rescan.is_set():
                previous, last_scene = None, scene
                self.rescan.clear()
            if not scene:
                self.state.update(status="waiting", count=0)
                self.stop.wait(.08)
                continue
            if win.bounds(self.source, self.area) != scene:
                self.stop.wait(.06)
                continue
            channel = self.channel
            frame = channel.frame if channel else win.capture(scene)
            if (frame is None or self.scene is not scene or self.stop.is_set() or win.bounds(self.source, self.area) != scene
                    or (not channel and win.capture_blocked(scene))):
                self.stop.wait(.06)
                continue
            sample = signature(frame)
            if unchanged(previous, sample):
                self.stop.wait(.1)
                continue
            previous = sample
            if sample.max() < 6:
                detected = []
                self.output = (scene, [], [])
                self.state.update(status="black", count=0, detected=0)
            else:
                if self.state.get("status") not in ("loading", "translating"):
                    self.state["status"] = "reading"
                pixels = cv2.cvtColor(np.asarray(frame), cv2.COLOR_RGB2BGR)
                detected = blocks(detector(pixels, use_cls=False), frame.size)
            if self.scene is not scene or self.stop.is_set():
                continue
            if self.area == "bottom":
                if self.fast:
                    stabilize_subtitles(detected, history)
                ready = ready_subtitles(detected, last_texts, progressive=self.fast)
                last_texts = {item["text"] for item in detected}
                if len(ready) != len(detected) or any(item.get("partial") for item in ready):
                    previous = None  # Confirme também se o fundo parou de mudar.
                detected = ready
            # A próxima leitura substitui a anterior mesmo durante uma inferência demorada.
            originals = {item["box"]: frame.crop(item["box"]) for item in detected}
            direct = menu_translations(detected, self.target)
            if self.preview:
                try:
                    eligible = [i for i in detected if not metadata_label(i["text"])
                                and not (self.area == "bottom" and speaker_label(i, detected))]
                    drafts = self.preview.translate((i["text"] for i in eligible
                                                     if not self.fast or i["text"] not in direct), english=self.fast)
                    for item in eligible:
                        if item["text"] in drafts and item["text"] not in direct:
                            item["preview"] = drafts[item["text"]]
                except (OSError, RuntimeError, ValueError):
                    if self.fast:
                        raise UserError("Erro no modelo rápido. Use a tradução com revisão.")
                    self.preview = None
                    self.state["preview_error"] = True
            if self.scene is not scene or self.stop.is_set():
                continue
            with self.output_lock:
                if not self.latest or self.latest[0] is not scene:
                    self.reviewed = {}
                if self.fast:
                    prior = {i["text"] for i in self.latest[2]} if self.latest and self.latest[0] is scene else set()
                    new = [i["preview"] for i in detected if "preview" in i and i["text"] not in prior
                           and is_dialogue(i["text"]) and not same_text(i["text"], i["preview"])]
                    if new:
                        self.state["recent"] = (new[::-1] + self.state.get("recent", []))[:6]
                    if self.state.get("status") != "black":
                        self.state["status"] = "watching"
                self.latest = (scene, channel, detected, originals)
                if self.preview or self.state.get("status") == "loading":
                    self.reviewed = {i["text"]: self.reviewed[i["text"]] for i in detected if i["text"] in self.reviewed}
                    self._display(scene, detected, originals, self.reviewed | direct)
            self.ready.set()
            self.stop.wait(.05)

    def publish(self, scene, detected, originals, visible):
        with self.output_lock:
            if self.latest and self.latest[2] is not detected:
                return
            self.reviewed = visible.copy()
            self._display(scene, detected, originals, visible)

    def _display(self, scene, detected, originals, visible):
        labels = []
        previews = 0
        for item in detected:
            text = item["text"]
            value = visible.get(text, item.get("preview"))
            if value and not same_text(text, value):
                labels.append((item, value))
                previews += text not in visible
        self.state["previews"] = 0 if self.fast else previews
        self.output = (scene, labels, [originals[item["box"]] for item, _ in labels])
        self.state["detected"] = len(detected)

    def translate_latest(self):
        history, recent = deque(maxlen=3), deque(maxlen=6)
        visible, last_scene, processed = {}, None, None
        pending, sequence = {}, 0
        while not self.stop.is_set():
            if not self.ready.wait(.1):
                continue
            self.ready.clear()
            batch = self.latest
            if batch is None or batch is processed:
                continue
            processed = batch
            scene, channel, detected, originals = batch
            if self.scene is not scene or self.stop.is_set():
                continue
            if scene is not last_scene:
                visible, last_scene = {}, scene
                history.clear()
                pending.clear()
            visible = {item["text"]: visible[item["text"]] for item in detected if item["text"] in visible}

            visible.update(menu_translations(detected, self.target))
            self.publish(scene, detected, originals, visible)
            misses, translated_any = 0, False
            moved = {}
            sequence += 1
            for item in translation_order(detected, pending, sequence):
                text = item["text"]
                if text in visible or text in moved or metadata_label(text):
                    continue
                if self.scene is not scene or self.stop.is_set() or self.latest is not batch:
                    break
                left, top, right, bottom = item["box"]
                x, y = scene[:2]
                region = (x + left, y + top, x + right, y + bottom)
                original = originals[item["box"]]
                def current_text():
                    if not channel:
                        return still_visible(original, win.capture(region))
                    latest = channel.frame
                    return latest is not None and still_visible(original, latest.crop(item["box"]))

                # Um menu pode desaparecer durante a primeira tradução. Não enfileire o restante.
                if translated_any:
                    if win.bounds(self.source, self.area) != scene:
                        break
                    if not current_text():
                        self.rescan.set()
                        misses += 1
                        if misses >= 2:
                            break
                        continue
                    misses = 0
                    if self.scene is not scene or self.stop.is_set():
                        break
                self.state["status"] = "translating"
                translated_any = True
                dialogue = is_dialogue(text)
                try:
                    translated = translate_line(text, list(history) if dialogue else [], self.target, "game")
                    self.state["review_slow"] = False
                except TimeoutError:
                    if not self.preview:
                        raise
                    self.state["review_slow"] = True
                    self.stop.wait(2)
                    self.rescan.set()
                    break
                except IncompleteTranslation:
                    translated = text
                if self.scene is not scene or self.stop.is_set():
                    break
                if win.bounds(self.source, self.area) != scene:
                    break
                if dialogue and not same_text(text, translated) and (not history or history[-1]["text"] != text):
                    history.append({"text": text, "translation": translated})
                    recent.appendleft(translated)
                    self.state["recent"] = list(recent)
                if self.latest is not batch:
                    # Só será reaproveitado se a nova leitura ainda contiver esse texto.
                    visible[text] = translated
                    break
                if not current_text():
                    # Durante a animação o texto pode mudar de posição. Só use o resultado
                    # na próxima leitura se o OCR confirmar a mesma frase na nova caixa.
                    moved[text] = translated
                    self.rescan.set()
                    continue
                visible[text] = translated
                self.publish(scene, detected, originals, visible)
            visible.update(moved)
            if self.scene is scene and self.latest is batch and self.state.get("status") != "black":
                self.state["status"] = "watching"

    def capture_source(self, rect, now):
        """Escolhe a captura da janela em foco e descarta a imagem ao trocar de origem."""
        moved = rect != self.last_rect
        self.last_rect = rect
        if moved:
            self.fallback = False
            if self.channel:
                self.scene = None
                self.channel.close()
                self.channel = None
        if not rect:
            self.state["addon"] = False
            return None

        if moved or now >= self.probe_at:
            self.probe_at = now + .25
            self.blocked = win.capture_blocked(rect)
            # O DXGI pode confirmar tela cheia sem o driver sinalizar bloqueio ao Windows.
            if not self.channel and (self.blocked or not self.fallback) and self.source.get("id", "").startswith("window:"):
                full = rect if self.area == "full" else win.bounds(self.source, "full")
                if full and (self.blocked or win.covers_monitor(full)):
                    self.channel = gaming_addon.connect(self.source, self.area)
                    if self.channel:
                        self.last_frame_at = now

        active = self.channel is not None and self.channel.poll(rect)
        if active:
            self.last_frame_at = now
        elif self.channel and not self.blocked and now - self.last_frame_at >= 2:
            # Não interrompa a captura normal a cada nova tentativa em jogos incompatíveis.
            self.channel.close()
            self.channel = None
            self.fallback = True
        paused = not active and (self.blocked or self.channel is not None)
        self.state.update(blocked=paused, addon=active)
        return None if paused else rect

    def run(self):
        reader = threading.Thread(target=self.read, daemon=True)
        try:
            with win.physical_pixels(), win.Overlay() as overlay:
                self.state["hotkey"] = overlay.hotkey
                self.state["status"] = "waiting"
                shown = None
                reading = ReadingTime()
                ink_cache = {}
                checked, refresh_at = None, 0
                start = time.monotonic() + (2 if "rect" in self.source else 0)
                while not self.stop.wait(.06) and overlay.pump():
                    now = time.monotonic()
                    bounds = win.bounds(self.source, self.area) if now >= start else None
                    previous_channel = self.channel
                    rect = self.capture_source(bounds, now)
                    if rect != self.scene or previous_channel is not self.channel:
                        self.scene = (*rect,) if rect else None
                        self.state.update(count=0, detected=0)
                        overlay.hide()
                        reading = ReadingTime()
                        ink_cache.clear()
                        shown = None
                        if rect and reader.ident is None:
                            self.state["status"] = "loading"
                            reader.start()
                    output = self.output
                    if not rect or not output or output[0] is not self.scene:
                        continue
                    if checked is output and time.monotonic() < refresh_at:
                        continue
                    checked = output
                    labels, backgrounds = refresh_labels(*output, self.background == "blur",
                                                         self.channel.frame if self.channel else None)
                    if self.fast and self.area == "bottom":
                        if self.state.get("status") == "black":
                            reading = ReadingTime()
                        else:
                            labels = reading.extend(labels, rect, time.monotonic())
                    refresh_at = time.monotonic() + .25
                    if shown == (labels, backgrounds):
                        continue
                    if labels:
                        # Limita também o bitmap do Windows à região ocupada pelas traduções.
                        left, top, right, bottom = label_bounds(labels)
                        x, y = max(0, left - 3), max(0, top - 2)
                        r = min(rect[2] - rect[0], right + 3)
                        b = min(rect[3] - rect[1], bottom + 2)
                        page = paint((r - x, b - y), labels, self.target, backgrounds, (x, y), ink_cache)
                        if self.stop.is_set() or win.bounds(self.source, self.area) != rect:
                            continue
                        if self.channel:
                            self.channel.show(x, y, page)
                        else:
                            overlay.show((rect[0] + x, rect[1] + y), page)
                    else:
                        (self.channel or overlay).hide()
                    self.state["count"] = len(labels)
                    shown = (labels, backgrounds)
        finally:
            self.stop.set()
            if self.channel:
                self.channel.close()
            self.state["status"] = "stopping"
            if reader.is_alive():
                reader.join()
        if self.error:
            raise self.error
