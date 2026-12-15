"""Legenda ao vivo: ouve o som de um programa (ou de todos), entende a fala em pedaços curtos e traduz.

Tudo fica na memória: nenhum áudio, vídeo ou texto é gravado no disco.
"""
import ctypes
import os
import queue
import struct
import threading
import time
import uuid
from pathlib import Path

import numpy as np

from pipeline import DEVICES, TRANSLATOR, IncompleteTranslation, UserError, ollama, translate_line, whisper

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


def guid(text):
    return ctypes.create_string_buffer(uuid.UUID(text).bytes_le, 16)


IAUDIOCLIENT = "1CB9AD4C-DBFA-4C32-B178-C2F568A703B2"


class Blob(ctypes.Structure):  # PROPVARIANT do tipo VT_BLOB
    _fields_ = [("vt", ctypes.c_ushort), ("reserved", ctypes.c_ushort * 3), ("size", ctypes.c_ulong),
                ("data", ctypes.c_void_p)]


def when_ready(done):
    """Objeto COM mínimo que o Windows chama quando a captura fica pronta (IActivateAudioInterfaceCompletionHandler).

    Devolve (objeto, o que precisa continuar existindo enquanto o Windows pode chamá-lo).
    """
    known = {uuid.UUID(i).bytes_le for i in ("00000000-0000-0000-C000-000000000046",  # IUnknown
                                              "41D949AB-9862-444A-80F6-C261334DA5EB",  # o próprio aviso
                                              "94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90")}  # IAgileObject: qualquer thread

    def query(this, iid, out):
        out[0] = this if ctypes.string_at(iid, 16) in known else None
        return 0 if out[0] else -2147467262  # E_NOINTERFACE

    count = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(lambda this: 1)  # objeto fixo: não conta referências
    methods = (ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p))(query),
               count, count,
               ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)(lambda this, op: done.set() or 0))
    table = (ctypes.c_void_p * 4)(*[ctypes.cast(m, ctypes.c_void_p) for m in methods])
    obj = ctypes.c_void_p(ctypes.addressof(table))  # um objeto COM começa com o endereço da tabela de métodos
    return ctypes.byref(obj), (methods, table, obj)


def speakers():
    """A saída de som padrão do Windows (IMMDevice). Quem chama solta com com(objeto, 2)."""
    enumerator, device = ctypes.c_void_p(), ctypes.c_void_p()
    ctypes.oledll.ole32.CoCreateInstance(guid("BCDE0395-E52F-467C-8E3D-C4579291692E"), None, 23,  # MMDeviceEnumerator
                                         guid("A95664D2-9614-4F35-A746-DE8DB63617E6"), ctypes.byref(enumerator))
    try:
        com(enumerator, 4, 0, 0, ctypes.byref(device))  # GetDefaultAudioEndpoint(saída, padrão)
    finally:
        com(enumerator, 2)
    return device


def program_name(pid):
    """Nome que o Windows mostra para o programa (ex.: Microsoft Edge); sem ele, o nome do .exe."""
    kernel32, version = ctypes.windll.kernel32, ctypes.windll.version
    process = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    path, size = ctypes.create_unicode_buffer(1024), ctypes.c_uint32(1024)
    found = process and kernel32.QueryFullProcessImageNameW(process, 0, path, ctypes.byref(size))
    if process:
        kernel32.CloseHandle(process)
    if not found:
        return f"Programa {pid}"
    info = ctypes.create_string_buffer(version.GetFileVersionInfoSizeW(path.value, None) or 1)
    value, length = ctypes.c_void_p(), ctypes.c_uint()
    if (version.GetFileVersionInfoW(path.value, 0, len(info), info)
            and version.VerQueryValueW(info, r"\VarFileInfo\Translation", ctypes.byref(value), ctypes.byref(length))
            and length.value >= 4):
        language = "%04x%04x" % struct.unpack("<HH", ctypes.string_at(value, 4))
        if version.VerQueryValueW(info, rf"\StringFileInfo\{language}\FileDescription", ctypes.byref(value),
                                  ctypes.byref(length)) and length.value > 1:
            return ctypes.wstring_at(value).strip()
    return Path(path.value).stem


def programs():
    """Programas com som aberto na saída de som padrão, mesmo pausados: {pid: nome}."""
    ctypes.oledll.ole32.CoInitializeEx(None, 0)
    device, manager, sessions = speakers(), ctypes.c_void_p(), ctypes.c_void_p()
    found, count = {}, ctypes.c_int()
    try:
        com(device, 3, guid("77AA99A0-1BD6-484F-8BC7-2C654C9A9B6F"), 23, None, ctypes.byref(manager))  # sessões
        com(manager, 5, ctypes.byref(sessions))  # GetSessionEnumerator
        com(sessions, 3, ctypes.byref(count))
        for i in range(count.value):
            session, details, pid, state = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_uint32(), ctypes.c_int()
            com(sessions, 4, i, ctypes.byref(session))
            com(session, 0, guid("BFB7FF88-7239-4FC9-8FA2-07C950BE9C6D"), ctypes.byref(details))  # IAudioSessionControl2
            com(details, 14, ctypes.byref(pid))
            com(details, 3, ctypes.byref(state))
            if pid.value not in (0, os.getpid()) and state.value != 2:  # 0: sons do sistema; 2: sessão encerrada
                found[pid.value] = program_name(pid.value)
            com(details, 2), com(session, 2)
    finally:
        for obj in (sessions, manager, device):
            if obj:
                com(obj, 2)
        ctypes.windll.ole32.CoUninitialize()
    return found


