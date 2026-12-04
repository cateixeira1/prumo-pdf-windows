"""
Leitor isolado: tudo que interpreta um PDF ou uma imagem recebida roda num processo separado.

O Prumo (este processo) não abre o PDF no PDFium. Ele lê os bytes do arquivo e os entrega ao leitor
isolado (sandbox_worker), que devolve só dados simples: páginas desenhadas (bytes crus de pixels), texto,
números. No Windows o leitor roda num AppContainer sem capacidades, preso num Job Object (winsandbox):
se um PDF montado para explorar uma falha do PDFium tomar conta do leitor, ele fica sem acesso aos
arquivos do usuário, à rede e à chave do cofre, e não consegue criar processos.

Há dois leitores: "view" atende a janela (páginas, miniaturas, texto para selecionar) e "batch" atende o
trabalho em segundo plano (análise dos PDFs novos, conversões). Assim uma análise longa não atrasa a
rolagem do leitor.

Falha controlada: se o leitor cair, estourar a memória ou passar do tempo, a chamada levanta
SandboxCrashed ou SandboxTimeout, o processo é encerrado e o próximo pedido abre outro leitor.
"""

from __future__ import annotations

import hashlib
import os
import sys
import threading
import time
from pathlib import Path

import sandbox_proto as proto

GB = 1024 ** 3
MB = 1024 ** 2
MAX_DOC = 1536 * MB                   # maior arquivo entregue ao leitor
MAX_RESPONSE = 1536 * MB              # maior resposta aceita (uma página enorme desenhada)
START_TIMEOUT = 45.0                  # o .exe instalado abre o leitor em ~1 s; o primeiro, com antivírus, demora mais
# Se o AppContainer não abrir: processo separado comum, ainda no Job Object e com as mitigações, mas sem o
# isolamento de arquivos e rede. (O token de baixa integridade, previsto como plano B, não abriu o leitor
# no Windows do CI e foi retirado.)
LEVELS_WINDOWS = ("appcontainer", "process")


class SandboxError(Exception):
    """O leitor isolado recusou o pedido (arquivo inválido, senha errada etc.)."""

    def __init__(self, message: str, kind: str = "error"):
        super().__init__(message)
        self.kind = kind


class SandboxCrashed(SandboxError):
    """O leitor isolado caiu durante o pedido (falha no PDFium, memória esgotada)."""

    def __init__(self, message: str = "O leitor isolado parou durante a leitura deste arquivo."):
        super().__init__(message, "crashed")


class SandboxTimeout(SandboxError):
    """O pedido passou do tempo e o leitor isolado foi encerrado."""

    def __init__(self, message: str = "A leitura deste arquivo passou do tempo e foi interrompida."):
        super().__init__(message, "timeout")


UNSAFE_MESSAGE = "Este arquivo não pôde ser aberto com segurança."
MEMORY_MESSAGE = "Memória insuficiente para ler este arquivo."
TOO_BIG_MESSAGE = "Arquivo grande demais para abrir."
UNAVAILABLE_MESSAGE = "Não foi possível iniciar o leitor isolado."
BAD_ANSWER = "resposta inválida do leitor isolado"


def worker_argv(flag: str = "--sandbox-worker") -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, flag]
    # Desenvolvimento: o Python de verdade, não o python.exe do ambiente virtual (no Windows ele abre o
    # Python de verdade como um segundo processo, e o leitor isolado não pode criar processos).
    exe = getattr(sys, "_base_executable", None) or sys.executable
    if sys.platform == "win32":
        # pythonw.exe (sem console): um programa de console precisa do conhost.exe, um segundo processo que o
        # Job Object do leitor (um processo só) não deixa abrir. O PrumoPDF.exe montado já é sem console.
        w = Path(exe).with_name("pythonw.exe")
        if w.is_file():
            exe = str(w)
    paths = [str(Path(__file__).resolve().parent)] + [p for p in sys.path if p and os.path.isdir(p)]
    code = f"import sys; sys.path[:0] = {paths!r}; import main; sys.exit(main.main())"
    return [exe, "-I", "-c", code, flag]


