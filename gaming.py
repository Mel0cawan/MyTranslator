"""Modo Gaming. Uma thread atende o Windows enquanto outra reconhece e traduz o quadro atual."""
import threading
import time
from collections import deque

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

import gaming_win as win
import gaming_addon
from images import CJK, FONT, FONTS, SIGN, fit, same_text
from pipeline import (IMAGE_TRANSLATOR, TRANSLATOR, IncompleteTranslation, UserError, has_model,
                      ollama, release_model, translate_line, translation_session)


def screen_detector():
    # A configuração de quadrinhos ampliaria uma faixa de legenda até 736 px de altura.
    from rapidocr import RapidOCR
    return RapidOCR(params={"Global.log_level": "warning", "Global.text_score": .65,
                            "Det.limit_type": "max", "Det.limit_side_len": 1536,
                            "EngineConfig.onnxruntime.intra_op_num_threads": 3,
                            "EngineConfig.onnxruntime.inter_op_num_threads": 1})


def blocks(found, size):
    """Une linhas de diálogo alinhadas, sem juntar botões ou colunas vizinhas."""
    if found.boxes is None:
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
            if (aligned and related and not block["text"].endswith((".", "!", "?", "。", "！", "？"))
                    and -.2 * h <= gap <= .65 * h and .7 <= h / block["line"] <= 1.4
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


def paint(size, labels, target, backgrounds=None, offset=(0, 0)):
    """Cobre só os retângulos reconhecidos. Usa a fonte indicada para o idioma de destino."""
    page = Image.new("RGBA", size)
    path = FONTS / FONT.get(target, SIGN)
    for i, (block, _) in enumerate(labels):
        x, y, r, b = block.get("background_box", block["box"])
        w, h = r - x, b - y
        x, y = x - offset[0], y - offset[1]
        if backgrounds is None:
            ImageDraw.Draw(page).rounded_rectangle((x - 3, y - 2, x + w + 2, y + h + 1), 4, fill=(10, 16, 24, 245))
        else:
            page.alpha_composite(blur_text(backgrounds[i], block["line"]), (x, y))
    for block, translation in labels:
        x, y, r, b = block["box"]
        w, h = r - x, b - y
        x, y = x - offset[0], y - offset[1]
        font, (lines,), step = fit(translation, [((0, 0), w, h)], path, block["line"] * .9, target in FONT)
        text = "\n".join(lines)
        spacing = max(1, round(step - font.size))
        stroke = max(1, round(font.size / 20)) if backgrounds is not None else 0
        opts = dict(font=font, spacing=spacing, align="center", stroke_width=stroke)
        left, top, right, bottom = ImageDraw.Draw(page).multiline_textbbox((0, 0), text, **opts)
        ink = Image.new("RGBA", (max(1, right - left), max(1, bottom - top)))
        ImageDraw.Draw(ink).multiline_text((-left, -top), text, fill="white", stroke_fill=(12, 16, 21, 220), **opts)
        ink.thumbnail((w, h), Image.Resampling.LANCZOS)
        page.alpha_composite(ink, (x + (w - ink.width) // 2, y + (h - ink.height) // 2))
    return page


def signature(frame):
    """Amostra em tons de cinza para dispensar OCR em telas estáticas."""
    return np.asarray(frame.convert("L").resize((max(1, frame.width // 4), max(1, frame.height // 4))))


def unchanged(a, b):
    return a is not None and a.shape == b.shape and np.count_nonzero(cv2.absdiff(a, b) > 18) < 8


def still_visible(frame, current):
    """Confere as bordas das letras, mesmo se o cenário mudou atrás da legenda."""
    def edges(image):
        crop = np.asarray(image.convert("L"))
        return cv2.Canny(crop, 65, 150)

    a, b = edges(frame), edges(current)
    if not cv2.countNonZero(a):
        return not cv2.countNonZero(b) and np.mean(cv2.absdiff(np.asarray(frame), np.asarray(current))) < 8
    kernel = np.ones((3, 3), np.uint8)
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
        if current == original or still_visible(original, current):
            valid.append(label)
            if blur:
                l, t, r, b = label[0]["background_box"]
                backgrounds.append(frame.crop((l - dx, t - dy, r - dx, b - dy)))
    return valid, backgrounds


class Session:
    def __init__(self, source, target, area, state, stop, background="blur"):
        self.source, self.target, self.area = source, target, area
        self.state, self.stop = state, stop
        self.background = background
        self.scene = None
        self.channel = None
        self.last_rect = None
        self.probe_at = self.last_frame_at = 0
        self.blocked = self.fallback = False
        self.output = None
        self.error = None

    def read(self):
        try:
            with win.physical_pixels(), translation_session():
                release_model(IMAGE_TRANSLATOR)
                if not has_model(TRANSLATOR):
                    raise UserError(f"Abra o Ollama e confira se o modelo {TRANSLATOR} está instalado.")
                if not self.stop.is_set():
                    ollama("generate", model=TRANSLATOR, options={"num_ctx": 4096}, keep_alive="45s", timeout=90)
                if not self.stop.is_set():
                    self.scan(screen_detector())
        except Exception as exc:
            self.error = exc
        finally:
            self.stop.set()

    def scan(self, detector):
        history = deque(maxlen=3)
        visible, previous, last_scene = {}, None, None
        while not self.stop.is_set():
            scene = self.scene
            if scene is not last_scene:
                previous, visible, last_scene = None, {}, scene
                history.clear()
            if not scene:
                self.state.update(status="waiting", count=0)
                self.stop.wait(.15)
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
                self.stop.wait(.25)
                continue
            previous = sample
            if sample.max() < 6:
                visible.clear()
                self.output = (scene, [], [])
                self.state.update(status="black", count=0, detected=0)
                self.stop.wait(.25)
                continue
            self.state["status"] = "reading"
            detected = blocks(detector(np.asarray(frame)[:, :, ::-1], use_cls=False), frame.size)
            if self.scene is not scene or self.stop.is_set():
                continue
            visible = {item["text"]: visible[item["text"]] for item in detected if item["text"] in visible}

            originals = {}

            def publish():
                labels = [(item, visible[item["text"]]) for item in detected
                          if item["text"] in visible and not same_text(item["text"], visible[item["text"]])]
                boxes = [item["box"] for item, _ in labels]
                for box in boxes:
                    if box not in originals:
                        originals[box] = frame.crop(box)
                self.output = (scene, labels, [originals[box] for box in boxes])
                self.state.update(detected=len(detected))

            publish()
            misses, translated_any = 0, False
            for item in detected:
                text = item["text"]
                if text in visible:
                    continue
                if self.scene is not scene or self.stop.is_set():
                    break
                left, top, right, bottom = item["box"]
                x, y = scene[:2]
                region = (x + left, y + top, x + right, y + bottom)
                original = frame.crop(item["box"])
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
                        previous = None
                        misses += 1
                        if misses >= 2:
                            break
                        continue
                    misses = 0
                    if self.scene is not scene or self.stop.is_set():
                        break
                self.state["status"] = "translating"
                translated_any = True
                dialogue = len(text) >= 18 or text.endswith((".", "?", "!", "。", "？", "！"))
                try:
                    translated = translate_line(text, list(history) if dialogue else [], self.target, "game")
                except IncompleteTranslation:
                    translated = text
                if self.scene is not scene or self.stop.is_set():
                    break
                if win.bounds(self.source, self.area) != scene:
                    break
                # Confere apenas o trecho, sem copiar o monitor inteiro a cada frase.
                if not current_text():
                    previous = None
                    continue
                visible[text] = translated
                if dialogue and translated != text:
                    history.append({"text": text, "translation": translated})
                publish()
            self.state["status"] = "watching"
            self.stop.wait(.2)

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
                    refresh_at = time.monotonic() + .25
                    if shown == (labels, backgrounds):
                        continue
                    if labels:
                        # Limita também o bitmap do Windows à região ocupada pelas traduções.
                        left, top, right, bottom = label_bounds(labels)
                        x, y = max(0, left - 3), max(0, top - 2)
                        r = min(rect[2] - rect[0], right + 3)
                        b = min(rect[3] - rect[1], bottom + 2)
                        page = paint((r - x, b - y), labels, self.target, backgrounds, (x, y))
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
