"""Tradução rápida e prévias locais inglês → português com OPUS-MT."""
import hashlib
import re
import tempfile
import urllib.request
import zipfile
from functools import lru_cache
from pathlib import Path

from pipeline import preserves_details

NAME = "translate-en_pt-1_9"
ROOT = Path(__file__).resolve().parent / ".venv" / NAME
SHA256 = "0c5350a2fa5b923de1346edc0d42e08e38bab2e33cede3a0b9a48eb4281ad8a9"
FILES = ("sentencepiece.model", "model/shared_vocabulary.json", "model/config.json", "model/model.bin")
ENGLISH = frozenset("""
    the you your you're i'm we're my it it's our these is are was were will don't can't want with
    have has does what why how who when where this that not from they for and here there to
    can now please let let's get go back all open close next new help change start save settings
    inventory friends options profile support code data account link title screen download
    continue game news view check out ready leave wait right yes thanks good
""".split())


def installed():
    return all((ROOT / file).is_file() for file in FILES)


def install():
    if installed():
        return
    ROOT.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT.parent) as temp:
        archive = Path(temp) / "model.zip"
        with urllib.request.urlopen(f"https://argos-net.com/v1/{NAME}.argosmodel", timeout=45) as src, archive.open("wb") as dst:
            while chunk := src.read(1024 * 1024):
                dst.write(chunk)
        with archive.open("rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != SHA256:
                raise ValueError("Modelo de prévia diferente da versão esperada.")
        with zipfile.ZipFile(archive) as model:
            model.extractall(temp, [f"{NAME}/{file}" for file in FILES])
        for file in FILES:
            dest = ROOT / file
            dest.parent.mkdir(exist_ok=True, parents=True)
            (Path(temp) / NAME / file).replace(dest)


def candidates(texts, english=False):
    """Exige indícios de inglês antes de usar o modelo bilíngue."""
    lines = [t for t in dict.fromkeys(texts) if 2 <= len(t) <= 300 and re.search("[a-zA-Z]", t)
             and not re.search(r"https?://|[{}<>`]|[a-zA-Z]\d|\d[a-zA-Z]", t)]
    if english:
        return lines
    lines = [t for t in lines if not any(c.isalpha() and not c.isascii() for c in t)]
    words = {t: set(re.findall("[a-z']+", t.lower())) & ENGLISH for t in lines}
    menu = len(set().union(*words.values())) >= 3
    return [t for t in lines if words[t] or (menu and len(t.split()) <= 3)]


def sentences(line):
    # O OPUS pode omitir uma das frases quando recebe várias de uma vez.
    return re.split(r"(?<=[!?])\s+|(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bDr\.)(?<=\.)\s+(?=[A-Z])", line)


@lru_cache(maxsize=1)
def models():
    import ctranslate2
    import sentencepiece
    tokenizer = sentencepiece.SentencePieceProcessor(model_file=str(ROOT / FILES[0]))
    engine = ctranslate2.Translator(str(ROOT / "model"), device="cpu", compute_type="int8", intra_threads=4)
    return tokenizer, engine


class Preview:
    def __init__(self):
        self.tokenizer, self.engine = models()
        self.cache = {}

    def translate(self, texts, english=False):
        lines = candidates(texts, english)
        groups = {t: sentences(t) for t in lines if t not in self.cache}
        fresh = list(dict.fromkeys(part for parts in groups.values() for part in parts))
        if fresh:
            tokens = self.tokenizer.encode(fresh, out_type=str)
            limit = min(160, max(map(len, tokens)) * 3 + 12)
            results = self.engine.translate_batch(tokens, beam_size=1, max_batch_size=32, max_decoding_length=limit)
            translated = {}
            for source, result in zip(fresh, results):
                pieces = result.hypotheses[0]
                text = self.tokenizer.decode(pieces).replace("▁", " ").strip()
                if (len(pieces) >= limit or "<unk>" in pieces or not any(c.isalpha() for c in text)
                        or len(text) > len(source) * 3 + 15 or not preserves_details(source, text)):
                    text = ""
                translated[source] = text
            for line, parts in groups.items():
                values = [translated[part] for part in parts]
                self.cache[line] = " ".join(values) if all(values) else ""
                if len(self.cache) > 512:
                    self.cache.pop(next(iter(self.cache)))
        return {t: self.cache[t] for t in lines if self.cache.get(t)}


if __name__ == "__main__":
    install()
