"""Documentos: PDF, EPUB, Word e texto. Traduz parágrafo por parágrafo e devolve o mesmo formato.

O PDF mantém o layout: cada bloco de texto é apagado e a tradução é escrita no mesmo lugar, com o mesmo tamanho
e cor, encolhendo se não couber. Nos outros formatos, a tradução entra no lugar do texto de cada parágrafo.
"""
import html
import json
import re
import zipfile
from pathlib import Path

from pipeline import IMAGE_TRANSLATOR, UserError, release_model, save, translate_line

DOCUMENTS = (".pdf", ".epub", ".docx", ".txt")
FONTS = Path("C:/Windows/Fonts")
FONT = {"ja": ("YuGothR.ttc", "YuGothB.ttc"), "ko": ("malgun.ttf", "malgunbd.ttf"), "zh": ("msyh.ttc", "msyhbd.ttc")}
SANS, SERIF = ("arial.ttf", "arialbd.ttf"), ("times.ttf", "timesbd.ttf")  # o PDF diz se a letra original tem serifa
# no EPUB, os blocos que levam texto; só os que não têm outro bloco dentro são traduzidos
BLOCKS = {"p", "div", "li", "h1", "h2", "h3", "h4", "h5", "h6", "blockquote", "dt", "dd", "figcaption", "td", "th", "caption"}
KEEP = {"img", "image", "svg", "math"}  # figuras dentro de um parágrafo continuam lá


def translate_texts(texts, target, folder, report):
    """Traduz na ordem, com os dois parágrafos anteriores de contexto; guarda o que já foi feito para continuar depois."""
    cache = folder / "translations.json"
    done = json.loads(cache.read_text("utf-8")) if cache.exists() else {}
    result, previous = [], []
    for i, text in enumerate(texts):
        if any(c.isalpha() for c in text):  # números de página e separadores ficam como estão
            if str(i) not in done:
                done[str(i)] = translate_line(text, previous[-2:], target, "document")
                if len(done) % 10 == 0:
                    save(cache, json.dumps(done, ensure_ascii=False))
            previous.append({"text": text, "translation": done[str(i)]})
        result.append(done.get(str(i), text))
        report("translate", (i + 1) / len(texts), done=i + 1, total=len(texts))
    save(cache, json.dumps(done, ensure_ascii=False))
    return result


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
    for page in doc:
        mine = [(b, t) for b, t in zip(blocks, translations) if b[0] == page.number]
        for b, _ in mine:
            page.add_redact_annot(b[1], fill=False)  # apaga só o texto: fundo, figuras e linhas ficam
        page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE, graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
        for (_, rect, _, size, color, flags), translation in mine:
            css = faces + (f"* {{font-family: {'serif' if flags & 4 else 'sans'}; font-size: {size:.1f}px; "
                           f"color: #{color:06x}; margin: 0; font-weight: {'bold' if flags & 16 else 'normal'}}}")
            page.insert_htmlbox(rect, html.escape(translation), css=css, archive=fonts, scale_low=0)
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
    texts = ["".join(t.text or "" for t in nodes) for nodes in pieces]
    for nodes, text, translation in zip(pieces, texts, translate_texts(texts, target, folder, report)):
        if translation != text:  # a tradução fica no primeiro trecho, com a formatação dele
            nodes[0].text = translation
            for node in nodes[1:]:
                node.text = ""
    report("write", 1)
    d.save(out)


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

        elements = [el for root in pages.values() for el in root.iter()
                    if name(el) in BLOCKS and not any(name(c) in BLOCKS for c in el.iterdescendants())]
        texts = [" ".join("".join(el.itertext()).split()) for el in elements]
        if not any(any(c.isalpha() for c in t) for t in texts):
            raise UserError("Nenhum texto foi encontrado nesse EPUB.")
        for el, text, translation in zip(elements, texts, translate_texts(texts, target, folder, report)):
            if translation == text:
                continue
            for child in list(el):
                if name(child) in KEEP:
                    child.tail = None
                else:
                    el.remove(child)
            el.text = translation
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
    save(out, "".join(part if i % 2 else next(translations) for i, part in enumerate(parts)))


def translate_document(folder, job, report):
    ext = job["ext"]
    report("read", 0)
    release_model(IMAGE_TRANSLATOR)  # deixa espaço para o contexto de 8192 tokens do livro
    tmp = folder / f"translated.tmp{ext}"
    {".pdf": pdf, ".epub": epub, ".docx": word, ".txt": text}[ext](folder / "source-0", tmp, job["target"], folder, report)
    tmp.replace(folder / f"translated{ext}")
