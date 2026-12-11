"""Legenda ao vivo: ouve o som que sai do computador, entende a fala em pedaços curtos e traduz.

Tudo fica na memória: nenhum áudio, vídeo ou texto é gravado no disco.
"""
import ctypes
import queue
import struct
import threading
import time
import uuid

import numpy as np

from pipeline import DEVICES, TRANSLATOR, UserError, ollama, translate_line, whisper

RATE = 16000  # o Whisper e o detector de fala trabalham com 16 mil amostras por segundo
SHORTEST, LONGEST = 3, 6  # segundos de fala por pedaço: menos perde o contexto, mais atrasa a legenda
ENDED = 0.8  # segundos de silêncio para considerar que a pessoa parou de falar
SENTENCE_END = tuple(".?!…。？！")
KEEP = 50  # linhas guardadas na memória para a lista da tela


# ---------- som do computador ----------

def com(obj, index, *args):
    """Chama o método número index de um objeto COM do Windows. Um código de erro vira OSError."""
    method = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0][index]
    # CFUNCTYPE aceita argumentos além dos declarados; no Windows 64 bits a convenção de chamada é a mesma
    return ctypes.CFUNCTYPE(ctypes.HRESULT, ctypes.c_void_p)(method)(obj, *args)


def loopback(stop):
    """Entrega o som que está saindo na saída de som padrão (WASAPI loopback), em mono 16 kHz, a cada 0,1 s.

    É o mesmo recurso que a Legenda ao Vivo do Windows usa: só escuta, não grava nem baixa nada.
    """
    ole32 = ctypes.oledll.ole32
    guid = lambda text: ctypes.create_string_buffer(uuid.UUID(text).bytes_le, 16)
    enumerator, device, client, capture, mix = (ctypes.c_void_p() for _ in range(5))
    ole32.CoInitializeEx(None, 0)
    try:
        ole32.CoCreateInstance(guid("BCDE0395-E52F-467C-8E3D-C4579291692E"), None, 23,  # MMDeviceEnumerator
                               guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), ctypes.byref(enumerator))
        com(enumerator, 4, 0, 0, ctypes.byref(device))  # GetDefaultAudioEndpoint(saída, padrão)
        com(device, 3, guid("1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"), 23, None, ctypes.byref(client))  # IAudioClient
        com(client, 8, ctypes.byref(mix))  # GetMixFormat
        _, channels, rate, _, _, bits, _ = struct.unpack("<HHIIHHH", ctypes.string_at(mix, 18))
        if bits != 32:  # o Windows mistura o som em float de 32 bits; outro formato não é esperado
            raise UserError("A saída de som usa um formato que a legenda ao vivo não sabe ler.")
        # modo compartilhado, AUDCLNT_STREAMFLAGS_LOOPBACK, 1 s de espaço
        com(client, 3, 0, 0x20000, ctypes.c_longlong(10_000_000), ctypes.c_longlong(0), mix, None)
        com(client, 14, guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317"), ctypes.byref(capture))  # IAudioCaptureClient
        com(client, 10)  # Start
        frames, data, flags = ctypes.c_uint32(), ctypes.c_void_p(), ctypes.c_uint32()
        while not stop.is_set():
            time.sleep(0.1)
            blocks = []
            while True:
                com(capture, 5, ctypes.byref(frames))  # GetNextPacketSize
                if not frames.value:
                    break
                com(capture, 3, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags), None, None)  # GetBuffer
                if flags.value & 2:  # AUDCLNT_BUFFERFLAGS_SILENT
                    blocks.append(np.zeros(frames.value, np.float32))
                else:
                    sound = np.frombuffer(ctypes.string_at(data, frames.value * channels * 4), np.float32)
                    blocks.append(sound.reshape(-1, channels).mean(1))
                com(capture, 4, frames)  # ReleaseBuffer
            # sem nada tocando, o Windows não manda nada; o silêncio entra para o corte da fala continuar funcionando
            sound = np.concatenate(blocks) if blocks else np.zeros(rate // 10, np.float32)
            yield np.interp(np.arange(0, len(sound), rate / RATE), np.arange(len(sound)), sound).astype(np.float32)
    except OSError as e:
        raise UserError("Não foi possível ouvir o som do computador. Confira se há um alto-falante ou fone ligado. "
                        "Se trocou a saída de som, ligue a legenda de novo.") from e
    finally:
        for obj in (capture, client, device, enumerator):  # Release; soltar o IAudioClient para a captura
            if obj:
                com(obj, 2)
        if mix:
            ctypes.windll.ole32.CoTaskMemFree(mix)
        ctypes.windll.ole32.CoUninitialize()  # não devolve código de erro, então não passa pelo oledll


# ---------- pedaços de fala ----------

def chunk_end(speech, length):
    """Onde cortar o áudio guardado, em amostras, ou None para esperar mais som.

    speech: trechos com fala achados pelo detector, em ordem. O corte cai no fim de um trecho que já
    terminou, para não partir palavras, e deixa pedaços de SHORTEST a LONGEST segundos.
    """
    if not speech:
        return None
    first = speech[0]["start"]
    ends = [s["end"] for s in speech if s["end"] < length]  # o último trecho só terminou se houver silêncio depois
    fits = [e for e in ends if SHORTEST * RATE <= e - first <= LONGEST * RATE]
    if fits:
        return fits[-1]
    if length - first >= LONGEST * RATE:  # fala corrida, sem pausa no tamanho certo: a maior pausa que cabe
        shorter = [e for e in ends if e - first <= LONGEST * RATE]
        return shorter[-1] if shorter else first + LONGEST * RATE
    if ends and ends[-1] == speech[-1]["end"] and length - ends[-1] >= ENDED * RATE:
        return ends[-1]  # a pessoa parou de falar: mostra a frase curta sem esperar
    return None


def join(pending, text):
    """Junta o texto novo ao que estava esperando. Devolve (linha para traduzir, o que continua esperando).

    Um pedaço que termina no meio da frase espera o próximo, mas só um, para a legenda não atrasar demais.
    """
    text = f"{pending} {text}".strip()
    if pending or text.endswith(SENTENCE_END):
        return text, ""
    return "", text


# ---------- tudo junto ----------

def load_whisper():
    for device, kind in DEVICES:
        try:
            model = whisper(device, kind)
            list(model.transcribe(np.zeros(RATE, np.float32), language="en")[0])  # a placa só falha ao trabalhar
            return model
        except (RuntimeError, ValueError) as e:
            if device == "cpu":
                raise
            print("GPU indisponível, usando o processador (mais lento):", e)


def listen(target, stop, state):
    """Legenda o som do computador até stop ser acionado. Atualiza state["status"] e state["lines"]."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    model = load_whisper()
    ollama("generate", model=TRANSLATOR)  # carrega o tradutor agora, para a primeira legenda não demorar
    sound = queue.Queue()

    def hear():  # roda à parte, para o som não se perder enquanto a fala anterior é traduzida
        try:
            for block in loopback(stop):
                sound.put(block)
            sound.put(None)
        except Exception as e:  # o erro aparece pela linha principal
            sound.put(e)

    def show(text, source):
        line = {"text": text, "translation": None}
        lines = state["lines"]
        previous = [p for p in lines[-4:] if p["translation"]]
        lines.append(line)
        del lines[:-KEEP]
        line["translation"] = text if source == target else translate_line(text, previous, target)

    # pausas a partir de 0,3 s separam os trechos; o padrão do faster-whisper (2 s) é para arquivos inteiros
    vad = VadOptions(min_silence_duration_ms=300, speech_pad_ms=150)
    audio, pending, source = np.zeros(0, np.float32), "", None
    threading.Thread(target=hear, daemon=True).start()
    state["status"] = "listening"
    try:
        while not stop.is_set():
            blocks = [sound.get()]
            while not sound.empty():  # o que chegou enquanto a fala anterior era traduzida
                blocks.append(sound.get())
            if isinstance(blocks[-1], Exception):  # a escuta parou: erro ou fim (é sempre o último item)
                raise blocks[-1]
            if blocks[-1] is None:
                break
            audio = np.concatenate([audio, *blocks])
            speech = get_speech_timestamps(audio, vad)
            if not speech:
                if len(audio) >= ENDED * RATE:  # silêncio: o que estava esperando aparece
                    line, pending = join(pending, "")
                    if line:
                        show(line, source)
                    audio = audio[-RATE // 2:]  # meio segundo fica: pode ser o começo de uma fala
                continue
            end = chunk_end(speech, len(audio))
            if end is None:
                continue
            context = state["lines"][-1]["text"] if state["lines"] else None  # ajuda a pontuar e a manter os nomes
            parts, info = model.transcribe(audio[speech[0]["start"]:end], vad_filter=False,
                                           condition_on_previous_text=False, initial_prompt=context)
            text = " ".join(p.text.strip() for p in parts).strip()
            audio, source = audio[end:], info.language
            line, pending = join(pending, text)
            if line:
                show(line, source)
    finally:
        stop.set()
        try:
            ollama("generate", model=TRANSLATOR, keep_alive=0)  # libera a placa de vídeo
        except OSError:
            pass
