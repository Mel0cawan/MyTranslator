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
    line = re.sub(r"(?<=[a-z]),(?=[a-z])", ", ", line)
    line = re.sub(r"(?:(?<=[!?])|(?<=\.\.\.))(?=[A-Z][a-z]|I\b)", " ", line)
    return re.split(r"(?<=[!?])\s+|(?<!\bMr\.)(?<!\bMs\.)(?<!\bMrs\.)(?<!\bDr\.)(?<=\.)\s+(?=[A-Z])", line)


def idiom(source):
    if re.fullmatch(r"now loading[. …]*", source, re.I):
        return "Carregando..."
    if re.fullmatch(r"wha{2,}t[!?]+", source, re.I):
        return "O quê?!"
    if re.fullmatch(r"if anything\.{2,}", source, re.I):
        return "Muito pelo contrário..."
    # Sons isolados não precisam de inferência. Manter gritos sem encurtá-los.
    if re.fullmatch(r"huff(?:,\s*huff)+[!.]+", source, re.I):
        return source
    sound = re.fullmatch(r"(gasp|wheeze)([!.]+)", source, re.I)
    if sound:
        action = {"gasp": "Ofega", "wheeze": "Respira com dificuldade"}[sound[1].lower()]
        return f"*{action}*{sound[2]}"
    if re.fullmatch(r"(?:[mhn]+g+h+|psh[-sh]+|(?:[g-]+y)?a{3,}h+)[!.]+", source, re.I):
        return source
    laugh = re.match(r"((?:he){2,}|a?(?:ha){2,}),\s*", source, re.I)
    phrase = source[laugh.end():] if laugh else source
    leave = re.fullmatch(r"(?:just )?leave (?:it|this|that) to me([!.]*)", phrase, re.I)
    encourage = re.fullmatch(r"don['’]t get (?:too |so )?down about it(, trainer)?([!.]*)", phrase, re.I)
    if leave:
        text = "Pode deixar comigo" + leave[1]
    elif encourage:
        text = "Não desanime por isso" + (", Treinador" if encourage[1] else "") + encourage[2]
    else:
        return None
    return laugh[1] + ", " + text.lower()[0] + text[1:] if laugh else text


# Preservar os nomes usados nos menus quando a fala enumera estilos de corrida.
STYLE = re.compile(r"\b(?:front runner|pace chaser|late surger|end closer)\b", re.I)
MARKER = re.compile(r"\b(?:AAA|BBB|CCC|DDD)\b")


def protect_styles(source):
    names = list(dict.fromkeys(s.title() for s in STYLE.findall(source)))
    if len(names) < 2 or MARKER.search(source):
        return source, {}
    keys = dict(zip(names, ("AAA", "BBB", "CCC", "DDD")))
    masked = STYLE.sub(lambda m: keys[m.group().title()], source)
    return masked, {key: name for name, key in keys.items()}


def brazilian(source, text):
    """Adapta construções inequívocas do OPUS sem alterar números ou nomes."""
    if not text:
        return text
    if re.search(r"\bI(?:'ll| will) plan\b", source, re.I):
        text = re.sub(r"\bplaneio\b", "vou planejar", text)
    if re.search(r"\btooth and nail\b", source, re.I):
        text = text.replace("contra dentes e pregos", "com unhas e dentes")
    if re.search(r"\ba sucker for punishment\b", source, re.I):
        text = re.sub(r"é (?:um|uma) aldrabon[ao] por castigo", "adora um desafio", text)
    if re.search(r"\beye-opener\b", source, re.I):
        text = text.replace("foi um grande apetrecho", "abriu meus olhos")
    for original, replacement in (
        (r"\b([Ee]stá|[Ee]stava|estar) a divertir-se\b", r"\1 se divertindo"),
        (r"\bViste-o por ti mesmo\b", "Você viu com seus próprios olhos"),
        (r"\blembras-te\b", "lembra"),
        (r"\bquerias falar\b", "você queria falar"),
        (r"\bTens (?:de|que) ", "Você precisa "),
        (r"^Tens a certeza\b", "Tem certeza"),
        (r"^Queres ", "Você quer "),
        (r"^Podes ", "Você pode "),
        (r"^Sabias que ", "Você sabia que "),
        (r"^A sério([?!])", r"Sério\1"),
        (r"\bpara ti\b", "para você"),
        (r"\bcontigo\b", "com você"),
        (r"\bexactamente\b", "exatamente"),
        (r"\b(um|o) miúdo\b", r"\1 menino"),
    ):
        text = re.sub(original, replacement, text)
    text = re.sub(r"\b([Ee]stou|[Ee]stamos|[Ee]stão|[Ee]stá|[Ee]stava|[Ee]stavam) a "
                  r"(corre|treina|faze|tenta|espera|fala|dize|acontece|pensa|chega|sai|i|edita)r\b(?!-)",
                  r"\1 \2ndo", text)
    if re.search(r"\bgo all out\b", source, re.I):
        text = text.replace("vai dar tudo certo", "vai dar o máximo")
    if re.search(r"\bruns on (her|his) own\b", source, re.I):
        text = text.replace("foge sozinh", "corre sozinh")
    if re.search(r"\bon (her|his) own terms\b", source, re.I):
        text = text.replace("em seus próprios termos", "do seu jeito")
    if re.search(r", Trainer[,!?]", source):
        text = text.replace(", Trainer", ", Treinador")
    if re.search(r"\bI'm not interested\b", source, re.I):
        text = re.sub(r"\bnão estou interessad[oa]\b", "não tenho interesse", text)
    return text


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
        # Uma fala progressiva pode ganhar novas frases a cada captura.
        groups = {t: sentences(t) for t in lines}
        translated = {part: self.cache.get(part) for parts in groups.values() for part in parts}
        fresh = {}
        for part, value in translated.items():
            if value is None:
                translated[part] = idiom(part)
                if translated[part] is None:
                    fresh[part] = protect_styles(part)
        if fresh:
            tokens = self.tokenizer.encode([masked for masked, _ in fresh.values()], out_type=str)
            limit = min(160, max(map(len, tokens)) * 3 + 12)
            results = self.engine.translate_batch(tokens, beam_size=1, max_batch_size=32, max_decoding_length=limit)
            for source, result in zip(fresh, results):
                pieces = result.hypotheses[0]
                text = self.tokenizer.decode(pieces).replace("▁", " ").strip()
                masked, names = fresh[source]
                if names:
                    if MARKER.findall(text) != MARKER.findall(masked):
                        text = ""
                    else:
                        text = MARKER.sub(lambda m: names[m.group()], text)
                text = brazilian(source, text)
                if (len(pieces) >= limit or "<unk>" in pieces or not any(c.isalpha() for c in text)
                        or len(text) > len(source) * 3 + 15 or not preserves_details(source, text)):
                    text = ""
                translated[source] = text
        self.cache.update(translated)
        while len(self.cache) > 512:
            self.cache.pop(next(iter(self.cache)))
        output = {}
        for line, parts in groups.items():
            values = [translated[part] for part in parts]
            if all(values):
                output[line] = " ".join(values)
        return output


if __name__ == "__main__":
    install()
