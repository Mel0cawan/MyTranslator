"""Imagens: tirinhas, quadrinhos e mangá. Acha cada bloco de texto, lê, traduz e escreve a tradução no lugar.

O detector de texto (RapidOCR) diz onde está o texto; o Gemma lê cada bloco, porque lê bem qualquer idioma,
inclusive japonês na vertical, e depois traduz. O texto original é apagado e a tradução é escrita no balão.
"""
import base64
import io
import json
import re
import zipfile
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from pipeline import TRANSLATOR, UserError, ollama, save, translate_line

FONTS = Path("C:/Windows/Fonts")
# cara de quadrinho onde dá; japonês, coreano e chinês precisam de fontes com esses caracteres
FONT = {"ja": "YuGothB.ttc", "ko": "malgunbd.ttf", "zh": "msyhbd.ttc"}
COMIC = "comicbd.ttf"
KANA = re.compile(r"[\u3040-\u30ff]")  # japonês: o mangá é lido da direita para a esquerda
READ = ("Transcribe the text in this image exactly as written, in its original language and script. "
        "Join the lines of one sentence with spaces. If there is no readable text, reply with an empty text.")
READ_FORMAT = {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]}
_detector = None


def natural(name):
    """"página 2" antes de "página 10"."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", name)]


def open_image(data):
    try:
        image = Image.open(io.BytesIO(data))
        image.load()
    except Exception as e:
        raise UserError("Um dos arquivos não é uma imagem ou está corrompido.") from e
    return image.convert("RGB")


def load_pages(folder):
    """Abre o que foi enviado como páginas, na ordem: imagens soltas, um .zip ou .cbz de imagens, ou um PDF escaneado."""
    pages = []
    for source in sorted(folder.glob("source-*"), key=lambda p: int(p.name.split("-")[1])):
        head = source.read_bytes()[:5]
        if head[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(source) as z:
                for info in sorted((i for i in z.infolist() if not i.is_dir()), key=lambda i: natural(i.filename)):
                    try:
                        pages.append(open_image(z.read(info)))
                    except UserError:
                        pass  # arquivos que não são imagem, como o ComicInfo.xml dos .cbz
        elif head == b"%PDF-":
            import pymupdf
            with pymupdf.open(source) as pdf:
                for page in pdf:
                    pixels = page.get_pixmap(dpi=150)
                    pages.append(Image.frombytes("RGB", (pixels.width, pixels.height), pixels.samples))
        else:
            pages.append(open_image(source.read_bytes()))
    if not pages:
        raise UserError("Nenhuma imagem foi encontrada nos arquivos enviados.")
    return pages


def group(rects):
    """Junta as linhas de um mesmo balão: retângulos que se tocam depois de crescer pouco mais de meia linha."""
    parent = list(range(len(rects)))

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    def grown(r):
        g = min(r[2] - r[0], r[3] - r[1]) * 0.6  # a grossura da linha, vale também para colunas verticais
        return r[0] - g, r[1] - g, r[2] + g, r[3] + g

    for i in range(len(rects)):
        for j in range(i):
            a, b = grown(rects[i]), grown(rects[j])
            if a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]:
                parent[root(i)] = root(j)
    blocks = {}
    for i, r in enumerate(rects):
        line = min(r[2] - r[0], r[3] - r[1])
        b = blocks.setdefault(root(i), {"box": list(r), "line": line})
        b["box"] = [min(b["box"][0], r[0]), min(b["box"][1], r[1]), max(b["box"][2], r[2]), max(b["box"][3], r[3])]
        b["line"] = min(b["line"], line)
    return list(blocks.values())


def find_blocks(image):
    global _detector
    if _detector is None:
        from rapidocr import RapidOCR
        _detector = RapidOCR(params={"Global.log_level": "warning"})
    found = _detector(np.asarray(image)[:, :, ::-1], use_det=True, use_cls=False, use_rec=False).boxes
    if found is None:  # página sem texto
        return []
    return group([[int(min(q[:, 0])), int(min(q[:, 1])), int(max(q[:, 0])), int(max(q[:, 1]))] for q in np.asarray(found)])


def read_text(image, box):
    """O Gemma lê o bloco recortado; o recorte vai num quadrado para não chegar esticado."""
    x1, y1, x2, y2 = box
    crop = image.crop((max(0, x1 - 6), max(0, y1 - 6), min(image.width, x2 + 6), min(image.height, y2 + 6)))
    side = max(crop.size)
    square = Image.new("RGB", (side, side), tuple(int(c) for c in np.median(np.asarray(crop).reshape(-1, 3), axis=0)))
    square.paste(crop, ((side - crop.width) // 2, (side - crop.height) // 2))
    buffer = io.BytesIO()
    square.save(buffer, "PNG")
    reply = ollama("chat", model=TRANSLATOR, format=READ_FORMAT, options={"temperature": 0},
                   messages=[{"role": "user", "content": READ, "images": [base64.b64encode(buffer.getvalue()).decode()]}])
    try:
        return " ".join(json.loads(reply["message"]["content"]).get("text", "").split())
    except (ValueError, AttributeError):
        return ""


def sentence_case(text):
    """Quadrinhos costumam vir todo em maiúsculas, e o tradutor erra mais assim ("LIGHTHOUSE" vira ilha)."""
    return re.sub(r"(^|[.!?…]\s+)(\w)", lambda m: m.group(1) + m.group(2).upper(), text.lower())


def reading_order(blocks, height):
    """De cima para baixo, em faixas; dentro da faixa, da esquerda para a direita, ou ao contrário no mangá."""
    rtl = sum(bool(KANA.search(b["text"])) for b in blocks) * 2 > len(blocks)
    band = max(1, height / 8)
    return sorted(blocks, key=lambda b: (round((b["box"][1] + b["box"][3]) / 2 / band),
                                         -(b["box"][0] + b["box"][2]) if rtl else b["box"][0] + b["box"][2]))


def erase(pixels, box):
    """Apaga o texto original. Fundo liso (o branco do balão) é pintado da mesma cor; fundo desenhado é reconstruído."""
    h, w = pixels.shape[:2]
    x1, y1, x2, y2 = max(0, box[0] - 2), max(0, box[1] - 2), min(w, box[2] + 2), min(h, box[3] + 2)
    around = pixels[max(0, y1 - 4):y2 + 4, max(0, x1 - 4):x2 + 4].astype(int)
    border = np.concatenate([around[:4].reshape(-1, 3), around[-4:].reshape(-1, 3),
                             around[:, :4].reshape(-1, 3), around[:, -4:].reshape(-1, 3)])
    color = np.median(border, axis=0)
    # liso: quase toda a volta tem a mesma cor, mesmo que a borda do balão passe perto
    plain = (np.abs(border - color).max(axis=1) < 40).mean() > 0.75
    if plain:
        pixels[y1:y2, x1:x2] = color
    else:
        top, left = max(0, y1 - 20), max(0, x1 - 20)
        window = pixels[top:min(h, y2 + 20), left:min(w, x2 + 20)]
        mask = np.zeros(window.shape[:2], np.uint8)
        mask[y1 - top:y2 - top, x1 - left:x2 - left] = 255
        window[:] = cv2.inpaint(np.ascontiguousarray(window), mask, 5, cv2.INPAINT_TELEA)
    return color, plain


def space(pixels, box):
    """Onde escrever: o miolo do balão, achado pela cor do fundo a partir do texto apagado, ou o próprio bloco."""
    x1, y1, x2, y2 = box
    h, w = pixels.shape[:2]
    mask = np.zeros((h + 2, w + 2), np.uint8)
    cv2.floodFill(np.ascontiguousarray(pixels), mask, ((x1 + x2) // 2, (y1 + y2) // 2), 0, (12,) * 3, (12,) * 3,
                  4 | cv2.FLOODFILL_MASK_ONLY | (255 << 8))
    ys, xs = np.nonzero(mask[1:-1, 1:-1])
    if len(xs) and (xs.max() - xs.min()) * (ys.max() - ys.min()) <= 10 * (x2 - x1) * (y2 - y1):
        # balão: o texto cabe no retângulo dentro da elipse, uns 70% dela
        cx, cy = (xs.min() + xs.max()) / 2, (ys.min() + ys.max()) / 2
        half_w, half_h = (xs.max() - xs.min()) * 0.36, (ys.max() - ys.min()) * 0.36
        return [min(cx - half_w, x1), min(cy - half_h, y1), max(cx + half_w, x2), max(cy + half_h, y2)]
    pad = (x2 - x1) * 0.08  # texto solto na página: só um pouco além do original
    return [x1 - pad, y1, x2 + pad, y2]


def wrap(text, font, width, by_char):
    """Quebra em linhas que cabem na largura; japonês, chinês e coreano quebram em qualquer letra."""
    lines, line = [], ""
    for token in (list(text) if by_char else text.split()):
        candidate = line + token if by_char or not line else f"{line} {token}"
        if line and font.getlength(candidate) > width:
            lines.append(line)
            line = token
        else:
            line = candidate
    return lines + [line] if line else lines


def fit(text, area, font_path, largest, by_char):
    """O maior tamanho de letra em que a tradução inteira cabe na área."""
    width, height = area[2] - area[0], area[3] - area[1]
    for size in range(max(10, min(60, int(largest))), 7, -1):
        font = ImageFont.truetype(str(font_path), size)
        lines = wrap(text, font, width, by_char)
        if len(lines) * size * 1.2 <= height and all(font.getlength(line) <= width for line in lines):
            break
    return font, lines, size * 1.2


def draw_page(image, blocks, target):
    pixels = np.array(image)
    painted = [(b, *erase(pixels, b["box"])) for b in blocks]
    h, w = pixels.shape[:2]
    areas = [[max(0, a[0]), max(0, a[1]), min(w, a[2]), min(h, a[3])]  # depois de apagar tudo, para o balão aparecer inteiro
             for a in (space(pixels, b["box"]) for b in blocks)]
    page = Image.fromarray(pixels)
    pen = ImageDraw.Draw(page)
    for (block, color, plain), area in zip(painted, areas):
        font, lines, line_height = fit(block["translation"], area, FONTS / FONT.get(target, COMIC),
                                       block["line"] * 1.1, target in FONT)
        dark = plain and color.mean() < 110
        ink, outline = ("white", None) if dark else ("black", None if plain else "white")
        y = (area[1] + area[3]) / 2 - len(lines) * line_height / 2
        for line in lines:
            pen.text(((area[0] + area[2]) / 2 - font.getlength(line) / 2, y), line, font=font, fill=ink,
                     stroke_width=2 if outline else 0, stroke_fill=outline)
            y += line_height
    return page


def png(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def translate_images(folder, job, report):
    target, results = job["target"], folder / "pages.json"
    data = json.loads(results.read_text("utf-8")) if results.exists() else {}
    if "count" not in data:
        report("prepare", 0)
        pages = load_pages(folder)
        for n, page in enumerate(pages, 1):
            save(folder / f"original-{n}.png", png(page))
        data = {"count": len(pages), "pages": {}}
        save(results, json.dumps(data))
    count = job["pages"] = data["count"]
    previous = []  # os balões das páginas anteriores ajudam a manter nomes e tom
    for n in range(1, count + 1):
        if str(n) in data["pages"]:
            previous += data["pages"][str(n)]
            continue
        report("read", (n - 1) / count, page=n)
        image = Image.open(folder / f"original-{n}.png").convert("RGB")
        blocks = find_blocks(image)
        for b in blocks:
            b["text"] = read_text(image, b["box"])
        blocks = reading_order([b for b in blocks if any(c.isalnum() for c in b["text"])], image.height)
        report("translate", (n - 0.6) / count, page=n)
        for b in blocks:
            caps = b["text"] == b["text"].upper() != b["text"].lower()  # japonês não tem maiúsculas
            line = {"text": sentence_case(b["text"]) if caps else b["text"]}
            line["translation"] = translate_line(line["text"], previous[-4:], target, "comic")
            previous.append(line)
            b["translation"] = line["translation"].upper() if caps else line["translation"]  # mantém o estilo
        report("draw", (n - 0.2) / count, page=n)
        save(folder / f"translated-{n}.png", png(draw_page(image, blocks, target)))
        data["pages"][str(n)] = blocks
        save(results, json.dumps(data, ensure_ascii=False))
    if count > 1:  # capítulo inteiro num arquivo só, que os leitores de quadrinhos abrem
        report("draw", 1, page=count)
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as z:
            for n in range(1, count + 1):
                z.write(folder / f"translated-{n}.png", f"{n:04}.png")
        save(folder / "translated.cbz", buffer.getvalue())
