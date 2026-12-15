"""Documentos: PDF, EPUB, Word e texto. Traduz parágrafo por parágrafo e devolve o mesmo formato.

O PDF mantém o layout: cada bloco de texto é apagado e a tradução é escrita no mesmo lugar, com o mesmo tamanho
e cor, encolhendo se não couber. Nos outros formatos, a tradução entra no lugar do texto de cada parágrafo.
"""
import html
import hashlib
import json
import posixpath
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote

from pipeline import IMAGE_TRANSLATOR, TRANSLATOR, IncompleteTranslation, UserError, ollama, release_model, save, translate_line

DOCUMENTS = (".pdf", ".epub", ".docx", ".txt")
FONTS = Path("C:/Windows/Fonts")
FONT = {"ja": ("YuGothR.ttc", "YuGothB.ttc"), "ko": ("malgun.ttf", "malgunbd.ttf"), "zh": ("msyh.ttc", "msyhbd.ttc")}
SANS, SERIF = ("arial.ttf", "arialbd.ttf"), ("times.ttf", "timesbd.ttf")  # o PDF diz se a letra original tem serifa
# no EPUB, os blocos que levam texto; só os que não têm outro bloco dentro são traduzidos
BLOCKS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "dt", "dd", "figcaption", "td", "th", "caption"}
KEEP = {"img", "image", "svg", "math", "code", "pre", "script", "style", "rt", "rp"}
SEPARATOR = "⟦S⟧"
PASSAGE = 1200  # deixa espaço para contexto e resposta mesmo com escrita CJK


def translate_passage(text, context, target):
    """Em parágrafos extensos, prefere terminar na pontuação e conserva o contexto imediato."""
    result = []
    while len(text) > PASSAGE:
        ends = [m.end() for m in re.finditer(r"[。！？]|[.!?;]\s+", text[:PASSAGE])]
        cut = ends[-1] if ends and ends[-1] > PASSAGE // 2 else text.rfind(" ", 0, PASSAGE)
        if cut <= 0:
            cut = PASSAGE
        piece, text = text[:cut].strip(), text[cut:].lstrip()
        value = translate_line(piece, context[-2:], target, "document")
        context.append({"text": piece, "translation": value})
        result.append(value)
    if text:
        result.append(translate_line(text, context[-2:], target, "document"))
    return ("" if target in ("ja", "zh") else " ").join(result)


def translate_parts(parts, previous, target):
    """Lê o parágrafo inteiro, mas mantém cada trecho no nó que carrega o seu estilo ou link."""
    clean = [" ".join(s.split()) for s in parts]
    if len(clean) == 1:
        return [translate_passage(clean[0], previous.copy(), target)]
    if sum(map(len, clean)) + 5 * len(clean) <= PASSAGE and all(SEPARATOR not in s for s in clean):
        try:
            paragraph = f" {SEPARATOR} ".join(clean)
            translated = translate_line(paragraph, previous, target, "document")
            pieces = [s.strip() for s in translated.split(SEPARATOR)]
            if len(pieces) == len(clean) and all(pieces):
                return pieces
            # Recupera a formatação sem sacrificar a concordância da tradução completa.
            plain = " ".join(translated.replace(SEPARATOR, " ").split())
            reply = ollama("chat", model=TRANSLATOR, options={"temperature": 0, "num_ctx": 8192}, messages=[
                {"role": "system", "content": "Copy the translated text verbatim, inserting the ⟦S⟧ markers in "
                 "positions corresponding to the original. Return only the marked translation."},
                {"role": "user", "content": f"Original: {paragraph}\nTranslation: {plain}"}])
            aligned = reply["message"]["content"].split(SEPARATOR)
            if len(aligned) == len(clean) and all(s.strip() for s in aligned):
                if "".join("".join(aligned).split()) == "".join(plain.split()):
                    return [s.strip() for s in aligned]
        except IncompleteTranslation:
            pass
    # Se o modelo perder uma divisão, não deixe um link ou destaque englobar a frase inteira.
    context = previous.copy()
    result = []
    for part in clean:
        value = translate_passage(part, context, target) if any(c.isalpha() for c in part) else part
        result.append(value)
        context.append({"text": part, "translation": value})
    return result