def read_dirs() -> list[str]:
    """Pastas que o leitor isolado precisa ler: o programa (e, no desenvolvimento, o Python e as bibliotecas)."""
    if getattr(sys, "frozen", False):
        return [str(Path(sys.executable).resolve().parent)]
    import site
    root = Path(__file__).resolve().parent.parent
    dirs = {str(Path(__file__).resolve().parent), sys.base_prefix, sys.prefix}
    # recursos que no pacote ficam ao lado do programa: modelos de idioma, modelo da correção de fotos
    dirs.update(str(root / d) for d in ("tessdata", "tessdata_best", "tessdata_common", "models", "assets"))
    try:
        dirs.update(site.getsitepackages())
    except Exception:  # noqa: BLE001
        pass
    return sorted(d for d in dirs if os.path.isdir(d))


def memory_limit() -> int:
    """Memória máxima de cada leitor: um quarto da memória do computador, entre 1 GB e 4 GB."""
    try:
        import machine
        total = machine.current().total_ram
    except Exception:  # noqa: BLE001
        total = 0
    if not total:
        return 2 * GB
    return int(min(4 * GB, max(1 * GB, total // 4)))


class _PosixProcess:
    """Desenvolvimento fora do Windows: processo comum, só para os mesmos testes rodarem."""

    level = "process"

    def __init__(self, argv):
        import subprocess
        r1, w1 = os.pipe()
        r2, w2 = os.pipe()
        r3, w3 = os.pipe()
        self._p = subprocess.Popen(argv + [str(r1), str(w2), "process"], pass_fds=(r1, w2),
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=w3,
                                   close_fds=True)
        for fd in (r1, w2, w3):
            os.close(fd)
        self.pid = self._p.pid
        self.stdin = open(w1, "wb", buffering=1 << 16)
        self.stdout = open(r2, "rb", buffering=0)
        self.stderr = open(r3, "rb", buffering=0)

    def kill(self):
        try:
            self._p.kill()
        except Exception:  # noqa: BLE001
            pass

    def alive(self):
        return self._p.poll() is None

    def wait(self, timeout_s=None):
        try:
            return self._p.wait(timeout_s)
        except Exception:  # noqa: BLE001
            return None

    def close(self):
        self.kill()
        for f in (self.stdin, self.stdout, self.stderr):
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass
        self.wait(5)


class Worker:
    """Um leitor isolado, iniciado sob demanda e reiniciado depois de uma falha. Um pedido por vez."""

    def __init__(self, name: str, memory: int | None = None):
        self.name = name
        self.memory = memory
        self._lock = threading.RLock()
        self._proc = None
        self._levels = list(LEVELS_WINDOWS) if sys.platform == "win32" else ["process"]
        self.level: str | None = None
        self.start_errors: list[str] = []
        self.starts = 0
        self.crashes = 0
        self._stderr_tail = bytearray()
        self._killed_by_timer = False
        self.last_failure = ""

    # --- processo ---------------------------------------------------------

    def _spawn(self, level: str):
        argv = worker_argv()
        if sys.platform == "win32":
            import winsandbox
            return winsandbox.spawn(argv, self.memory or memory_limit(), level)
        return _PosixProcess(argv)

    def _drain(self, proc):
        def run():
            try:
                while True:
                    chunk = proc.stderr.read(4096)
                    if not chunk:
                        return
                    self._stderr_tail += chunk
                    del self._stderr_tail[:-16384]
            except Exception:  # noqa: BLE001
                return
        threading.Thread(target=run, name=f"sandbox-{self.name}-stderr", daemon=True).start()

    def _start(self):
        _clean_container_temp_once()
        granted = False
        while self._levels:
            level = self._levels[0]
            try:
                proc = self._spawn(level)
            except Exception as exc:  # noqa: BLE001
                self.start_errors.append(f"{level}: {exc!r}")
                if level == "appcontainer" and not granted and _grant_own_folder():
                    granted = True        # tenta de novo, agora com a pasta do programa liberada para leitura
                    continue
                self._levels.pop(0)
                continue
            self._stderr_tail = bytearray()
            self._drain(proc)
            self._proc = proc
            try:
                head, _ = self._roundtrip({"op": "ping"}, [], START_TIMEOUT)
                if head.get("ok") and head.get("level") == proc.level:
                    self.level = proc.level
                    self.starts += 1
                    return
                raise SandboxError(BAD_ANSWER, "protocol")
            except Exception as exc:  # noqa: BLE001
                tail = bytes(self._stderr_tail[-600:]).decode("utf-8", "replace").strip()
                self.start_errors.append(f"{level}: {exc!r} {tail}".strip())
                self._discard()
                if level == "appcontainer" and not granted and _grant_own_folder():
                    granted = True        # tenta de novo, agora com a pasta do programa liberada para leitura
                    continue
                self._levels.pop(0)
        err = SandboxError(UNAVAILABLE_MESSAGE, "unavailable")
        err.detail = " | ".join(self.start_errors[-3:])
        raise err

    def _discard(self):
        proc, self._proc = self._proc, None
        if proc is not None:
            proc.close()

    def stop(self):
        with self._lock:
            self._discard()

    def ensure_started(self) -> str:
        with self._lock:
            if self._proc is None or not self._proc.alive():
                self._discard()
                self._start()
            return self.level

    @property
    def pid(self) -> int | None:
        return self._proc.pid if self._proc is not None else None

    # --- pedidos ----------------------------------------------------------

    def _roundtrip(self, header: dict, blobs, timeout: float, on_progress=None):
        """Envia um pedido e espera a resposta. Avisos de andamento renovam o prazo (operações longas)."""
        proc = self._proc
        self._killed_by_timer = False
        state = {"timer": None}

        def expire():
            self._killed_by_timer = True
            proc.kill()

        def arm():
            if state["timer"] is not None:
                state["timer"].cancel()
            state["timer"] = threading.Timer(timeout, expire)
            state["timer"].daemon = True
            state["timer"].start()
        arm()
        header = dict(header, deadline=timeout)
        try:
            proto.send(proc.stdin, header, blobs)
            while True:
                head, out = proto.recv(proc.stdout, MAX_RESPONSE)
                if set(head) != {"progress"}:
                    return head, out
                arm()
                p = head["progress"]
                if on_progress is not None and isinstance(p, list) and len(p) == 3 \
                        and all(isinstance(x, int) and not isinstance(x, bool) for x in p[:2]) \
                        and isinstance(p[2], (str, type(None))):
                    try:
                        if p[2] is None:
                            on_progress(p[0], p[1])
                        else:
                            on_progress(p[0], p[1], p[2])
                    except Exception:  # noqa: BLE001
                        pass
        except (OSError, EOFError, ValueError, proto.ProtocolError):
            timed_out = self._killed_by_timer
            self._discard()
            time.sleep(0.05)                  # o restante do canal de erros chega
            self.crashes += 1
            self.last_failure = (f"{header.get('op')}: " +
                                 bytes(self._stderr_tail[-3000:]).decode("utf-8", "replace").strip())
            raise SandboxTimeout() if timed_out else SandboxCrashed()
        finally:
            if state["timer"] is not None:
                state["timer"].cancel()

    def call(self, op: str, args: dict | None = None, blobs=(), timeout: float = 60.0, doc: Doc | None = None,
             on_progress=None):
        """Pede `op` ao leitor. Devolve (cabeçalho, blocos). Levanta SandboxError e derivados."""
        header = {"op": op, "args": args or {}}
        if doc is not None and doc.key in _unsafe:
            raise _unsafe[doc.key]()
        with self._lock:
            for attempt in (0, 1):
                if self._proc is None or not self._proc.alive():
                    self._discard()
                    self._start()
                if doc is not None:
                    header["doc"] = doc.key
                try:
                    head, out = self._roundtrip(header, list(blobs), timeout, on_progress)
                    if head.get("need_doc") and doc is not None and attempt == 0:
                        data = doc.data()
                        lh, _ = self._roundtrip({"op": "load", "args": {"key": doc.key}}, [data], timeout)
                except (SandboxCrashed, SandboxTimeout) as exc:
                    if doc is not None:     # o mesmo arquivo não volta a derrubar o leitor nesta sessão
                        _unsafe[doc.key] = type(exc)
                    raise
                if head.get("need_doc") and doc is not None and attempt == 0:
                    if not lh.get("ok"):
                        raise SandboxError(MEMORY_MESSAGE if lh.get("error") == "memory" else BAD_ANSWER,
                                           str(lh.get("error") or "error"))
                    continue
                if not head.get("ok"):
                    kind = str(head.get("error") or "error")
                    if kind == "memory":
                        raise SandboxError(MEMORY_MESSAGE, kind)
                    raise SandboxError(str(head.get("message") or BAD_ANSWER), kind)
                return head, out
        raise SandboxError(BAD_ANSWER, "protocol")


_cleaned = False


def _clean_container_temp_once() -> None:
    """
    Na primeira vez que um leitor abre neste processo, apaga o que sobrou de leitores e OCRs anteriores na pasta
    temporária do AppContainer: se um deles caiu, podia ter deixado uma cópia decifrada de um documento ali.
    A pasta é a mesma para todos os processos do Prumo, então só sai o que é seguro: a pasta de um leitor cujo
    processo já terminou e, nos demais nomes, o que não muda há mais de 6 horas.
    """
    global _cleaned
    if _cleaned or sys.platform != "win32":
        _cleaned = True
        return
    _cleaned = True
    try:
        import shutil

        import winsandbox
        temp = Path(winsandbox.container().temp)
        limit = time.time() - 6 * 3600
        for d in temp.iterdir():
            name = d.name
            if not name.startswith(("prumo-leitor-", "prumo_job_", "tmp")):
                continue
            pid = _leitor_pid(name)
            if pid is not None:
                if _process_alive(pid):
                    continue
            elif _newest_mtime(d) >= limit:
                continue
            shutil.rmtree(d, ignore_errors=True) if d.is_dir() else d.unlink(missing_ok=True)
    except Exception:  # noqa: BLE001
        pass


def _leitor_pid(name: str) -> int | None:
    """O PID no nome "prumo-leitor-<pid>-xxxx" (a pasta de um leitor); None para outros nomes."""
    parts = name.split("-")
    if len(parts) >= 4 and name.startswith("prumo-leitor-") and parts[2].isdigit():
        return int(parts[2])
    return None


def _newest_mtime(path: Path) -> float:
    try:
        newest = path.stat().st_mtime
        if path.is_dir():
            for sub in path.rglob("*"):
                try:
                    newest = max(newest, sub.stat().st_mtime)
                except OSError:
                    pass
        return newest
    except OSError:
        return time.time()          # na dúvida, conta como recente e não apaga


def _process_alive(pid: int) -> bool:
    """Se o processo existe. Na dúvida (sem permissão para consultar), responde que sim."""
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    k32.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
    k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ctypes.get_last_error() != 87         # ERROR_INVALID_PARAMETER: não existe processo com esse PID
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
            return True
        return code.value == 259                     # STILL_ACTIVE
    finally:
        k32.CloseHandle(h)


def _grant_own_folder() -> bool:
    """
    Programa fora de Arquivos de Programas (cópia portátil, pasta de testes): libera a pasta do Prumo para
    leitura pelo AppContainer do leitor. Em Arquivos de Programas a leitura já é liberada pelo Windows.
    Só na versão montada: no desenvolvimento, as pastas do Python são liberadas à parte (tools/sandbox_grant.py).
    """
    if sys.platform != "win32" or not getattr(sys, "frozen", False):
        return False
    try:
        import winsandbox
        for d in read_dirs():
            winsandbox.grant_read(d)
        return True
    except Exception:  # noqa: BLE001
        return False


class Doc:
    """Um documento para o leitor isolado: a chave identifica a versão; os bytes só saem quando ele pede."""

    def __init__(self, source):
        if isinstance(source, (bytes, bytearray, memoryview)):
            self._bytes = bytes(source)
            self.key = "b:" + hashlib.sha256(self._bytes).hexdigest()
            self.path = None
        else:
            p = Path(source)
            st = p.stat()
            self._bytes = None
            self.path = p
            self.key = f"f:{os.path.abspath(p)}|{st.st_size}|{st.st_mtime_ns}"

    def data(self) -> bytes:
        if self._bytes is not None:
            return self._bytes
        size = self.path.stat().st_size
        if size > MAX_DOC:
            raise SandboxError(TOO_BIG_MESSAGE, "too_big")
        import vault
        return vault.read_doc(self.path)          # arquivo do cofre: decifrado na memória, nunca no disco


def as_doc(source) -> Doc:
    return source if isinstance(source, Doc) else Doc(source)


_workers: dict[str, Worker] = {}
_unsafe: dict[str, type] = {}          # documentos que derrubaram o leitor ou passaram do tempo


def is_unsafe(source) -> bool:
    try:
        return as_doc(source).key in _unsafe
    except OSError:
        return False
_workers_lock = threading.Lock()


def worker(name: str = "view") -> Worker:
    with _workers_lock:
        w = _workers.get(name)
        if w is None:
            w = _workers[name] = Worker(name)
        return w


def shutdown() -> None:
    with _workers_lock:
        ws = list(_workers.values())
    for w in ws:
        w.stop()


def prestart(name: str = "view") -> None:
    """Abre o leitor em segundo plano, para o primeiro PDF não esperar o processo subir."""
    def run():
        try:
            worker(name).ensure_started()
        except Exception:  # noqa: BLE001
            pass
    threading.Thread(target=run, name=f"sandbox-{name}-prestart", daemon=True).start()


def status() -> dict:
    out = {}
    for name, w in list(_workers.items()):
        out[name] = {"level": w.level, "starts": w.starts, "crashes": w.crashes, "errors": w.start_errors[-3:],
                     "last_failure": w.last_failure[-3000:]}
    return out


import atexit  # noqa: E402

atexit.register(shutdown)


# --- Pedidos usados pelo app ----------------------------------------------------

def _num(v, lo=None, hi=None, kind=float):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise SandboxError(BAD_ANSWER, "protocol")
    v = kind(v)
    if (lo is not None and v < lo) or (hi is not None and v > hi):
        raise SandboxError(BAD_ANSWER, "protocol")
    return v


def _rect(r):
    if not isinstance(r, list) or len(r) != 4:
        raise SandboxError(BAD_ANSWER, "protocol")
    return tuple(_num(x) for x in r)


def _str(v) -> str:
    if not isinstance(v, str):
        raise SandboxError(BAD_ANSWER, "protocol")
    return v


def render(source, page: int, px_width: int, password: str | None = None, name: str = "view",
           timeout: float = 60.0, full: bool = False):
    """
    Página desenhada: (largura, altura, bytes por linha, pixels BGRx). None se a página não existe.
    `full`: a página inteira (MediaBox), sem o recorte atual.
    """
    head, blobs = worker(name).call("render", {"page": int(page), "px": int(px_width), "password": password,
                                               "full": bool(full)},
                                    timeout=timeout, doc=as_doc(source))
    if head.get("missing"):
        return None
    w, h, stride = (_num(head.get(k), 1, 200_000, int) for k in ("width", "height", "stride"))
    if len(blobs) != 1 or stride < w * 4 or len(blobs[0]) != stride * h:
        raise SandboxError(BAD_ANSWER, "protocol")
    return w, h, stride, blobs[0]


def page_sizes(source, password: str | None = None, name: str = "view") -> list[tuple[float, float]]:
    head, _ = worker(name).call("page_sizes", {"password": password}, doc=as_doc(source))
    sizes = head.get("sizes")
    if not isinstance(sizes, list):
        raise SandboxError(BAD_ANSWER, "protocol")
    out = []
    for s in sizes:
        if not isinstance(s, list) or len(s) != 2:
            raise SandboxError(BAD_ANSWER, "protocol")
        out.append((_num(s[0], 0), _num(s[1], 0)))
    return out


def page_count(source, password: str | None = None, name: str = "batch") -> int:
    head, _ = worker(name).call("page_count", {"password": password}, doc=as_doc(source))
    return _num(head.get("count"), 0, 10_000_000, int)


def page_texts(source, password: str | None = None, name: str = "batch", timeout: float = 300.0) -> list[str]:
    head, _ = worker(name).call("texts", {"password": password}, timeout=timeout, doc=as_doc(source))
    texts = head.get("texts")
    if not isinstance(texts, list):
        raise SandboxError(BAD_ANSWER, "protocol")
    return [_str(t) for t in texts]


def analyze(source, with_text: bool = False, name: str = "batch", timeout: float = 600.0) -> dict:
    head, _ = worker(name).call("analyze", {"with_text": bool(with_text)}, timeout=timeout, doc=as_doc(source))
    info = head.get("info")
    if not isinstance(info, dict):
        raise SandboxError(BAD_ANSWER, "protocol")
    return info


def search(source, query: str, start: int, end: int, password: str | None = None, name: str = "view"):
    """Ocorrências da busca nas páginas [start, end): ([(página, [retângulos])], alguma página tem texto)."""
    head, _ = worker(name).call("search", {"password": password, "query": query, "start": int(start),
                                           "end": int(end)}, doc=as_doc(source))
    hits = []
    for h in head.get("hits") or []:
        if not isinstance(h, list) or len(h) != 2 or not isinstance(h[1], list):
            raise SandboxError(BAD_ANSWER, "protocol")
        hits.append((_num(h[0], 0, None, int), [_rect(r) for r in h[1]]))
    return hits, bool(head.get("any_text"))


def text_page(doc: Doc, page: int, password: str | None = None, name: str = "view"):
    """Texto de uma página com a caixa de cada caractere: (geometria, caixas, texto)."""
    head, _ = worker(name).call("text_page", {"password": password, "page": int(page)}, doc=doc)
    geom = head.get("geom")
    if not isinstance(geom, list) or len(geom) != 8:
        raise SandboxError(BAD_ANSWER, "protocol")
    boxes = [None if b is None else _rect(b) for b in head.get("boxes") or []]
    return [_num(x) for x in geom], boxes, _str(head.get("text", ""))


def text_rects(doc: Doc, page: int, a: int, b: int, password: str | None = None, name: str = "view"):
    head, _ = worker(name).call("text_rects", {"password": password, "page": int(page), "a": int(a), "b": int(b)},
                                doc=doc)
    return [_rect(r) for r in head.get("rects") or []]


def text_range(doc: Doc, page: int, a: int, b: int, password: str | None = None, name: str = "view") -> str:
    head, _ = worker(name).call("text_range", {"password": password, "page": int(page), "a": int(a), "b": int(b)},
                                doc=doc)
    return _str(head.get("text", ""))


def _user_error(message: str):
    from pdfops import UserError
    return UserError(message)


def _error_for(exc: SandboxError):
    """Erro do leitor isolado → a exceção que o código do Prumo já sabe mostrar."""
    known = {"UserError": ("pdfops", "UserError"), "FormError": ("forms", "FormError"),
             "CompressError": ("compress", "CompressError")}
    if exc.kind in known:
        import importlib
        mod, cls = known[exc.kind]
        return getattr(importlib.import_module(mod), cls)(str(exc))
    if exc.kind == "memory":
        return _user_error(MEMORY_MESSAGE)
    if exc.kind == "too_big":
        return _user_error(TOO_BIG_MESSAGE)
    if exc.kind in ("crashed", "timeout"):
        return _user_error(UNSAFE_MESSAGE)
    return exc


def _write_atomic(dest: Path, data) -> None:
    """
    Grava por cima sem perder a marca de "baixado da internet" que o arquivo já tinha. Destino .prumo (cofre):
    o conteúdo é cifrado antes de tocar o disco, com chave de arquivo nova.
    """
    import vault
    import winsys
    dest = Path(dest)
    zone = winsys.read_zone(dest)
    vault.write_doc(dest, bytes(data))
    winsys.write_zone(dest, zone)


def call_isolated(spec, args, kwargs):
    """Roda no leitor isolado uma função marcada com @isolation.isolated (ver isolation.py)."""
    import typed_json
    bound = spec.signature().bind(*args, **kwargs)
    bound.apply_defaults()
    blobs: list[bytes] = []
    send: dict = {}
    dests: dict[str, Path] = {}
    on_progress = None
    for name, value in bound.arguments.items():
        if name in spec.drop:
            continue
        if name == spec.progress:
            on_progress = value
            continue
        if name in spec.inputs or name in spec.inouts:
            multi = isinstance(value, (list, tuple))
            refs = []
            for p in (value if multi else [value]):
                refs.append({"$in": len(blobs), "name": Path(p).name})
                blobs.append(Doc(Path(p)).data())
            send[name] = refs if multi else refs[0]
            if name in spec.inouts:
                if multi:
                    raise TypeError("arquivo de entrada e saída tem de ser um só")
                dests[name] = Path(value)
        elif name in spec.outputs:
            if isinstance(value, (list, tuple)):
                send[name] = {"$out": name, "names": [Path(v).name for v in value]}
                for i, v in enumerate(value):
                    dests[f"{name}:{i}"] = Path(v)
            else:
                send[name] = {"$out": name, "name": Path(value).name}
                dests[name] = Path(value)
        else:
            send[name] = typed_json.dump(value)
    try:
        head, out = worker(spec.worker).call("call", {"fn": spec.name, "args": send}, blobs, timeout=spec.timeout,
                                             on_progress=on_progress)
    except SandboxError as exc:
        raise _error_for(exc) from None
    files = head.get("files") or {}
    if not isinstance(files, dict):
        raise SandboxError(BAD_ANSWER, "protocol")
    for name, idx in files.items():
        if name not in dests or not isinstance(idx, int) or isinstance(idx, bool) or not 0 <= idx < len(out):
            raise SandboxError(BAD_ANSWER, "protocol")
    for name, idx in files.items():
        _write_atomic(dests[name], out[idx])
    try:
        return typed_json.load(head.get("result"), spec.hints().get("return", object))
    except typed_json.TypeMismatch:
        raise SandboxError(BAD_ANSWER, "protocol") from None


def probe(paths_to_read: list[str], dir_to_write: str, host: str = "1.1.1.1", port: int = 443,
          name: str = "probe") -> dict:
    """Testes: o leitor tenta ler arquivos do usuário, gravar na pasta dele, usar a rede e criar um processo."""
    head, _ = worker(name).call("probe", {"read": list(paths_to_read), "write_dir": dir_to_write,
                                          "host": host, "port": int(port)}, timeout=60)
    head.pop("ok", None)
    return head


def wait_until(pred, timeout: float = 10.0) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()
