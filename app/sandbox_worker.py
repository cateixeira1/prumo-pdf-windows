"""
O leitor isolado (PrumoPDF.exe --sandbox-worker): lê PDFs e imagens a pedido do Prumo.

Roda sem Qt. Recebe os bytes do documento pelo canal (não abre os arquivos do usuário: no AppContainer
ele nem conseguiria), guarda poucos documentos na memória e responde com dados simples (sandbox_proto).
Arquivos temporários, quando uma função antiga precisa de um caminho, ficam na pasta temporária do
próprio leitor, a única onde ele pode gravar.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from collections import OrderedDict

import isolation
import sandbox_proto as proto

DOC_BUDGET = 768 * 1024 * 1024
MAX_DOCS = 6
MAX_OPEN = 3
MAX_TEXTPAGES = 8


class NeedDoc(Exception):
    pass


class State:
    def __init__(self, level: str):
        self.level = level
        self.docs: OrderedDict[str, bytes] = OrderedDict()
        self.files: dict[str, str] = {}
        self.open: OrderedDict[tuple, object] = OrderedDict()
        self.textpages: OrderedDict[tuple, tuple] = OrderedDict()
        self.tmp = tempfile.mkdtemp(prefix=f"prumo-leitor-{os.getpid()}-")   # o PID diz se o dono ainda está vivo

    # --- documentos -----------------------------------------------------------

    def data(self, key: str | None) -> bytes:
        if not key or key not in self.docs:
            raise NeedDoc()
        self.docs.move_to_end(key)
        return self.docs[key]

    def load(self, key: str, data: bytes) -> None:
        self.drop(key)
        self.docs[key] = data
        while len(self.docs) > MAX_DOCS or (len(self.docs) > 1 and sum(map(len, self.docs.values())) > DOC_BUDGET):
            self.drop(next(iter(self.docs)))

    def drop(self, key: str) -> None:
        for k in [k for k in self.textpages if k[0] == key]:
            self._close_textpage(k)
        for k in [k for k in self.open if k[0] == key]:
            self._close_pdf(k)
        self.docs.pop(key, None)
        f = self.files.pop(key, None)
        if f:
            try:
                os.remove(f)
            except OSError:
                pass

    def drop_file(self, key: str) -> None:
        f = self.files.pop(key, None)
        if f:
            try:
                os.remove(f)
            except OSError:
                pass

    def path(self, key: str, suffix: str = ".pdf") -> str:
        """O documento num arquivo temporário do leitor, para funções que pedem um caminho."""
        data = self.data(key)
        f = self.files.get(key)
        if f is None or not os.path.exists(f):
            fd, f = tempfile.mkstemp(suffix=suffix, dir=self.tmp)
            with os.fdopen(fd, "wb") as out:
                out.write(data)
            self.files[key] = f
        return f

    def pdf(self, key: str, password: str | None):
        import core
        k = (key, password or "")
        pdf = self.open.get(k)
        if pdf is not None:
            self.open.move_to_end(k)
            return pdf
        pdf = core.open_for_render(self.data(key), password)
        self.open[k] = pdf
        while len(self.open) > MAX_OPEN:
            self._close_pdf(next(iter(self.open)))
        return pdf

    def _close_pdf(self, k) -> None:
        for t in [t for t in self.textpages if t[:2] == k]:
            self._close_textpage(t)
        pdf = self.open.pop(k, None)
        if pdf is not None:
            try:
                pdf.close()
            except Exception:  # noqa: BLE001
                pass

    def textpage(self, key: str, password: str | None, index: int):
        import reader_text
        k = (key, password or "", index)
        e = self.textpages.get(k)
        if e is not None:
            self.textpages.move_to_end(k)
            return e
        pdf = self.pdf(key, password)
        if not 0 <= index < len(pdf):
            raise IndexError("página fora do documento")
        page = pdf[index]
        tp = page.get_textpage()
        e = (page, tp, reader_text.PageGeom(page))
        self.textpages[k] = e
        while len(self.textpages) > MAX_TEXTPAGES:
            self._close_textpage(next(iter(self.textpages)))
        return e

    def _close_textpage(self, k) -> None:
        e = self.textpages.pop(k, None)
        if e is not None:
            try:
                e[1].close()
                e[0].close()
            except Exception:  # noqa: BLE001
                pass

    def cleanup(self) -> None:
        for k in list(self.docs):
            self.drop(k)
        shutil.rmtree(self.tmp, ignore_errors=True)


# --- Operações ----------------------------------------------------------------------

def op_ping(st, h, a, blobs):
    return {"level": st.level, "pid": os.getpid(), "platform": sys.platform}, []


def op_load(st, h, a, blobs):
    if len(blobs) != 1:
        raise ValueError("load sem documento")
    st.load(str(a["key"]), bytes(blobs[0]))
    return {}, []


def op_drop(st, h, a, blobs):
    st.drop(str(a["key"]))
    return {}, []


def op_render(st, h, a, blobs):
    """
    Página desenhada. Devolve o bitmap do PDFium sem copiar: ele só é fechado depois do envio (Later).
    Com "full", a página inteira (MediaBox): o recorte muda num documento aberto só para isso.
    """
    import core
    full = bool(a.get("full"))
    pdf = core.open_for_render(st.data(h.get("doc")), a.get("password")) if full else \
        st.pdf(h.get("doc"), a.get("password"))
    index = int(a["page"])
    if not 0 <= index < len(pdf):
        if full:
            pdf.close()
        return {"missing": True}, []
    pg = pdf[index]
    try:
        if full:
            pg.set_cropbox(*pg.get_mediabox())
        w = pg.get_width() or 1
        bmp = pg.render(scale=max(0.05, int(a["px"]) / w), prefer_bgrx=True)
    finally:
        pg.close()
    head = {"width": bmp.width, "height": bmp.height, "stride": bmp.stride}

    def done():
        bmp.close()
        if full:
            pdf.close()
    return head, Later([memoryview(bmp.buffer).cast("B")], done)


class Later(list):
    """Blocos de resposta que dependem de um recurso; `done` roda depois do envio."""

    def __init__(self, items, done):
        super().__init__(items)
        self.done = done


def op_page_sizes(st, h, a, blobs):
    pdf = st.pdf(h.get("doc"), a.get("password"))
    return {"sizes": [list(pdf.get_page_size(i)) for i in range(len(pdf))]}, []


def op_page_count(st, h, a, blobs):
    return {"count": len(st.pdf(h.get("doc"), a.get("password")))}, []


def op_texts(st, h, a, blobs):
    pdf = st.pdf(h.get("doc"), a.get("password"))
    out = []
    for i in range(len(pdf)):
        page = pdf[i]
        tp = page.get_textpage()
        try:
            out.append(tp.get_text_range() or "")
        finally:
            tp.close()
            page.close()
    return {"texts": out}, []


def op_analyze(st, h, a, blobs):
    import core
    info = core.analyze_local(st.data(h.get("doc")), bool(a.get("with_text")))
    return {"info": core.docinfo_to_dict(info)}, []


def op_library_analyze(st, h, a, blobs):
    from library import Library
    key = h.get("doc")
    try:
        return {"result": Library.analyze_local(st.path(key))}, []
    finally:
        st.drop_file(key)        # o arquivo temporário (texto claro) só existe durante a análise


def op_search(st, h, a, blobs):
    import reader_text
    pdf = st.pdf(h.get("doc"), a.get("password"))
    q = str(a["query"])
    hits, any_text = [], False
    for i in range(max(0, int(a["start"])), min(len(pdf), int(a["end"]))):
        found = reader_text.search_page(pdf, i, q)
        for hit in found:
            hits.append([i, [list(r) for r in hit.rects]])
        if found:
            any_text = True
        elif not any_text:
            pg = pdf[i]
            tp = pg.get_textpage()
            any_text = tp.count_chars() > 0
            tp.close()
            pg.close()
    return {"hits": hits, "any_text": any_text}, []


def op_text_page(st, h, a, blobs):
    page, tp, geom = st.textpage(h.get("doc"), a.get("password"), int(a["page"]))
    n = tp.count_chars()
    boxes = []
    for k in range(n):
        try:
            box = tp.get_charbox(k)
        except Exception:  # noqa: BLE001
            box = (0, 0, 0, 0)
        l, b, r, t = box
        boxes.append(list(geom.rect_to_view(box)) if r > l and t > b else None)
    text = tp.get_text_range(0, n) if n else ""
    g = [geom.a, geom.b, geom.c, geom.d, geom.e, geom.f, geom.w, geom.h]
    return {"geom": g, "boxes": boxes, "text": text}, []


def op_text_rects(st, h, a, blobs):
    _page, tp, _geom = st.textpage(h.get("doc"), a.get("password"), int(a["page"]))
    start, end = int(a["a"]), int(a["b"])
    if end <= start:
        return {"rects": []}, []
    n = tp.count_rects(start, end - start)
    return {"rects": [list(tp.get_rect(k)) for k in range(n)]}, []


def op_text_range(st, h, a, blobs):
    _page, tp, _geom = st.textpage(h.get("doc"), a.get("password"), int(a["page"]))
    start, end = int(a["a"]), int(a["b"])
    return {"text": (tp.get_text_range(start, end - start) or "") if end > start else ""}, []


def _safe_name(name, default: str = "arquivo.pdf") -> str:
    import re
    base = os.path.basename(str(name or "")).strip().strip(".")
    base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", base)[:120]
    return base or default


def op_call(st, h, a, blobs):
    """Roda uma função marcada com @isolation.isolated, com os arquivos na pasta temporária do leitor."""
    import hashlib
    import importlib

    import typed_json
    name = str(a.get("fn") or "")
    module = name.rsplit(".", 1)[0]
    if module not in isolation.MODULES:
        raise PermissionError("função não permitida")
    importlib.import_module(module)
    spec = isolation.REGISTRY.get(name)
    if spec is None:
        raise PermissionError("função não permitida")
    params = spec.signature().parameters
    hints = spec.hints()
    work = tempfile.mkdtemp(dir=st.tmp)
    try:
        kwargs, paths, before = {}, {}, {}

        def materialize(ref):
            if not isinstance(ref, dict) or not isinstance(ref.get("$in"), int) or not 0 <= ref["$in"] < len(blobs):
                raise ValueError("arquivo inválido")
            folder = os.path.join(work, f"in{ref['$in']}")
            os.makedirs(folder, exist_ok=True)
            path = os.path.join(folder, _safe_name(ref.get("name")))
            with open(path, "wb") as f:
                f.write(blobs[ref["$in"]])
            return path
        for pname, v in (a.get("args") or {}).items():
            if pname not in params or pname in spec.drop:
                raise ValueError(f"parâmetro inesperado: {pname}")
            if pname in spec.inputs or pname in spec.inouts:
                kwargs[pname] = [materialize(r) for r in v] if isinstance(v, list) else materialize(v)
                if pname in spec.inouts:
                    paths[pname] = kwargs[pname]
                    with open(kwargs[pname], "rb") as f:
                        before[pname] = hashlib.sha256(f.read()).digest()
            elif pname in spec.outputs:
                if not isinstance(v, dict):
                    raise ValueError("saída inválida")
                if isinstance(v.get("names"), list):
                    outs = []
                    for i, n in enumerate(v["names"][:1000]):
                        folder = os.path.join(work, f"out-{pname}-{i}")
                        os.makedirs(folder, exist_ok=True)
                        paths[f"{pname}:{i}"] = os.path.join(folder, _safe_name(n))
                        outs.append(paths[f"{pname}:{i}"])
                    kwargs[pname] = outs
                else:
                    folder = os.path.join(work, f"out-{pname}")
                    os.makedirs(folder, exist_ok=True)
                    kwargs[pname] = paths[pname] = os.path.join(folder, _safe_name(v.get("name")))
            else:
                kwargs[pname] = typed_json.load(v, hints.get(pname, object))
        from pathlib import Path
        for pname in list(kwargs):            # as funções recebem Path, como na janela
            if pname in spec.inputs or pname in spec.inouts or pname in spec.outputs:
                v = kwargs[pname]
                kwargs[pname] = [Path(x) for x in v] if isinstance(v, list) else Path(v)
        for d in spec.drop:
            if d in params:
                kwargs[d] = None
        if spec.progress and spec.progress in params:
            def progress(k, total, label=None):
                st.emit({"progress": [int(k), int(total), None if label is None else str(label)[:300]]})
            kwargs[spec.progress] = progress
        result = spec.fn(**kwargs)
        out, files = [], {}
        for pname, path in paths.items():
            if not os.path.exists(path):
                continue
            with open(path, "rb") as f:
                data = f.read()
            if pname in before and hashlib.sha256(data).digest() == before[pname]:
                continue                       # não mudou: o Prumo não regrava o arquivo
            files[pname] = len(out)
            out.append(data)
        return {"result": typed_json.dump(result), "files": files}, out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _attempt(fn) -> str:
    try:
        fn()
        return "ok"
    except Exception as exc:  # noqa: BLE001
        return f"{type(exc).__name__}: {exc}"[:300]


def _token_info() -> dict:
    if sys.platform != "win32":
        return {}
    import ctypes
    from ctypes import wintypes
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    tok = wintypes.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(), 0x8, ctypes.byref(tok)):
        return {"token": "erro"}
    out = {}
    v = wintypes.DWORD()
    n = wintypes.DWORD()
    if adv.GetTokenInformation(tok, 29, ctypes.byref(v), 4, ctypes.byref(n)):     # TokenIsAppContainer
        out["appcontainer"] = bool(v.value)
    buf = ctypes.create_string_buffer(256)
    if adv.GetTokenInformation(tok, 25, buf, 256, ctypes.byref(n)):               # TokenIntegrityLevel
        sid = ctypes.cast(buf, ctypes.POINTER(ctypes.c_void_p))[0]
        adv.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
        adv.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)
        adv.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
        adv.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
        cnt = adv.GetSidSubAuthorityCount(sid)[0]
        out["integrity"] = int(adv.GetSidSubAuthority(sid, cnt - 1)[0])
    k32.CloseHandle(tok)
    return out


def op_probe(st, h, a, blobs):
    """Só para testes e para a autoconferência: tenta o que o isolamento deve impedir."""
    import socket
    import subprocess
    out = {"read": {}, "level": st.level}
    for p in a.get("read") or []:
        out["read"][p] = _attempt(lambda p=p: open(p, "rb").read(16))
    wd = a.get("write_dir")
    if wd:
        target = os.path.join(wd, f"prumo-leitor-teste-{os.getpid()}.txt")

        def write():
            with open(target, "w") as f:
                f.write("x")
            os.remove(target)
        out["write"] = _attempt(write)
        out["list"] = _attempt(lambda: os.listdir(wd))
    out["network"] = _attempt(lambda: socket.create_connection((a.get("host") or "1.1.1.1",
                                                                int(a.get("port") or 443)), timeout=5).close())
    cmd = [os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "cmd.exe"), "/c", "exit", "0"] \
        if sys.platform == "win32" else ["/bin/true"]
    out["process"] = _attempt(lambda: subprocess.run(cmd, check=True, timeout=10,
                                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                                     stderr=subprocess.DEVNULL))
    out["temp_write"] = _attempt(lambda: tempfile.NamedTemporaryFile(dir=st.tmp).close())
    out.update(_token_info())
    return out, []


def op_crash(st, h, a, blobs):
    """Só para testes: simula uma falha grave no PDFium (o leitor cai no meio do pedido)."""
    if a.get("hang"):
        time.sleep(3600)
    os._exit(3)


def op_alloc(st, h, a, blobs):
    """Só para testes: pede memória, para conferir o limite do Job Object."""
    block = bytearray(int(a["mb"]) * 1024 * 1024)
    block[::4096] = b"x" * len(block[::4096])       # toca cada página, para a memória ser de fato usada
    return {"size": len(block)}, []


OPS = {
    "ping": op_ping, "load": op_load, "drop": op_drop, "render": op_render, "page_sizes": op_page_sizes,
    "page_count": op_page_count, "texts": op_texts, "analyze": op_analyze, "library_analyze": op_library_analyze,
    "search": op_search, "text_page": op_text_page, "text_rects": op_text_rects, "text_range": op_text_range,
    "probe": op_probe, "crash": op_crash, "alloc": op_alloc, "call": op_call,
}


def write_stderr(text: str) -> None:
    """Escreve no canal de erros mesmo na versão montada sem console (onde sys.stderr é None)."""
    data = text.encode("utf-8", "replace")
    if sys.platform == "win32":
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetStdHandle.restype = ctypes.c_void_p
        h = k32.GetStdHandle(-12)
        if h and h != ctypes.c_void_p(-1).value:
            n = ctypes.c_ulong()
            k32.WriteFile(ctypes.c_void_p(h), data, len(data), ctypes.byref(n), None)
        return
    os.write(2, data)


class _StderrWriter:
    def write(self, text):
        write_stderr(text)
        return len(text)

    def flush(self):
        pass


def _stderr_file():
    """O canal de erros como arquivo de verdade (o faulthandler precisa de um descritor)."""
    try:
        if sys.platform == "win32":
            import ctypes
            import msvcrt
            k32 = ctypes.WinDLL("kernel32", use_last_error=True)
            k32.GetStdHandle.restype = ctypes.c_void_p
            h = k32.GetStdHandle(-12)
            if not h or h == ctypes.c_void_p(-1).value:
                return None
            fd = msvcrt.open_osfhandle(h, os.O_WRONLY)
        else:
            fd = os.dup(2)
        return open(fd, "w", encoding="utf-8", errors="replace", buffering=1)
    except Exception:  # noqa: BLE001
        return None


def _open_channels(args):
    if sys.platform == "win32":
        import msvcrt
        fd_in = msvcrt.open_osfhandle(int(args[0]), os.O_RDONLY)
        fd_out = msvcrt.open_osfhandle(int(args[1]), os.O_WRONLY)
    else:
        fd_in, fd_out = int(args[0]), int(args[1])
    return open(fd_in, "rb", buffering=0), open(fd_out, "wb", buffering=1 << 16)


def fix_private_dirs() -> None:
    """
    No Windows, o Python novo cria as pastas de tempfile.mkdtemp (os.mkdir com 0o700) com uma lista de acesso
    só para o usuário, o SYSTEM e os administradores. Dentro do AppContainer isso tranca o próprio leitor
    fora da pasta que ele acabou de criar (o acesso exige também o SID do AppContainer): criar um arquivo
    lá dentro falhava sem parar. Aqui as pastas herdam a lista de acesso da pasta temporária do leitor, que
    já é só do usuário e deste AppContainer.
    """
    if sys.platform != "win32":
        return
    original = os.mkdir

    def mkdir(path, mode=0o777, *, dir_fd=None):
        return original(path, 0o777 if mode == 0o700 else mode, dir_fd=dir_fd)
    os.mkdir = mkdir


def limit_images() -> None:
    """Imagens: no máximo 100 milhões de pixels (uma folha A4 a 600 dpi tem 35 milhões); acima disso, erro."""
    import warnings
    try:
        from PIL import Image
    except Exception:  # noqa: BLE001
        return
    Image.MAX_IMAGE_PIXELS = 100_000_000
    warnings.simplefilter("error", Image.DecompressionBombWarning)


def main(args: list[str]) -> int:
    if len(args) < 3:
        return 2
    import faulthandler
    fix_private_dirs()
    err = _stderr_file()
    if err is not None:
        sys.stderr = err
        faulthandler.enable(err)       # falha grave: o rastro vai para o canal de erros, que o Prumo guarda
    elif sys.stderr is None:
        sys.stderr = _StderrWriter()
    fin, fout = _open_channels(args)
    sys.stdout = sys.stderr            # nada pode escrever no canal de respostas por engano
    isolation.LOCAL = True
    limit_images()
    st = State(args[2])
    st.emit = lambda head: proto.send(fout, head)
    try:
        while True:
            try:
                head, blobs = proto.recv(fin)
            except EOFError:
                return 0
            fn = OPS.get(head.get("op"))
            args_ = head.get("args") if isinstance(head.get("args"), dict) else {}
            if fn is None:
                proto.send(fout, {"ok": False, "error": "unknown_op", "message": "operação desconhecida"})
                continue
            deadline = head.get("deadline")
            if isinstance(deadline, (int, float)) and not isinstance(deadline, bool) and deadline > 2:
                # Pouco antes de o Prumo desistir, o rastro de onde o leitor está vai para o canal de erros.
                faulthandler.dump_traceback_later(deadline - 1.5, exit=False)
            try:
                res, out = fn(st, head, args_, blobs)
                res["ok"] = True
            except NeedDoc:
                res, out = {"ok": False, "need_doc": True}, []
            except MemoryError:
                res, out = {"ok": False, "error": "memory", "message": "Memória insuficiente para ler o arquivo."}, []
            except Exception as exc:  # noqa: BLE001
                res, out = {"ok": False, "error": type(exc).__name__, "message": str(exc)[:2000]}, []
            faulthandler.cancel_dump_traceback_later()
            try:
                proto.send(fout, res, out)
            finally:
                if isinstance(out, Later):
                    out.done()
    finally:
        st.cleanup()