def translate_texts(texts, target, folder, report):
    """Traduz na ordem, com os dois parágrafos anteriores de contexto; guarda o que já foi feito para continuar depois."""
    cache = folder / "translations.json"
    # A posição sozinha não identifica um parágrafo após mudar a extração dos trechos.
    fingerprint = hashlib.sha256(json.dumps([target, texts], ensure_ascii=False).encode()).hexdigest()
    stored = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
    done = stored.get("done", {}) if stored.get("source") == fingerprint else {}
    if "source" not in stored and all(isinstance(t, str) for t in texts):
        # TXT e PDF anteriores à validação da origem já usavam a mesma ordem.
        done = {key: [value] for key, value in stored.items() if key.isdigit() and isinstance(value, str)}

    def checkpoint():
        save(cache, json.dumps({"source": fingerprint, "done": done}, ensure_ascii=False))

    result, previous = [], []
    for i, item in enumerate(texts):
        parts = item if isinstance(item, list) else [item]
        text = "".join(parts)
        if any(c.isalpha() for c in text):  # números de página e separadores ficam como estão
            if str(i) not in done:
                done[str(i)] = translate_parts(parts, previous[-2:], target)
                if len(done) % 10 == 0:
                    checkpoint()
            previous.append({"text": text[-PASSAGE:], "translation": " ".join(done[str(i)])[-PASSAGE:]})
        values = done.get(str(i), parts)
        result.append(values if isinstance(item, list) else values[0])
        report("translate", (i + 1) / len(texts), done=i + 1, total=len(texts))
    checkpoint()
    return result


def translate_nodes(groups, target, folder, report):
    """Cada par (elemento, atributo) aponta para um texto editável do DOCX ou XHTML."""
    groups = [[(node, attr) for node, attr in group if (getattr(node, attr) or "").strip()] for group in groups]
    groups = [group for group in groups if group]
    originals = [[getattr(node, attr) for node, attr in group] for group in groups]
    translations = translate_texts(originals, target, folder, report)
    for group, parts, values in zip(groups, originals, translations):
        for (node, attr), original, value in zip(group, parts, values):
            if value != original:
                left = original[:len(original) - len(original.lstrip())]
                right = original[len(original.rstrip()):]
                setattr(node, attr, left + value.strip() + right)


def unreadable(kind):
    return UserError(f"Esse arquivo não abriu como {kind}. Confira se ele abre no seu computador.")


def pdf(source, out, target, folder, report):
    import pymupdf
    try:
        doc = pymupdf.open(source, filetype="pdf")
    except Exception as e:
        raise unreadable("PDF") from e
    if doc.needs_pass:
        raise UserError("Esse PDF tem senha. Abra-o, salve uma cópia sem senha e envie a cópia.")
    blocks = []
    for page in doc:
        for b in page.get_text("dict")["blocks"]:
            spans = [s for line in b.get("lines", []) for s in line["spans"] if s["text"].strip()]
            if not spans:
                continue
            text = " ".join("".join(s["text"] for s in line["spans"]).strip() for line in b["lines"])
            text = re.sub(r"(\w)- (\w)", r"\1\2", " ".join(text.split()))  # palavra hifenizada no fim da linha
            main = max(spans, key=lambda s: len(s["text"]))  # o estilo da maior parte do bloco
            blocks.append((page.number, pymupdf.Rect(b["bbox"]), text, main["size"], main["color"], main["flags"]))
    if not blocks:
        raise UserError("Esse PDF não tem texto, só imagens das páginas (é escaneado). "
                        "Use Traduzir imagens: ela lê o texto das páginas.")
    translations = translate_texts([b[2] for b in blocks], target, folder, report)
    report("write", 0)
    faces = "".join(f"@font-face {{font-family: {family}; src: url({regular});}} "
                    f"@font-face {{font-family: {family}; font-weight: bold; src: url({bold});}} "
                    for family, (regular, bold) in (("sans", FONT.get(target, SANS)), ("serif", FONT.get(target, SERIF))))
    fonts = pymupdf.Archive(str(FONTS))
    per_page = [[] for _ in range(len(doc))]
    for block, translation in zip(blocks, translations):
        if translation != block[2]:
            per_page[block[0]].append((block, translation))
    for page in doc:
        mine = per_page[page.number]
        links = [link for link in page.get_links() if link["kind"] == pymupdf.LINK_URI]
        for b, _ in mine:
            page.add_redact_annot(b[1], fill=False)  # apaga só o texto: fundo, figuras e linhas ficam
        if mine:
            page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
            remaining = {link["xref"] for link in page.get_links()}
            for link in links:
                if link["xref"] not in remaining:
                    page.insert_link({"kind": pymupdf.LINK_URI, "uri": link["uri"], "from": link["from"]})
        for (_, rect, _, size, color, flags), translation in mine:
            css = faces + (f"* {{font-family: {'serif' if flags & 4 else 'sans'}; font-size: {size:.1f}px; "
                           f"color: #{color:06x}; margin: 0; font-weight: {'bold' if flags & 16 else 'normal'}}}")
            space, _ = page.insert_htmlbox(rect, html.escape(translation), css=css, archive=fonts, scale_low=0)
            if space < 0:
                raise UserError(f"A tradução não coube na página {page.number + 1} do PDF.")
        report("write", (page.number + 1) / len(doc))
    doc.subset_fonts()  # só as letras usadas vão no arquivo
    doc.save(out, garbage=3, deflate=True)


