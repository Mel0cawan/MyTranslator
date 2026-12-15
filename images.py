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

from pipeline import (IMAGE_TRANSLATOR, TRANSLATOR, UserError, has_model, ollama, save, source_language,
                      preserves_details, translate_line, translate_plain)

FONTS = Path("C:/Windows/Fonts")
# letra de quadrinho em falas e efeitos, letra reta em placas; japonês, coreano e chinês precisam de fontes com esses caracteres
FONT = {"ja": "YuGothB.ttc", "ko": "malgunbd.ttf", "zh": "msyhbd.ttc"}
COMIC, SIGN = "comicbd.ttf", "segoeuib.ttf"
KANA = re.compile(r"[\u3040-\u30ff]")  # japonês: o mangá é lido da direita para a esquerda
CJK = re.compile(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")  # japonês, chinês e coreano
READ = ("Transcribe the text in this image exactly as written, in its original language and script. "
        "Join the lines of one sentence with spaces. Also say what it is: speech (dialogue or narration), "
        "a sound effect (a noise or onomatopoeia), a sign (a sign, label, title or button), "
        "or a signature (the artist's name, handle or watermark, usually small and in a corner). "
        "If there is no readable text, reply with an empty text.")
READ_FORMAT = {"type": "object", "properties": {"text": {"type": "string"},
                                                "kind": {"type": "string", "enum": ["speech", "sound effect", "sign", "signature"]}},
               "required": ["text", "kind"]}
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
    for source in sorted(folder.glob("source-*"), key=lambda p: int(p.name.split("-")[1])):
        with source.open("rb") as stream:
            head = stream.read(5)
        if head[:4] == b"PK\x03\x04":
            with zipfile.ZipFile(source) as z:
                for info in sorted((i for i in z.infolist() if not i.is_dir()), key=lambda i: natural(i.filename)):
                    try:
                        yield open_image(z.read(info))
                    except UserError:
                        pass  # arquivos que não são imagem, como o ComicInfo.xml dos .cbz
        elif head == b"%PDF-":
            import pymupdf
            with pymupdf.open(source) as pdf:
                for page in pdf:
                    pixels = page.get_pixmap(dpi=150)
                    yield Image.frombytes("RGB", (pixels.width, pixels.height), pixels.samples)
        else:
            yield open_image(source.read_bytes())


def shape(quad, width, height):
    """O detector marca cada linha com um quadrilátero, inclinado se o texto está inclinado."""
    q = np.asarray(quad, float)
    top, bottom = q[1] - q[0], q[2] - q[3]
    length = (np.hypot(*top) + np.hypot(*bottom)) / 2
    tall = (np.hypot(*(q[3] - q[0])) + np.hypot(*(q[2] - q[1]))) / 2
    rect = [max(0, int(q[:, 0].min())), max(0, int(q[:, 1].min())),
            min(width, int(q[:, 0].max()) + 1), min(height, int(q[:, 1].max()) + 1)]
    return {"quad": q.astype(int).tolist(), "rect": rect, "thick": float(min(length, tall)), "length": float(length),
            "tall": float(tall), "center": q.mean(axis=0).tolist(),
            "angle": float(np.degrees(np.arctan2(top[1] + bottom[1], top[0] + bottom[0])))}


def color_groups(pixels, inside, k):
    """As k cores que mais aparecem nas linhas, quanto cada uma aparece e o quanto ela fica na borda das linhas, onde o
    detector deixa uma folga em volta das letras: o fundo aparece ali, as letras quase não."""
    cv2.setRNGSeed(0)
    _, groups, centers = cv2.kmeans(pixels[inside > 0].astype(np.float32), k, None,
                                    (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 20, 1.0), 2, cv2.KMEANS_PP_CENTERS)
    edge = inside - cv2.erode(inside, np.ones((9, 9), np.uint8), borderType=cv2.BORDER_CONSTANT, borderValue=0)
    near = np.linalg.norm(pixels[edge > 0].astype(np.float32)[:, None] - centers[None], axis=2).argmin(axis=1)
    count = np.bincount(groups.ravel(), minlength=k)
    return centers, np.bincount(near, minlength=k) / (count + 1), count / count.sum()


def two_colors(pixels, inside):
    """O fundo e as letras de um texto: das duas cores que mais aparecem nas linhas, o fundo é a que fica mais na borda
    delas. A borda sozinha engana quando a linha passa um pouco da placa, e a cor de maior área engana com letras grossas."""
    centers, edge, _ = color_groups(pixels, inside, 2)
    return (centers[0], centers[1]) if edge[0] >= edge[1] else (centers[1], centers[0])


def line_colors(pixels, quad):
    """A cor do fundo e a das letras de uma linha."""
    q = np.int32(quad)
    x1, y1 = np.maximum(q.min(axis=0), 0)
    x2, y2 = q.max(axis=0) + 1
    window = pixels[y1:y2, x1:x2]
    inside = np.zeros(window.shape[:2], np.uint8)
    cv2.fillPoly(inside, [q - (x1, y1)], 1)
    if inside.sum() < 20:
        color = np.median(window.reshape(-1, 3), axis=0).tolist()
        return color, color
    return [c.tolist() for c in two_colors(window, inside)]


def open_share(mask, inside):
    """Quanto do que a máscara marca dentro das linhas se liga, pela própria máscara, à borda da janela."""
    count, parts = cv2.connectedComponents(mask.astype(np.uint8))
    edge = np.unique(np.concatenate([parts[0], parts[-1], parts[:, 0], parts[:, -1]]))
    marked = (mask > 0) & (inside > 0)
    return float(np.isin(parts[marked], edge[edge > 0]).mean()) if marked.any() else 0.0


def same_surface(pixels, a, b):
    """Se as duas linhas estão no mesmo fundo contínuo, como a mesma placa: dá para ir de uma à outra passando só por
    pixels da cor do fundo delas. Duas placas da mesma cor separadas por uma moldura ficam separadas."""
    x1, y1 = min(a["rect"][0], b["rect"][0]), min(a["rect"][1], b["rect"][1])
    x2, y2 = max(a["rect"][2], b["rect"][2]), max(a["rect"][3], b["rect"][3])
    window = pixels[y1:y2, x1:x2].astype(np.float32)
    like = (np.linalg.norm(window - a["bg"], axis=2) < 30) | (np.linalg.norm(window - b["bg"], axis=2) < 30)
    _, parts = cv2.connectedComponents(like.astype(np.uint8), connectivity=4)

    def surface(line):
        r = line["rect"]
        found = parts[r[1] - y1:r[3] - y1, r[0] - x1:r[2] - x1]
        found = found[found > 0]
        return int(np.bincount(found).argmax()) if found.size else -1

    return surface(a) == surface(b) != -1


def light_regions(pixels):
    """As áreas claras da página, separadas pelas linhas escuras do desenho: o miolo de cada balão é uma delas."""
    gray = cv2.cvtColor(np.ascontiguousarray(pixels), cv2.COLOR_RGB2GRAY)
    _, labels, stats, _ = cv2.connectedComponentsWithStats((gray > 200).astype(np.uint8), connectivity=4)
    return labels, stats


def most(labels, rect):
    """A área clara que mais aparece no retângulo; 0 se ele não tem nada claro."""
    inside = labels[rect[1]:rect[3], rect[0]:rect[2]]
    inside = inside[inside > 0]
    return int(np.bincount(inside).argmax()) if inside.size else 0


def bubble_at(labels, stats, rect):
    """O balão em volta de uma linha: a área clara e fechada onde ela está. None quando o texto está solto na página
    ou em cima do desenho."""
    label = most(labels, rect)
    if not label:
        return None
    x, y, w, h, area = (int(v) for v in stats[label])
    height, width = labels.shape
    closed = x > 0 and y > 0 and x + w < width and y + h < height  # o que encosta na borda da imagem é fundo
    return label if closed and (rect[2] - rect[0]) * (rect[3] - rect[1]) < area < 0.25 * width * height else None


def interior(labels, stats, label):
    """O miolo do balão com as letras dentro: a área clara com os buracos das letras preenchidos."""
    x, y, w, h = (int(v) for v in stats[label][:4])
    region = (labels[y:y + h, x:x + w] == label).astype(np.uint8)
    contours, _ = cv2.findContours(region, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    filled = np.zeros_like(region)
    cv2.drawContours(filled, contours, -1, 1, -1)
    return x, y, region, filled


def inside_rect(filled):
    """O maior retângulo (x1, y1, x2, y2) que cabe inteiro na área marcada. Num balão oval ele tem o formato do balão."""
    step = max(1, max(filled.shape) // 160)  # numa grade menor, para ser rápido
    grid = filled[::step, ::step] > 0
    heights, best, found = np.zeros(grid.shape[1] + 1, int), 0, None
    for y, row in enumerate(grid):  # o maior retângulo sob o "histograma" de cada linha
        heights[:-1] = np.where(row, heights[:-1] + 1, 0)
        stack = []
        for x, h in enumerate(heights):
            start = x
            while stack and stack[-1][1] >= h:
                start, top = stack.pop()
                if top * (x - start) > best:
                    best, found = top * (x - start), (start, y + 1 - top, x, y + 1)
            stack.append((start, h))
    if found is None:
        return 0, 0, 0, 0
    x1, y1, x2, y2 = found
    return x1 * step, y1 * step, (x2 - 1) * step + 1, (y2 - 1) * step + 1


def text_areas(filled):
    """Onde escrever num balão (centro x, centro y, largura, altura), com margem da borda: o maior retângulo dentro dele.
    Num quadro de formato irregular, como um em L, também o segundo maior, para o texto seguir pelas duas partes como
    no original."""
    first = inside_rect(filled)
    rest = filled.copy()
    rest[first[1]:first[3], first[0]:first[2]] = 0
    second = inside_rect(rest)
    size = lambda r: (r[2] - r[0]) * (r[3] - r[1])
    areas = [first]
    if size(first) < 0.65 * np.count_nonzero(filled) and size(second) >= 0.4 * size(first):
        areas = sorted([first, second], key=lambda r: (r[1], -r[2]))  # de cima para baixo
    return [((r[0] + r[2]) / 2, (r[1] + r[3]) / 2, (r[2] - r[0]) * 0.92, (r[3] - r[1]) * 0.92) for r in areas]


def stacked(a, b):
    """Linhas seguidas de um mesmo parágrafo: uma logo embaixo da outra e alinhadas (no texto em pé, colunas lado a
    lado), como a legenda de um meme em cima de uma foto."""
    i, j = (0, 1) if a["length"] >= a["tall"] else (1, 0)  # o eixo ao longo da linha e o eixo de uma linha à outra
    ra, rb = a["rect"], b["rect"]
    along = min(ra[i + 2], rb[i + 2]) - max(ra[i], rb[i])
    gap = max(ra[j], rb[j]) - min(ra[j + 2], rb[j + 2])
    return along >= 0.5 * min(ra[i + 2] - ra[i], rb[i + 2] - rb[i]) and gap < 0.8 * min(a["thick"], b["thick"])


def group(lines, joined=lambda a, b: True):
    """Junta as linhas de um mesmo balão. Fora de balão, junta linhas próximas com o mesmo fundo e a mesma inclinação,
    como as de uma placa, mesmo com letras de tamanhos diferentes; e linhas empilhadas com a mesma cor de letra, como
    a legenda de um meme, mesmo com a foto mudando atrás delas. Placas vizinhas de cores diferentes ficam separadas,
    e um efeito gigante não vira uma frase só com o texto pequeno ao lado."""
    parent = list(range(len(lines)))

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    for i, a in enumerate(lines):
        for j in range(i):
            b = lines[j]
            if a["bubble"] is not None or b["bubble"] is not None:
                same = a["bubble"] == b["bubble"]
            else:
                small, big = sorted((a["thick"], b["thick"]))
                g = small * 0.6  # pouco mais de meia linha de cada lado
                ra, rb = a["rect"], b["rect"]
                # perto e alinhadas: uma embaixo da outra ou na mesma fileira; encostar só pela quina, como um título
                # entre dois rótulos lado a lado, não junta
                share = max((min(ra[k + 2], rb[k + 2]) - max(ra[k], rb[k])) / min(ra[k + 2] - ra[k], rb[k + 2] - rb[k])
                            for k in (0, 1))
                near = big <= 3 * small and abs(a["angle"] - b["angle"]) < 12 and share >= 0.5 \
                    and ra[0] - g < rb[2] + g and rb[0] - g < ra[2] + g and ra[1] - g < rb[3] + g and rb[1] - g < ra[3] + g
                same = near and (np.linalg.norm(np.subtract(a["bg"], b["bg"])) < 30 and joined(a, b) or
                                 big <= 1.5 * small and np.linalg.norm(np.subtract(a["ink"], b["ink"])) < 40 and stacked(a, b))
            if same:
                parent[root(i)] = root(j)
    groups = {}
    for i, line in enumerate(lines):
        groups.setdefault(root(i), []).append(line)
    return list(groups.values())


def find_blocks(image):
    """Os blocos de texto da página e se cada um está num balão ou solto, numa placa ou no desenho."""
    global _detector
    if _detector is None:
        from rapidocr import RapidOCR
        _detector = RapidOCR(params={"Global.log_level": "warning", "Global.text_score": 0})  # todas as linhas
    pixels = np.asarray(image)
    found = _detector(pixels[:, :, ::-1], use_det=True, use_cls=False, use_rec=True)
    if found.boxes is None:  # página sem texto
        return []
    labels, stats = light_regions(pixels)
    lines = [shape(q, image.width, image.height) for q in np.asarray(found.boxes)]
    for line, text, score in zip(lines, found.txts, found.scores):
        line["ocr"], line["score"] = text, float(score)
    for line in lines:
        line["bubble"] = bubble_at(labels, stats, line["rect"])
        line["bg"], line["ink"] = line_colors(pixels, line["quad"])
    blocks = []
    for members in group(lines, lambda a, b: same_surface(pixels, a, b)):
        block = {"box": [min(l["rect"][0] for l in members), min(l["rect"][1] for l in members),
                         max(l["rect"][2] for l in members), max(l["rect"][3] for l in members)],
                 "line": max(l["thick"] for l in members), "quads": [l["quad"] for l in members], "where": "free"}
        # o que o leitor de texto do detector leu, na ordem: colunas em pé da direita para a esquerda, como no mangá
        upright = sum(l["tall"] > l["length"] for l in members) * 2 > len(members)
        members.sort(key=lambda l: -l["center"][0] if upright else (l["center"][1], l["center"][0]))
        pieces = [l.get("ocr", "") for l in members]
        block["ocr"] = ("" if CJK.search("".join(pieces)) else " ").join(pieces)
        block["sure"] = min(l.get("score", 0) for l in members)
        label = members[0]["bubble"]
        if label is not None:  # o balão inteiro: assim entram também letras que o detector não marcou
            x, y, w, h = (int(v) for v in stats[label][:4])
            block.update(where="bubble", box=[x, y, x + w, y + h])
        blocks.append(block)
    return blocks


def frame(quads):
    """O retângulo inclinado que cobre as linhas do bloco: centro, largura, altura e inclinação. Linhas em pé, como
    as do japonês vertical, ficam sem inclinação."""
    lines = [shape(q, 1 << 30, 1 << 30) for q in quads]
    angle = float(np.mean([l["angle"] for l in lines]))
    if any(l["length"] < l["tall"] for l in lines) or abs(angle) > 45:
        angle = 0.0
    points = np.concatenate([np.float32(q) for q in quads])
    center = points.mean(axis=0)
    local = (points - center) @ turn(angle).T
    low, high = local.min(axis=0), local.max(axis=0)
    return center + ((low + high) / 2) @ turn(angle), float(high[0] - low[0]), float(high[1] - low[1]), angle


def turn(angle):
    t = np.radians(angle)
    return np.array([[np.cos(t), np.sin(t)], [-np.sin(t), np.cos(t)]])


def corners(mid, width, height, angle):
    local = np.array([[-width, -height], [width, -height], [width, height], [-width, height]]) / 2
    return np.float32(mid + local @ turn(angle))


def read_text(image, block):
    """O Gemma lê o bloco e diz se é fala, som ou placa. O balão vai inteiro; fora de balão, as linhas vão
    endireitadas e sem o texto vizinho, que um recorte reto de uma linha inclinada acabaria pegando."""
    if block["where"] == "bubble":
        x1, y1, x2, y2 = block["box"]
        crop = image.crop((max(0, x1 - 6), max(0, y1 - 6), min(image.width, x2 + 6), min(image.height, y2 + 6)))
    else:
        mid, width, height, angle = frame(block["quads"])
        pad = block["line"] * 0.08
        width, height = width + 2 * pad, height + 2 * pad
        straight = cv2.getPerspectiveTransform(corners(mid, width, height, angle),
                                               np.float32([[0, 0], [width, 0], [width, height], [0, height]]))
        crop = Image.fromarray(cv2.warpPerspective(np.asarray(image), straight, (int(width), int(height)),
                                                   borderMode=cv2.BORDER_REPLICATE))
    # letra pequena chega ampliada: escrita à mão e miúda, um Z parece um 2 ("JEE2" em vez de "JEEZ")
    zoom = min(4.0, max(1.0, 100 / max(block["line"], 1)), 1600 / max(crop.size))
    if zoom > 1:
        crop = crop.resize((round(crop.width * zoom), round(crop.height * zoom)), Image.LANCZOS)
    side = max(crop.size)  # num quadrado, para não chegar esticado
    square = Image.new("RGB", (side, side), tuple(int(c) for c in np.median(np.asarray(crop).reshape(-1, 3), axis=0)))
    square.paste(crop, ((side - crop.width) // 2, (side - crop.height) // 2))
    buffer = io.BytesIO()
    square.save(buffer, "PNG")
    reply = ollama("chat", model=TRANSLATOR, format=READ_FORMAT, options={"temperature": 0},
                   messages=[{"role": "user", "content": READ, "images": [base64.b64encode(buffer.getvalue()).decode()]}])
    try:
        found = json.loads(reply["message"]["content"])
        return " ".join(found.get("text", "").split()), found.get("kind", "speech")
    except (ValueError, AttributeError):
        return "", "speech"


def sentence_case(text):
    """Quadrinhos costumam vir todo em maiúsculas, e o tradutor erra mais assim ("LIGHTHOUSE" vira ilha)."""
    return re.sub(r"(^|[.!?…]\s+)(\w)", lambda m: m.group(1) + m.group(2).upper(), text.lower())


def reading_order(blocks, height, direction="auto"):
    """Agrupa vizinhos pela sobreposição vertical, sem dividir uma dupla na borda de uma faixa fixa."""
    dialogue = [b for b in blocks if talks(b)] or blocks
    japanese = sum(bool(KANA.search(b["text"])) for b in dialogue)
    rtl = direction == "rtl" or (direction == "auto" and japanese and japanese * 2 >= len(dialogue))
    rows = []
    for block in sorted(blocks, key=lambda b: b["box"][1]):
        _, top, _, bottom = block["box"]
        if rows:
            # A interseção comum evita que um balão alto una duas fileiras diferentes.
            low, high, row = rows[-1]
            overlap = min(high, bottom) - top
            if overlap > 0 and (overlap >= 0.35 * min(high - low, bottom - top) or top - low < min(8, height * .006)):
                rows[-1] = (top, min(high, bottom), row)
                row.append(block)
                continue
        rows.append((top, bottom, [block]))
    return [b for _, _, row in rows for b in sorted(row, key=lambda b: b["box"][0] + b["box"][2], reverse=bool(rtl))]


def letters(original, block):
    """As letras de um bloco fora de balão, a cor delas e a do contorno, se houver. Cada pixel é comparado
    com o fundo logo em volta dele, e não com uma cor só: assim um fundo em degradê, como uma placa com brilho por cima,
    não confunde. Só contam formas quase inteiras dentro das linhas: uma sombra da mesma cor que continua para fora
    delas, como a de um rosto, fica, e um símbolo que o detector cortou pela metade, como uma seta, também."""
    h, w = original.shape[:2]
    margin = int(max(20, block["line"]))
    x1, y1 = max(0, block["box"][0] - margin), max(0, block["box"][1] - margin)
    x2, y2 = min(w, block["box"][2] + margin), min(h, block["box"][3] + margin)
    window = original[y1:y2, x1:x2].astype(np.float32)
    inside = np.zeros(window.shape[:2], np.uint8)
    for quad in block["quads"]:
        cv2.fillPoly(inside, [np.int32(quad) - (x1, y1)], 1)
    bg, ink = two_colors(window, inside)
    reach = int(block["line"] * 0.5)
    # letra clara e grossa que enche a linha, como a de um meme, parece o fundo: o que se tem por fundo são ilhas dentro
    # das linhas, a outra cor se liga ao resto da imagem, e em volta das linhas está essa outra cor
    near_bg = np.linalg.norm(window - bg, axis=-1) < np.linalg.norm(window - ink, axis=-1)
    inner = cv2.dilate(inside, np.ones((reach // 2 * 2 + 1,) * 2, np.uint8))
    rings = (inner - inside, cv2.dilate(inside, np.ones((2 * reach + 1,) * 2, np.uint8)) - inner)
    if open_share(near_bg, inside) < 0.4 and open_share(~near_bg, inside) > 0.9 \
            and all(r.any() and (~near_bg[r > 0]).mean() > 0.6 for r in rings):
        bg, ink = ink, bg
    contrast = float(np.linalg.norm(ink - bg))
    toward = (window - bg) @ ((ink - bg) / max(contrast, 1))  # quanto cada pixel puxa para a cor das letras
    wide = max(3, int(block["line"] * 0.5))  # mais largo que um traço de letra: a abertura apaga as letras e deixa o fundo
    lift = np.clip(toward - cv2.morphologyEx(toward, cv2.MORPH_OPEN, np.ones((wide, wide), np.uint8)), 0, 255).astype(np.uint8)
    cut, _ = cv2.threshold(lift[inside > 0].reshape(-1, 1), 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    peak = cv2.dilate(lift, np.ones((wide, wide), np.uint8))  # o contraste da letra mais forte ali perto
    # letra: metade do contraste das vizinhas, para pegar letras apagadas por um brilho; ou metade do contraste típico,
    # para não perder as que estão ao lado de algo muito claro, como uma estrela
    mask = ((lift > 0.5 * peak) | (lift > 0.5 * cut)) & (peak > max(12, cut * 0.4))
    # outras cores além do fundo e das letras: uma que aparece na borda é fundo com textura, como listras, e não é letra;
    # uma que só aparece junto das letras é o contorno delas
    centers, edge, share = color_groups(window, inside, 4)
    along = (centers - bg) @ (ink - bg) / max(contrast, 1) ** 2
    off = np.linalg.norm(centers - bg - along[:, None] * (ink - bg), axis=1) / max(contrast, 1)
    nearest = np.linalg.norm(window[..., None, :] - centers, axis=-1).argmin(axis=-1)
    mask = (mask & ~((off > 0.2) & (edge >= 0.5 * edge.max()))[nearest]).astype(np.uint8)
    rim = (off > 0.3) & (edge < 0.5 * edge.max()) & (share >= 0.08)
    outline = tuple(int(c) for c in centers[rim][share[rim].argmax()]) if rim.any() else None
    # do outro lado do fundo e só por dentro das linhas: letra clara com contorno escuro, como a legenda de um meme;
    # o que parecia a letra é o contorno, e o miolo também é apagado
    lining = (along < -0.3) & (edge < 0.1 * edge.max()) & (share >= 0.08)
    if lining.any():
        mask |= (lining[nearest] & (inside > 0)).astype(np.uint8)
    marks = mask.copy()  # tudo que destoa do fundo, até os riscos finos do desenho
    # pela linha mais fina do bloco: as letras pequenas de "ABSOLUTE" em cima de um "CINEMA" enorme não somem
    thin = min(min(np.linalg.norm(np.subtract(q[1], q[0])), np.linalg.norm(np.subtract(q[2], q[1]))) for q in block["quads"])
    k = int(thin * 0.06)
    if k >= 3:  # letras grandes: tira as linhas finas do desenho que passam por elas
        mask = cv2.morphologyEx(mask, cv2.MORPH_OPEN, np.ones((k, k), np.uint8))
    # mede cada forma só até meia linha em volta: letras que encostam numa parede da mesma cor continuam letras
    count, parts = cv2.connectedComponents(mask & cv2.dilate(inside, np.ones((2 * reach + 1, 2 * reach + 1), np.uint8)))
    keep = np.bincount(parts[inside > 0], minlength=count) >= 0.6 * np.bincount(parts.ravel(), minlength=count)
    keep[0] = False
    found = keep[parts].astype(np.uint8)
    if found.sum() < 0.03 * inside.sum():  # letras grudadas no desenho: o que tem a cor delas dentro das linhas
        found = mask & inside
    if found.sum() < 0.03 * inside.sum() or contrast < 30:  # sem letras distintas: as linhas inteiras
        found = inside
    core = (lift > 0.8 * peak) & (found > 0)  # o miolo das letras dá a cor sem a mistura das bordas
    color = np.median(window[core], axis=0) if core.any() else ink
    if lining.any():
        color, outline = centers[lining][share[lining].argmax()], tuple(int(c) for c in color)
    grow = 2 * max(3, int(block["line"] * 0.06)) + 1  # pega também a borda das letras, que mistura as duas cores
    erased = cv2.dilate(found, np.ones((grow, grow), np.uint8))
    # o fundo de cada ponto: a média do que está em volta, sem letras nem riscos; segue um degradê ou um brilho
    clean = (cv2.dilate(marks, np.ones((grow, grow), np.uint8)) == 0).astype(np.float32)
    sigma = max(3, wide / 3)
    total = cv2.GaussianBlur(clean, (0, 0), sigma)[..., None]
    smooth = np.where(total > 0.01, cv2.GaussianBlur(window * clean[..., None], (0, 0), sigma) / np.maximum(total, 0.01), bg)
    near = cv2.dilate(erased, np.ones((grow * 3, grow * 3), np.uint8)) - erased
    apart = np.linalg.norm(window[near > 0] - smooth[near > 0], axis=1) if near.any() else np.zeros(1)
    busy = np.mean(apart > 60) > 0.25  # desenho logo em volta das letras, e não só uma cor ou um degradê
    return (x1, y1), found, erased, tuple(int(c) for c in color), outline, busy, smooth


def luminance(colors):
    """Luminância relativa, como a das regras de contraste para leitura (WCAG)."""
    c = np.asarray(colors, np.float32) / 255
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4) @ np.float32([0.2126, 0.7152, 0.0722])


def erase(pixels, original, labels, stats, block):
    """Apaga o texto original e diz onde e com que cor escrever a tradução.
    Balão: o miolo inteiro é pintado com a cor dele, sem tocar no contorno nem no desenho em volta.
    Fora de balão: só as letras são apagadas, pintadas com o fundo em volta delas, que pode ser um degradê; em cima de
    desenho, o desenho atrás delas é refeito a partir do que está em volta."""
    if block["where"] == "bubble":
        x, y, region, filled = interior(labels, stats, most(labels, block["box"]))
        here = original[y:y + region.shape[0], x:x + region.shape[1]]
        pixels[y:y + filled.shape[0], x:x + filled.shape[1]][filled > 0] = np.median(here[region > 0], axis=0)
        text = here[(filled > 0) & (region == 0)]  # os buracos do miolo são as letras
        if len(text):
            text = text[text.mean(axis=1) <= np.median(text.mean(axis=1))]  # sem a borda clara das letras
        return {"areas": [((x + cx, y + cy), w, h) for cx, cy, w, h in text_areas(filled)], "angle": 0,
                "ink": tuple(int(c) for c in np.median(text, axis=0)) if len(text) else (0, 0, 0), "outline": None}
    (x1, y1), found, erased, ink, outline, busy, fill = letters(original, block)
    x2, y2 = x1 + found.shape[1], y1 + found.shape[0]
    if not busy:
        pixels[y1:y2, x1:x2][erased > 0] = fill[erased > 0]
    else:  # em cima de desenho, refaz o desenho a partir do que está em volta
        pixels[y1:y2, x1:x2] = cv2.inpaint(np.ascontiguousarray(pixels[y1:y2, x1:x2]), erased, 5, cv2.INPAINT_TELEA)
    # a altura e a inclinação vêm das linhas; o começo e o fim, das letras apagadas: um símbolo que ficou, como uma
    # seta, não é coberto pela tradução
    mid, width, height, angle = frame(block["quads"])
    ys, xs = np.nonzero(found)
    across = (np.column_stack([xs + x1, ys + y1]) - mid) @ turn(angle).T[:, 0]
    start, end = max(across.min(), -width / 2), min(across.max(), width / 2)
    mid = mid + np.array([(start + end) / 2, 0]) @ turn(angle)
    width = (end - start) * (1.1 if len(block["quads"]) == 1 else 1)  # uma palavra traduzida costuma ser mais longa
    # sem passar da borda da imagem, como numa legenda de meme que já ocupa a largura toda
    cos, sin = abs(turn(angle)[0, 0]), abs(turn(angle)[0, 1])
    width = max(1, min(width, (pixels.shape[1] * 0.96 - sin * height) / max(cos, 0.1)))
    half = np.array([cos * width + sin * height, sin * width + cos * height]) / 2
    mid = np.clip(mid, half, np.maximum(half, np.array(pixels.shape[1::-1]) - half))
    if outline is None:
        # contorno quando a letra se confunde com o fundo em parte da área, como letra clara sob um brilho, ou quando há
        # desenho em volta; no tom do próprio fundo, mais escuro ou mais claro que a letra, para combinar com a imagem
        area = np.zeros(pixels.shape[:2], np.uint8)
        cv2.fillPoly(area, [np.int32(corners(mid, width, height, angle))], 1)
        behind, own = luminance(pixels[area > 0]), luminance(ink)
        ratio = (np.maximum(behind, own) + 0.05) / (np.minimum(behind, own) + 0.05)
        if busy or np.percentile(ratio, 20) < 1.6:
            shade = np.median(pixels[area > 0], axis=0)
            outline = tuple(int(c) for c in (shade * 0.35 if own > 0.3 else 255 - (255 - shade) * 0.25))
    return {"areas": [(mid, width, height)], "angle": angle, "ink": ink, "outline": outline}


def wrap(text, font, width, by_char):
    """Quebra em linhas que cabem na largura; japonês, chinês e coreano quebram em qualquer letra."""
    lines, line = [], ""
    for token in (list(text) if by_char else text.split()):
        candidate = line + token if by_char or not line else f"{line} {token}"
        if line and font.getlength(candidate) > width:
            if by_char and token in "、。，！？：；」』）】…‥" and len(line) > 1 and font.getlength(line[-1] + token) <= width:
                lines.append(line[:-1])
                line = line[-1] + token
                continue
            lines.append(line)
            line = token
        else:
            line = candidate
    return lines + [line] if line else lines


def fit(text, areas, font_path, largest, by_char, cap=60):
    """O maior tamanho de letra em que a tradução inteira cabe nas áreas (centro, largura, altura), preenchidas em
    ordem: o que não cabe numa continua na seguinte."""
    for size in range(max(10, min(cap, int(largest))), 7, -1):
        font, step, parts, rest = ImageFont.truetype(str(font_path), size), size * 1.2, [], text
        for n, (_, width, height) in enumerate(areas):
            lines = wrap(rest, font, width, by_char)
            room = len(lines) if n == len(areas) - 1 else int(height // step)
            parts.append(lines[:room])
            rest = ("" if by_char else " ").join(lines[room:])
        if all(len(p) * step <= h and all(font.getlength(line) <= w for line in p) for p, (_, w, h) in zip(parts, areas)):
            break
    return font, parts, step


def write(page, text, plan, font_path, largest, cap, by_char):
    """Escreve a tradução centrada em cada área, inclinada como o original, no maior tamanho que cabe."""
    font, parts, step = fit(text, plan["areas"], font_path, largest, by_char, cap)
    stroke = max(2, font.size // 14) if plan["outline"] else 0
    for (mid, width, height), lines in zip(plan["areas"], parts):
        if not lines:
            continue
        # Mede a tinta real, incluindo acentos e contorno. Mesmo uma palavra que não cabe
        # no tamanho mínimo é desenhada inteira antes de ajustar a camada à área disponível.
        if not by_char and len(lines) == 1 and font.getlength(lines[0]) > width and height >= 2 * step:
            lines = wrap(lines[0], font, max(width, font.getlength(lines[0]) / int(height // step)), True)
        boxes = [font.getbbox(line, anchor="mm", stroke_width=stroke) for line in lines]
        half = max(max(-left, right) for left, _, right, _ in boxes) + 2
        top = min(round(i * step) + box[1] for i, box in enumerate(boxes))
        bottom = max(round(i * step) + box[3] for i, box in enumerate(boxes))
        layer = Image.new("RGBA", (2 * half, bottom - top + 4))
        pen = ImageDraw.Draw(layer)
        for i, line in enumerate(lines):
            pen.text((half, 2 - top + round(i * step)), line, font=font, fill=plan["ink"], anchor="mm",
                     stroke_width=stroke, stroke_fill=plan["outline"])
        layer = layer.crop(layer.getbbox())
        layer.thumbnail((max(1, int(width)), max(1, int(height))), Image.LANCZOS)
        if plan["angle"]:
            layer = layer.rotate(-plan["angle"], expand=True, resample=Image.BICUBIC)
        left = max(0, min(page.width - layer.width, round(mid[0] - layer.width / 2)))
        top = max(0, min(page.height - layer.height, round(mid[1] - layer.height / 2)))
        page.paste(layer, (left, top), layer)


def unchanged(block):
    """A tradução é o próprio texto, como um nome, uma assinatura ou um "CRASH!": o original fica como está."""
    return same_text(block["translation"], block.get("text", ""))


def draw_page(image, blocks, target):
    blocks = [b for b in blocks if not unchanged(b)]
    original = np.asarray(image)
    pixels = original.copy()
    labels, stats = light_regions(original)
    plans = [erase(pixels, original, labels, stats, b) for b in blocks]  # apaga tudo antes de escrever
    page = Image.fromarray(pixels)
    for block, plan in zip(blocks, plans):
        font_path = FONTS / FONT.get(target, SIGN if block.get("kind") == "sign" else COMIC)
        if block["where"] == "bubble":
            write(page, block["translation"], plan, font_path, block["line"] * 1.1, 60, target in FONT)
        else:  # do tamanho das letras originais: a linha marcada pelo detector tem uma pequena folga em volta delas
            write(page, block["translation"], plan, font_path, block["line"] * 0.85, 400, target in FONT)
    return page


def png(image):
    buffer = io.BytesIO()
    image.save(buffer, "PNG")
    return buffer.getvalue()


def same_text(a, b):
    return re.sub(r"\W", "", a).casefold() == re.sub(r"\W", "", b).casefold()


def size(text):
    return sum(3 if CJK.match(c) else 1 for c in text)  # japonês diz em 1 letra o que o português diz em 3


def kept(text, draft):
    """Texto curto que o Gemma deixou como está: nome, marca, assinatura ou fórmula. Uma frase que ele devolveu igual
    ("PÚBLICA ESTA DATAKU HELIOS SI VES") ele só não traduziu."""
    return same_text(draft, text) and size(text) <= 20


def pick(text, draft, better):
    """A tradução do TranslateGemma, que acerta mais gíria; a do Gemma quando ele deixou o texto como está (nome,
    marca, assinatura ou fórmula, que o TranslateGemma traduz: "TACHYON!" virava "TÁCHION!"), quando o TranslateGemma
    não traduziu ("CAT") ou quando ele desandou e explicou ou pediu desculpas em vez de traduzir."""
    if better is None or same_text(better, text) or kept(text, draft) or not preserves_details(text, better):
        return draft
    return draft if not any(c.isalnum() for c in better) or len(better) > 3 * size(text) + 20 else better


def talks(block):
    """Fala ou narração: está num balão, ou o Gemma disse que é fala. Páginas de antes da leitura do tipo marcavam
    efeitos como "art"."""
    return block.get("where") == "bubble" or (block.get("where") != "art" and block.get("kind", "speech") == "speech")


def translate_images(folder, job, report):
    target, results = job["target"], folder / "pages.json"
    data = json.loads(results.read_text("utf-8")) if results.exists() else {}
    if "count" not in data:
        report("prepare", 0)
        count = 0
        for n, page in enumerate(load_pages(folder), 1):
            save(folder / f"original-{n}.png", png(page))
            page.close()
            count = n
        if not count:
            raise UserError("Nenhuma imagem foi encontrada nos arquivos enviados.")
        data = {"count": count, "pages": {}}
        save(results, json.dumps(data))
    count = job["pages"] = data["count"]
    # primeiro o Gemma lê todas as páginas, depois o tradutor traduz todas: os dois não cabem juntos na placa de vídeo, e
    # trocar de modelo a cada página seria lento
    read = data.setdefault("read", {})
    for n in range(1, count + 1):
        if str(n) in data["pages"] or str(n) in read:
            continue
        report("read", (n - 1) / count, page=n)
        image = Image.open(folder / f"original-{n}.png").convert("RGB")
        blocks = find_blocks(image)
        for b in blocks:
            b["text"], b["kind"] = read_text(image, b)
            # japonês, chinês e coreano: o leitor de texto feito para isso acerta mais que o Gemma quando está seguro
            if b["sure"] >= 0.9 and (CJK.search(b["ocr"]) or not b["text"].strip()):
                b["text"] = b["ocr"]
        # assinatura do autor fica como está: não é texto para traduzir
        read[str(n)] = reading_order([b for b in blocks if any(c.isalnum() for c in b["text"]) and b["kind"] != "signature"],
                                     image.height, job.get("direction", "auto"))
        save(results, json.dumps(data, ensure_ascii=False))
    plain = has_model(IMAGE_TRANSLATOR)
    if plain and "source" not in data:
        texts = [b["text"] for blocks in read.values() for b in blocks]
        data["source"] = source_language(texts) if texts else target
    plain = plain and data["source"] != target  # já está no idioma pedido: só o Gemma, que deixa como está
    todo = [n for n in range(1, count + 1) if str(n) not in data["pages"]]
    # o Gemma traduz tudo primeiro, com o contexto das falas e sabendo deixar nomes, marcas e fórmulas como estão.
    # Depois o TranslateGemma, que acerta mais gíria, traduz de novo
    previous = [b for n in range(1, count + 1) for b in data["pages"].get(str(n), []) if talks(b)]
    for n in todo:
        for i, b in enumerate(read[str(n)]):
            report("translate", (n - 1 + i / len(read[str(n)])) / count, page=n, done=i + 1, total=len(read[str(n)]))
            caps = b["text"] == b["text"].upper() != b["text"].lower()  # japonês não tem maiúsculas
            sign = b["kind"] == "sign" and not talks(b)
            # placa fica em maiúsculas: "Open" sozinho vira "Abra", "OPEN" vira "Aberto"
            b["asked"] = sentence_case(b["text"]) if caps and not sign else b["text"]
            # falas seguem o contexto das anteriores; placas e sons são traduzidos sozinhos, sem misturar com elas
            b["draft"] = translate_line(b["asked"], previous[-4:] if talks(b) else [], target, "sign" if sign else "comic")
            if talks(b):
                previous.append({"text": b["asked"], "translation": b["draft"]})
    if plain and todo:  # o Gemma continua aberto: os dois cabem juntos na placa, e a próxima imagem não espera abrir
        for n in todo:
            for i, b in enumerate(read[str(n)]):
                report("translate", (n - 1 + i / len(read[str(n)])) / count, page=n, done=i + 1, total=len(read[str(n)]))
                if kept(b["text"], b["draft"]):  # fica a do Gemma de qualquer jeito: não vale esperar o 12B
                    continue
                try:
                    b["better"] = translate_plain(b["asked"], data["source"], target)
                except (OSError, ValueError, KeyError):
                    break  # sem memória de vídeo, o Ollama não consegue abrir o modelo grande: fica a do Gemma
            else:
                continue
            break
    for n in todo:
        blocks = read[str(n)]
        for b in blocks:
            translation = pick(b["text"], b.pop("draft"), b.pop("better", None))
            if re.search(r"(?<![.!])[.!]$", translation) and not re.search(r"[.!?…。！？~～ー]$", b["text"]):
                translation = translation[:-1]  # ponto final ou "!" em efeitos e falas que não têm
            if not any(c.isalnum() for c in translation):  # só símbolos, como ";;;;;": o original fica
                translation = b["text"]
            caps = b["text"] == b["text"].upper() != b["text"].lower()
            b["translation"] = translation.upper() if caps else translation  # mantém o estilo
            del b["asked"]
        report("draw", (n - 0.2) / count, page=n)
        image = Image.open(folder / f"original-{n}.png").convert("RGB")
        save(folder / f"translated-{n}.png", png(draw_page(image, blocks, target)))
        data["pages"][str(n)] = blocks
        del read[str(n)]
        save(results, json.dumps(data, ensure_ascii=False))
    if count > 1:  # capítulo inteiro num arquivo só, que os leitores de quadrinhos abrem
        report("draw", 1, page=count)
        tmp = folder / "translated.cbz.tmp"
        with zipfile.ZipFile(tmp, "w") as z:
            for n in range(1, count + 1):
                z.write(folder / f"translated-{n}.png", f"{n:04}.png")
        tmp.replace(folder / "translated.cbz")
