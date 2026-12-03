"""Execução do OCR em processo separado (usado pela biblioteca e pela tela antiga de OCR)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, Signal


def worker_command() -> tuple[str, list[str]]:
    """Como iniciar o processo de OCR: o próprio .exe, ou o Python em desenvolvimento."""
    if getattr(sys, "frozen", False):
        return sys.executable, ["--ocr-worker"]
    return sys.executable, [str(Path(__file__).with_name("main.py")), "--ocr-worker"]


def kill_tree(proc: QProcess):
    pid = proc.processId()
    if sys.platform == "win32" and pid:
        import winsys
        subprocess.run([winsys.system_exe("taskkill.exe"), "/PID", str(pid), "/T", "/F"],
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    proc.kill()


# Pastas e arquivos temporários do Prumo que podem ter conteúdo de PDFs (cópias para desfazer, OCR, conversão).
STALE_PREFIXES = ("prumo_ocr_", "prumo_job_", "prumo_desfazer_", "prumo_src_", "prumo_conv_", "prumo_docx_",
                  "prumo_lo_", "prumo_restore_", "prumo_saida_")


def clean_stale_temp():
    """Remove o que sobrou de execuções interrompidas (mais de 6 horas), para não ficar cópia de PDF esquecida."""
    tmp = Path(tempfile.gettempdir())
    limit = time.time() - 6 * 3600
    for prefix in STALE_PREFIXES:
        for d in tmp.glob(prefix + "*"):
            try:
                if d.stat().st_mtime >= limit:
                    continue
                if d.is_dir():
                    shutil.rmtree(d, ignore_errors=True)
                else:
                    d.unlink()
            except OSError:
                pass


OCR_MAX_PROCESSES = 64        # o processo do OCR, os Tesseract em paralelo e folga


class SandboxedOcr:
    """
    OCR no AppContainer (Windows, 1.18.0): o processo do OCR e os Tesseract que ele abre ficam presos no
    mesmo AppContainer e no mesmo Job Object do leitor isolado, sem acesso aos arquivos do usuário nem à rede.
    O PDF é copiado para a pasta do próprio contêiner; o resultado volta para o caminho pedido no fim.
    Sem Qt, para a autoconferência do .exe também usar.
    """

    def __init__(self, job: dict):
        import secrets

        import sandbox
        import winsandbox
        self.real_output = Path(job["output"])
        self.save_txt = bool(job.get("save_txt"))
        base = Path(winsandbox.container().temp)
        # os.mkdir sem 0o700: a pasta herda o acesso da pasta do contêiner (usuário + contêiner).
        self.dir = base / f"prumo_job_{secrets.token_hex(6)}"
        os.makedirs(self.dir)
        import vault
        src = Path(job["input"])
        self.staged_in = self.dir / "entrada.pdf"
        self.staged_in.write_bytes(vault.read_doc(src))   # do cofre: decifrado só na pasta do contêiner
        self.staged_out = self.dir / "saida.pdf"
        self.status = self.dir / "status.jsonl"
        self.status.touch()
        staged = dict(job, input=str(self.staged_in), output=str(self.staged_out), status_file=str(self.status))
        job_file = self.dir / "job.json"
        job_file.write_text(json.dumps(staged, ensure_ascii=False), encoding="utf-8")
        self._pos = 0
        self._buffer = ""
        self.proc = winsandbox.spawn(sandbox.worker_argv("--ocr-worker") + [str(job_file)],
                                     sandbox.memory_limit(), "appcontainer", max_processes=OCR_MAX_PROCESSES)
        self.level = "appcontainer"

    def events(self) -> list[dict]:
        try:
            with open(self.status, "r", encoding="utf-8") as f:
                f.seek(self._pos)
                chunk = f.read()
                self._pos = f.tell()
        except OSError:
            return []
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split("\n")
        out = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except json.JSONDecodeError:
                continue
            if not isinstance(ev, dict):
                continue
            # Os caminhos da pasta do contêiner viram os caminhos de verdade.
            if ev.get("output"):
                ev["output"] = str(self.real_output)
            if ev.get("txt"):
                ev["txt"] = str(self.real_output.with_suffix(".txt"))
            out.append(ev)
        return out

    def running(self) -> bool:
        return self.proc.alive()

    def finish(self) -> int:
        """Depois que o processo terminou: traz o resultado e apaga a pasta. Devolve o código de saída."""
        import sandbox
        code = self.proc.wait(5)
        code = 1 if code is None else code
        try:
            if code == 0 and self.staged_out.exists():
                self.real_output.parent.mkdir(parents=True, exist_ok=True)
                sandbox._write_atomic(self.real_output, self.staged_out.read_bytes())
            txt = self.staged_out.with_suffix(".txt")
            if code == 0 and self.save_txt and txt.exists():
                sandbox._write_atomic(self.real_output.with_suffix(".txt"), txt.read_bytes())
        finally:
            self.cleanup()
        return code

    def cancel(self) -> None:
        self.proc.kill()

    def cleanup(self) -> None:
        self.proc.close()
        shutil.rmtree(self.dir, ignore_errors=True)


def run_sandboxed_ocr(job: dict, timeout: float = 600.0) -> tuple[int, list[dict]]:
    """OCR isolado sem Qt (autoconferência): roda até o fim e devolve (código, eventos)."""
    r = SandboxedOcr(job)
    events = []
    end = time.monotonic() + timeout
    while r.running() and time.monotonic() < end:
        time.sleep(0.2)
        events += r.events()
    if r.running():
        r.cancel()
    events += r.events()
    code = r.finish()
    return code, events


class OcrRunner(QObject):
    """Executa um arquivo no processo separado e repassa os eventos."""

    event = Signal(dict)
    finished = Signal(int)

    def __init__(self, job: dict, parent=None):
        super().__init__(parent)
        self.sandboxed = None
        self.level = "process"
        self.timer = QTimer(self)
        self.timer.setInterval(200)
        if sys.platform == "win32":
            try:   # o OCR no AppContainer; se o Windows não deixar, segue como antes (processo separado)
                self.sandboxed = SandboxedOcr(job)
                self.level = "appcontainer"
                self.timer.timeout.connect(self._poll_sandboxed)
                return
            except Exception as exc:  # noqa: BLE001
                self.sandbox_error = repr(exc)
        self.dir = Path(tempfile.mkdtemp(prefix="prumo_job_"))
        self.status = self.dir / "status.jsonl"
        self.status.touch()
        self.real_output = None
        import vault
        if vault.is_sealed(job["input"]) or str(job["output"]).lower().endswith(vault.EXT):
            # Cofre sem AppContainer: o OCR (que não tem a chave) trabalha numa cópia na pasta temporária.
            staged_in = self.dir / "entrada.pdf"
            staged_in.write_bytes(vault.read_doc(job["input"]))
            self.real_output, self.save_txt = Path(job["output"]), bool(job.get("save_txt"))
            job = dict(job, input=str(staged_in), output=str(self.dir / "saida.pdf"))
        job = dict(job, status_file=str(self.status))
        job_file = self.dir / "job.json"
        job_file.write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        self._pos = 0
        self._buffer = ""
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyRead.connect(lambda: self.proc.readAll())  # descarta a saída de texto
        self.proc.finished.connect(self._on_finished)
        prog, args = worker_command()
        self.proc.setProgram(prog)
        self.proc.setArguments(args + [str(job_file)])
        self.timer.timeout.connect(self._poll)

    def start(self):
        if self.sandboxed is None:
            self.proc.start()
        self.timer.start()

    def cancel(self):
        self.timer.stop()
        if self.sandboxed is not None:
            self.sandboxed.cancel()
            self.finished.emit(self.sandboxed.finish() or 1)
            return
        if self.proc.state() != QProcess.NotRunning:
            kill_tree(self.proc)

    def _poll_sandboxed(self):
        r = self.sandboxed
        for ev in r.events():
            self.event.emit(ev)
        if not r.running():
            self.timer.stop()
            for ev in r.events():
                self.event.emit(ev)
            self.finished.emit(r.finish())

    def _poll(self):
        try:
            with open(self.status, "r", encoding="utf-8") as f:
                f.seek(self._pos)
                chunk = f.read()
                self._pos = f.tell()
        except OSError:
            return
        if not chunk:
            return
        self._buffer += chunk
        *lines, self._buffer = self._buffer.split("\n")
        for line in lines:
            line = line.strip()
            if line:
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(ev, dict) and self.real_output is not None and ev.get("output"):
                    ev["output"] = str(self.real_output)
                self.event.emit(ev)

    def _on_finished(self, code, _status):
        self._poll()
        self.timer.stop()
        if self.real_output is not None and code == 0:
            import sandbox
            out = self.dir / "saida.pdf"
            try:
                if out.exists():
                    sandbox._write_atomic(self.real_output, out.read_bytes())
                txt = out.with_suffix(".txt")
                if self.save_txt and txt.exists():
                    shutil.copyfile(txt, self.real_output.with_suffix(".txt"))
            except Exception:  # noqa: BLE001
                code = 1
        self.finished.emit(code)
        shutil.rmtree(self.dir, ignore_errors=True)