def word(source, out, target, folder, report):
    import docx
    from docx.oxml.ns import qn
    try:
        d = docx.Document(source)
    except Exception as e:
        raise unreadable("documento do Word") from e
    roots = [d.element.body] + [part._element for s in d.sections for part in (s.header, s.footer)
                                if not part.is_linked_to_previous]
    paragraphs = [p for root in roots for p in root.iter(qn("w:p"))]
    # o texto do próprio parágrafo, sem o de caixas de texto dentro dele, que são parágrafos à parte
    pieces = [[t for t in p.iter(qn("w:t")) if next(t.iterancestors(qn("w:p"))) is p] for p in paragraphs]
    translate_nodes([[(node, "text") for node in nodes] for nodes in pieces], target, folder, report)
    report("write", 1)
    d.save(out)


def chapter_order(book, pages, parser):
    """Segue a ordem de leitura indicada pelo livro, independentemente da ordem no ZIP."""
    from lxml import etree
    try:
        container = etree.fromstring(book.read("META-INF/container.xml"), parser)
        package = container.find(".//{*}rootfile").attrib["full-path"]
        root = etree.fromstring(book.read(package), parser)
        files = {item.get("id"): posixpath.normpath(posixpath.join(posixpath.dirname(package),
                 unquote(item.attrib["href"].split("#")[0]))) for item in root.findall(".//{*}manifest/{*}item")}
        order = [files.get(item.get("idref")) for item in root.findall(".//{*}spine/{*}itemref")]
    except (KeyError, AttributeError, etree.XMLSyntaxError):
        return list(pages)
    return list(dict.fromkeys(name for name in [*order, *pages] if name in pages))


def epub(source, out, target, folder, report):
    from lxml import etree
    try:
        book = zipfile.ZipFile(source)
    except zipfile.BadZipFile as e:
        raise unreadable("EPUB") from e
    with book:
        if "META-INF/encryption.xml" in book.namelist():
            raise UserError("Esse livro tem proteção contra cópia (DRM), então não pode ser traduzido. "
                            "Use um EPUB sem proteção.")
        parser = etree.XMLParser(recover=True, resolve_entities=False, no_network=True)
        pages = {}
        for info in book.infolist():
            if info.filename.lower().endswith((".xhtml", ".html", ".htm")):
                root = etree.fromstring(book.read(info), parser)
                if root is not None:
                    pages[info.filename] = root

        def name(el):
            return etree.QName(el).localname if isinstance(el.tag, str) else ""

        def slots(el):
            if name(el) in KEEP or not isinstance(el.tag, str):
                return
            yield el, "text"
            for child in el:
                yield from slots(child)
                yield child, "tail"

        groups = [list(slots(el)) for filename in chapter_order(book, pages, parser) for el in pages[filename].iter()
                  if name(el) in BLOCKS and not any(name(c) in BLOCKS for c in el.iterdescendants())
                  and not any(name(c) in KEEP for c in el.iterancestors())]
        if not any(any(c.isalpha() for c in getattr(node, attr) or "") for group in groups for node, attr in group):
            raise UserError("Nenhum texto foi encontrado nesse EPUB.")
        translate_nodes(groups, target, folder, report)
        report("write", 1)
        with zipfile.ZipFile(out, "w") as copy:  # mesma ordem e compressão: o "mimetype" continua primeiro e sem compressão
            for info in book.infolist():
                root = pages.get(info.filename)
                copy.writestr(info, book.read(info) if root is None else
                              etree.tostring(root, xml_declaration=True, encoding="utf-8"))


def text(source, out, target, folder, report):
    raw = Path(source).read_bytes()
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = raw.decode("cp1252", errors="replace")  # textos antigos do Windows
    parts = re.split(r"(\n\s*\n)", content.replace("\r\n", "\n"))  # parágrafos e as linhas em branco entre eles
    paragraphs = [" ".join(p.split()) for p in parts[::2]]
    translations = iter(translate_texts(paragraphs, target, folder, report))
    report("write", 1)
    translated = "".join(part if i % 2 else next(translations) for i, part in enumerate(parts))
    if content.endswith("\n") and not translated.endswith("\n"):
        translated += "\n"
    if "\r\n" in content:
        translated = translated.replace("\n", "\r\n")
    save(out, translated.encode("utf-8-sig" if raw.startswith(b"\xef\xbb\xbf") else "utf-8"))


def translate_document(folder, job, report):
    ext = job["ext"]
    report("read", 0)
    release_model(IMAGE_TRANSLATOR)  # deixa espaço para o contexto de 8192 tokens do livro
    tmp = folder / f"translated.tmp{ext}"
    {".pdf": pdf, ".epub": epub, ".docx": word, ".txt": text}[ext](folder / "source-0", tmp, job["target"], folder, report)
    tmp.replace(folder / f"translated{ext}")