def loopback(pid, stop):
    """Entrega o som do programa pid (com os processos que ele abriu) ou, com pid 0, tudo o que sai no alto-falante.

    Mono 16 kHz, a cada 0,1 s. É o mesmo recurso da Legenda ao Vivo do Windows: só escuta, não grava nem baixa nada.
    """
    ole32, kernel32 = ctypes.oledll.ole32, ctypes.windll.kernel32
    client, capture, operation, source = (ctypes.c_void_p() for _ in range(4))
    ready = kernel32.CreateEventW(None, False, False, None)  # o Windows avisa a cada pacote de som
    ole32.CoInitializeEx(None, 0)
    try:
        if pid:  # captura por programa (process loopback, Windows 11)
            done = threading.Event()
            handler, keep = when_ready(done)
            params = ctypes.create_string_buffer(struct.pack("<III", 1, pid, 0), 12)  # PROCESS_LOOPBACK, incluir
            blob = Blob(vt=65, size=12, data=ctypes.cast(params, ctypes.c_void_p))
            ctypes.oledll.mmdevapi.ActivateAudioInterfaceAsync("VAD\\Process_Loopback", guid(IAUDIOCLIENT),
                                                               ctypes.byref(blob), handler, ctypes.byref(operation))
            if not done.wait(10):
                raise OSError("o Windows não liberou a captura de som")
            result = ctypes.c_long()
            com(operation, 3, ctypes.byref(result), ctypes.byref(source))  # GetActivateResult
            if result.value < 0:
                raise OSError(result.value, "captura de som recusada")
            com(source, 0, guid(IAUDIOCLIENT), ctypes.byref(client))  # QueryInterface
        else:  # tudo o que sai na saída de som padrão
            source = speakers()
            com(source, 3, guid(IAUDIOCLIENT), 23, None, ctypes.byref(client))  # Activate
        # o Windows já entrega em float mono 16 kHz (AUTOCONVERTPCM e SRC_DEFAULT_QUALITY), avisando por evento:
        # a captura por programa guarda só uns 30 ms, então esperar sem aviso perde som
        wanted = ctypes.create_string_buffer(struct.pack("<HHIIHHH", 3, 1, RATE, RATE * 4, 4, 32, 0), 18)
        com(client, 3, 0, ctypes.c_uint32(0x88060000), ctypes.c_longlong(0), ctypes.c_longlong(0), wanted, None)
        com(client, 13, ctypes.c_void_p(ready))  # SetEventHandle
        com(client, 14, guid("C8ADBD64-E71E-48A0-A4DE-185C395CD317"), ctypes.byref(capture))  # IAudioCaptureClient
        com(client, 10)  # Start
        frames, data, flags = ctypes.c_uint32(), ctypes.c_void_p(), ctypes.c_uint32()
        while not stop.is_set():
            blocks, until = [], time.monotonic() + 0.1
            while time.monotonic() < until and kernel32.WaitForSingleObject(ready, 100) == 0:
                while True:
                    com(capture, 5, ctypes.byref(frames))  # GetNextPacketSize
                    if not frames.value:
                        break
                    com(capture, 3, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags), None, None)  # GetBuffer
                    silent = flags.value & 2  # AUDCLNT_BUFFERFLAGS_SILENT
                    blocks.append(np.zeros(frames.value, np.float32) if silent else
                                  np.frombuffer(ctypes.string_at(data, frames.value * 4), np.float32))
                    com(capture, 4, frames)  # ReleaseBuffer
            # sem nada tocando, o Windows não manda nada; o silêncio entra para o corte da fala continuar funcionando
            yield np.concatenate(blocks) if blocks else np.zeros(RATE // 10, np.float32)
    except OSError as e:
        raise UserError("Não foi possível ouvir o som. Confira se o programa escolhido ainda está aberto "
                        "e ligue a legenda de novo. A legenda ao vivo precisa do Windows 11.") from e
    finally:
        for obj in (capture, client, source, operation):  # Release
            if obj:
                com(obj, 2)
        kernel32.CloseHandle(ready)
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


def listen(target, pid, stop, state):
    """Legenda o som do programa pid (0: todos) até stop ser acionado. Atualiza state["status"] e state["lines"]."""
    from faster_whisper.vad import VadOptions, get_speech_timestamps

    model = load_whisper()
    ollama("generate", model=TRANSLATOR)  # carrega o tradutor agora, para a primeira legenda não demorar
    sound = queue.Queue()

    def hear():  # roda à parte, para o som não se perder enquanto a fala anterior é traduzida
        try:
            for block in loopback(pid, stop):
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
        try:
            line["translation"] = text if source == target else translate_line(text, previous, target)
        except IncompleteTranslation:
            line["translation"] = text  # uma fala ruim não interrompe a aula inteira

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
