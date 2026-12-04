"""Prumo PDF - ponto de entrada.

    PrumoPDF.exe                  abre a biblioteca (visual igual ao do iPhone)
    PrumoPDF.exe a.pdf b.pdf      abre a biblioteca e importa os PDFs
    PrumoPDF.exe --classico       abre a tela antiga (OCR em lote, combinar, extrair)
    PrumoPDF.exe --ocr-worker J   uso interno: processo de OCR (sem janela)
    PrumoPDF.exe --sandbox-worker uso interno: leitor isolado (lê PDFs e imagens sem acesso aos arquivos)
"""

from __future__ import annotations

import os
import sys

# Garante que os módulos do app sejam encontrados também em desenvolvimento.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))


def run_worker(job_file: str, extra: list[str] | None = None) -> int:
    import winsys
    job_file = os.path.abspath(job_file)
    if extra and extra[-1] == "appcontainer":
        import sandbox_worker   # OCR isolado: pastas temporárias acessíveis dentro do AppContainer
        sandbox_worker.fix_private_dirs()
    winsys.use_safe_cwd()      # o tesseract.exe é procurado também na pasta atual
    import isolation
    isolation.LOCAL = True     # o processo de OCR já roda separado da janela e lê o PDF ele mesmo
    import ocr_worker  # não importa Qt: o processo de OCR fica leve
    return ocr_worker.main(job_file)


def run_classic(files: list[str]) -> int:
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import (QApplication, QButtonGroup, QFrame, QHBoxLayout, QLabel,
                                   QMainWindow, QMessageBox, QPushButton, QStackedWidget,
                                   QVBoxLayout, QWidget)

    import core
    from ui_common import C, app_icon, build_style, icon, settings

    if sys.platform == "win32":
        _set_app_id()

    app = QApplication(sys.argv)
    app.setApplicationName(core.APP_NAME)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(build_style())

    from page_extract import ExtractPage
    from page_merge import MergePage
    from page_ocr import OcrPage

    class Window(QMainWindow):
        def __init__(self):
            super().__init__()
            self.setWindowTitle(core.APP_NAME)
            self.setMinimumSize(980, 640)
            central = QWidget()
            lay = QHBoxLayout(central)
            lay.setContentsMargins(0, 0, 0, 0)
            lay.setSpacing(0)

            side = QFrame()
            side.setObjectName("sidebar")
            side.setFixedWidth(258)
            sl = QVBoxLayout(side)
            sl.setContentsMargins(14, 20, 14, 16)
            sl.setSpacing(4)
            brand_row = QHBoxLayout()
            logo = QLabel()
            logo.setPixmap(app_icon().pixmap(30, 30))
            brand_row.addWidget(logo)
            brand_col = QVBoxLayout()
            brand_col.setSpacing(0)
            b = QLabel(core.APP_NAME)
            b.setObjectName("brand")
            bs = QLabel("OCR · combinar · extrair")
            bs.setObjectName("brandSub")
            brand_col.addWidget(b)
            brand_col.addWidget(bs)
            brand_row.addLayout(brand_col, 1)
            sl.addLayout(brand_row)
            sl.addSpacing(22)

            self.stack = QStackedWidget()
            self.stack.setObjectName("content")
            self.ocr = OcrPage()
            self.merge = MergePage()
            self.extract = ExtractPage()
            self.group = QButtonGroup(self)
            for idx, (name, text, page) in enumerate((
                    ("ocr", "Reconhecer texto (OCR)", self.ocr),
                    ("merge", "Combinar PDFs", self.merge),
                    ("extract", "Extrair páginas", self.extract))):
                btn = QPushButton("  " + text)
                btn.setObjectName("navButton")
                btn.setIcon(icon(name, "#C9D1E0", 18))
                btn.setCheckable(True)
                btn.setCursor(Qt.PointingHandCursor)
                btn.clicked.connect(lambda _c=False, i=idx: self.stack.setCurrentIndex(i))
                self.group.addButton(btn, idx)
                sl.addWidget(btn)
                self.stack.addWidget(page)
            sl.addStretch(1)

            tess = core.find_tesseract()
            has_por = core.tessdata_dir() is not None
            if tess and has_por:
                status, color = "● Motor de OCR pronto", C["ok"]
            elif tess:
                status, color = "● Modelo de português ausente", "#E8A13A"
            else:
                status, color = "● Tesseract não encontrado", "#E5675A"
            st = QLabel(status)
            st.setObjectName("engineStatus")
            st.setStyleSheet(f"color: {color};")
            st.setToolTip(str(tess) if tess else "Reinstale o Prumo PDF para instalar o Tesseract.")
            ver = QLabel(f"Versão {core.APP_VERSION} · tudo roda neste computador")
            ver.setObjectName("engineStatus")
            ver.setWordWrap(True)
            sl.addWidget(st)
            sl.addWidget(ver)

            lay.addWidget(side)
            lay.addWidget(self.stack, 1)
            self.setCentralWidget(central)
            self.ocr.busy_changed.connect(self._busy)

            s = settings()
            geo = s.value("geometry")
            if geo is not None:
                self.restoreGeometry(geo)
            else:
                self.resize(1180, 760)
            start = int(s.value("last_page", 0))
            self.group.button(start).setChecked(True)
            self.stack.setCurrentIndex(start)

        def _busy(self, busy: bool):
            self.group.button(0).setText("  Reconhecer texto (OCR)" + ("  ⏳" if busy else ""))

        def closeEvent(self, e):
            if self.ocr.is_busy():
                r = QMessageBox.question(self, "OCR em andamento",
                                         "Há um OCR em andamento. Deseja cancelar e fechar?")
                if r != QMessageBox.Yes:
                    e.ignore()
                    return
            self.ocr.shutdown()
            self.merge.shutdown()
            self.extract.shutdown()
            s = settings()
            s.setValue("geometry", self.saveGeometry())
            s.setValue("last_page", self.stack.currentIndex())
            e.accept()

    w = Window()
    pdfs = [f for f in files if f.lower().endswith(".pdf") and os.path.isfile(f)]
    if pdfs:
        w.group.button(0).setChecked(True)
        w.stack.setCurrentIndex(0)
        w.ocr.add_files(pdfs)
    w.show()
    return app.exec()


def _set_app_id() -> None:
    """
    Ícone próprio na barra de tarefas. No pacote da Store o Windows já dá ao processo a identidade do pacote
    (família!PrumoPDF); trocar por outra quebra o fixar na barra e no Iniciar.
    """
    try:
        import default_app
        if default_app.is_packaged():
            return
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Prumo.PrumoPDF")
    except Exception:  # noqa: BLE001
        pass


def _app_setup():
    from PySide6.QtWidgets import QApplication

    import core
    from ios_theme import T, app_icon

    if sys.platform == "win32":
        _set_app_id()
    app = QApplication.instance() or QApplication(sys.argv)
    app.setApplicationName(core.APP_NAME)
    app.setWindowIcon(app_icon())
    app.setStyle("Fusion")
    return app, T


def _server_name() -> str:
    """
    Nome do canal local. No Windows leva o SID do usuário: o nome de usuário pode variar (maiúsculas, conta
    da Microsoft) e o canal de outro usuário do mesmo computador fica com outro nome.
    """
    import winsec
    sid = winsec.current_user_sid()
    if sid:
        return f"PrumoPDF-{sid}"
    import getpass
    try:
        user = getpass.getuser()
    except Exception:
        user = "usuario"
    return f"PrumoPDF-{user}"


# Mensagem do canal: no máximo 64 KB e 500 caminhos. O Windows abre um processo por arquivo selecionado;
# mesmo uma seleção grande cabe folgada.
MAX_MESSAGE = 64 * 1024
MAX_PATHS = 500


def clean_message(msg) -> dict[str, list[str]]:
    """Só listas de caminhos absolutos em texto; qualquer outra coisa recebida pelo canal é descartada."""
    out: dict[str, list[str]] = {"open": [], "convert": []}
    if not isinstance(msg, dict):
        return out
    for key in out:
        items = msg.get(key)
        if not isinstance(items, list):
            continue
        for p in items:
            if isinstance(p, str) and 0 < len(p) <= 32767 and "\0" not in p and os.path.isabs(p):
                out[key].append(p)
            if len(out["open"]) + len(out["convert"]) >= MAX_PATHS:
                return out
    return out


_MUTEX = None


def _is_primary() -> bool:
    """No Windows, só o primeiro processo do usuário consegue o marcador; os outros entregam os arquivos a ele."""
    global _MUTEX
    if sys.platform != "win32":
        return True
    try:
        import ctypes
        _MUTEX = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\" + _server_name())
        return ctypes.windll.kernel32.GetLastError() != 183   # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def _send_to_running(message: dict) -> bool:
    """
    Se o Prumo já está aberto, entrega os arquivos para ele (uma janela só) e devolve True.
    Espera a confirmação ("ok") da janela aberta antes de desconectar, para nada se perder.
    """
    import json

    from PySide6.QtNetwork import QLocalSocket

    import winsec
    sock = QLocalSocket()
    sock.connectToServer(_server_name())
    if not sock.waitForConnected(400):
        return False
    if not winsec.trusted_peer(int(sock.socketDescriptor()), peer_is_server=True):
        # Outro programa (ou outro usuário) criou um canal com este nome: os caminhos não são entregues a ele.
        sock.abort()
        return False
    sock.write(json.dumps(message).encode("utf-8") + b"\n")   # a quebra de linha marca o fim da mensagem
    sock.flush()
    written = sock.waitForBytesWritten(2000) or sock.bytesToWrite() == 0
    reply = bytearray()
    for _ in range(8):                                       # espera a confirmação por até ~1,6 s
        if sock.waitForReadyRead(200):
            reply.extend(bytes(sock.readAll()))
            if b"\n" in reply:
                break
        elif sock.state() != QLocalSocket.ConnectedState:
            break
    sock.disconnectFromServer()
    if sock.state() != QLocalSocket.UnconnectedState:
        sock.waitForDisconnected(500)
    return reply.strip() == b"ok" or written


def start_instance_server(window, delay_ms: int = 700):
    """
    Recebe os arquivos abertos depois (Abrir com, botão direito > Converter em PDF). O Windows abre
    um processo por arquivo selecionado: os que chegam juntos são tratados de uma vez.
    """
    import json

    from PySide6.QtCore import QTimer
    from PySide6.QtNetwork import QLocalServer

    import winsec
    server = QLocalServer(window)
    server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)   # só o mesmo usuário se conecta
    if not server.listen(_server_name()) and sys.platform != "win32":
        # Fora do Windows, o canal é um arquivo que pode ter sobrado de um processo encerrado. No Windows,
        # o Prumo nunca apaga um canal de outro processo: sem o canal, só a janela única deixa de funcionar.
        QLocalServer.removeServer(_server_name())
        server.listen(_server_name())
    pending = {"open": [], "convert": []}
    timer = QTimer(window)
    timer.setSingleShot(True)
    timer.setInterval(delay_ms)

    def flush():
        o, c = pending["open"][:], pending["convert"][:]
        pending["open"].clear()
        pending["convert"].clear()
        if o or c:
            window.handle_external(o, c)
        else:
            window.showNormal()
            window.raise_()
            window.activateWindow()
    timer.timeout.connect(flush)

    def on_connection():
        import time
        while server.hasPendingConnections():
            conn = server.nextPendingConnection()
            if not winsec.trusted_peer(int(conn.socketDescriptor()), peer_is_server=False):
                conn.abort()                              # não é o PrumoPDF.exe deste usuário
                conn.deleteLater()
                continue
            buf = bytearray(bytes(conn.readAll()))
            # A mensagem é pequena e chega logo depois da conexão: espera por ela (no máximo 2 s)
            # em vez de depender do aviso de "dados chegaram", que no Windows pode se perder.
            end = time.monotonic() + 2.0
            while not buf.endswith(b"\n") and time.monotonic() < end and len(buf) <= MAX_MESSAGE:
                if conn.waitForReadyRead(100):
                    buf.extend(bytes(conn.readAll()))
            if len(buf) > MAX_MESSAGE:
                conn.abort()
                conn.deleteLater()
                continue
            try:
                msg = clean_message(json.loads(bytes(buf).decode("utf-8").strip() or "{}"))
            except ValueError:
                msg = clean_message(None)
            if buf.endswith(b"\n"):
                conn.write(b"ok\n")                       # confirma: o outro processo já pode sair
                conn.flush()
                conn.waitForBytesWritten(1000)
            conn.disconnected.connect(conn.deleteLater)
            pending["open"].extend(msg.get("open", []))
            pending["convert"].extend(msg.get("convert", []))
            timer.start()
    server.newConnection.connect(on_connection)
    return server


def run_gui(files: list[str]) -> int:
    import time as _time
    _t0 = _time.perf_counter()
    _marks: list[tuple[str, float]] = []

    def mark(name: str) -> None:
        _marks.append((name, _time.perf_counter() - _t0))

    from PySide6.QtCore import QSettings

    convert_mode = "--convert" in files
    paths = [os.path.abspath(f) for f in files if not f.startswith("--")]
    message = {"open": [] if convert_mode else paths, "convert": paths if convert_mode else []}
    import winsys
    winsys.use_safe_cwd()      # caminhos já completos: a pasta atual deixa de ser a de onde o PDF veio
    app, T = _app_setup()
    mark("qt+tema")
    if _send_to_running(message):
        return 0
    if not _is_primary():
        # Outro processo do Prumo acabou de abrir (vários arquivos ao mesmo tempo): espera a janela dele.
        import time
        for _ in range(30):
            time.sleep(0.2)
            if _send_to_running(message):
                return 0
    from app_window import MainWindow
    from ocr_runner import clean_stale_temp
    mark("importa janela")

    clean_stale_temp()
    mark("limpa temporarios")
    settings = QSettings("Prumo", "PrumoPDF")
    T.setup(str(settings.value("appearance", "system")))
    import i18n
    i18n.set_language(str(settings.value("ui_language", "auto")))
    i18n.install_hooks()
    i18n.install_qt_translator(app)
    mark("idioma")
    import vault_ui
    if not vault_ui.startup_unlock(settings):     # biblioteca com cofre: a senha vem antes de tudo
        return 0
    w = MainWindow(settings)
    mark("cria janela")
    w.show()
    from PySide6.QtCore import QTimer as _OfferTimer
    _OfferTimer.singleShot(1500, lambda: vault_ui.maybe_offer(w))
    import sandbox
    sandbox.prestart("view")      # o leitor isolado sobe em segundo plano, antes do primeiro PDF aberto
    w._instance_server = start_instance_server(w)
    if os.environ.get("PRUMO_BENCH"):
        # Medida de abertura (usada no CI): desenha a janela uma vez, grava os tempos e sai.
        from PySide6.QtCore import QTimer as _BenchTimer

        def _bench_done():
            app.processEvents()
            mark("primeira pintura")
            prev = 0.0
            lines = []
            for name, t in _marks:
                lines.append(f"{name}: {t - prev:.3f}s (acumulado {t:.3f}s)")
                prev = t
            with open(os.environ["PRUMO_BENCH"], "a", encoding="utf-8") as fh:
                fh.write(" | ".join(lines) + "\n")
            os._exit(0)
        _BenchTimer.singleShot(0, _bench_done)
        return app.exec()
    if message["open"] or message["convert"]:
        from PySide6.QtCore import QTimer
        QTimer.singleShot(300, lambda: w.handle_external(message["open"], message["convert"]))
    if not (message["open"] or message["convert"]):
        from PySide6.QtCore import QTimer as _QTimer
        _QTimer.singleShot(3000, w.offer_default_pdf)
    _OfferTimer.singleShot(2200, w.warn_old_install)
    return app.exec()


def run_demo(args: list[str]) -> int:
    """Abre a biblioteca de demonstração numa tela e, com --shot, salva a imagem da janela e fecha."""
    import tempfile
    from pathlib import Path

    from PySide6.QtCore import QSettings, QTimer

    def arg(name, default=None):
        return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default

    app, T = _app_setup()
    import demo
    from app_window import MainWindow

    root = Path(arg("--demo"))
    if "--keep" not in args or not root.exists():
        demo.seed(root)
    ini = Path(tempfile.gettempdir()) / "prumo_demo_settings.ini"
    ini.unlink(missing_ok=True)
    settings = QSettings(str(ini), QSettings.IniFormat)
    T.setup("dark" if "--dark" in args else "light")
    import i18n
    i18n.set_language(arg("--lang", "pt"))
    i18n.install_hooks()
    i18n.install_qt_translator(app)
    from library import Library

    w = MainWindow(settings, Library(root, local_dir=root.parent / (root.name + "_local")))
    width, height = (int(x) for x in arg("--size", "1100x780").split("x"))
    w.resize(width, height)
    w.show()
    demo.apply_screen(w, arg("--screen", "home"))
    shot = arg("--shot")
    if shot:
        delay = int(arg("--wait", "1500"))

        def grab():
            w.grab().save(shot)
            os._exit(0)   # sai mesmo com um diálogo aberto
        QTimer.singleShot(delay, grab)
    return app.exec()


# Argon2id(senha "senha de conferencia", sal "prumo-conferencia", 2 passagens, 8 MiB, 1 faixa), conferido com a
# implementação de referência (argon2-cffi) em 2026-12-04: o OpenSSL do pacote tem de dar o mesmo resultado.
ARGON2_REFERENCE = "942165c806f6d356e31b1240ab8fa5074b952e600ea8429cc7b89dc1912aa138"


def vault_check() -> dict:
    """
    Autoconferência do cofre na versão montada: o Argon2id do pacote confere com o valor de referência, e um cofre
    criado com os parâmetros reais cifra, reabre com a senha e recusa um arquivo alterado.
    """
    import shutil
    import tempfile
    import time
    from pathlib import Path
    out: dict = {"ok": False}
    work = Path(tempfile.mkdtemp(prefix="prumo-conferencia-cofre-"))
    try:
        import vault
        ref = vault.argon2id("senha de conferencia", b"prumo-conferencia", 8192, 2, 1).hex()
        out["argon2_reference"] = ref == ARGON2_REFERENCE
        t0 = time.perf_counter()
        v, code = vault.Vault.create(work, "senha de conferencia do cofre")
        out["create_s"] = round(time.perf_counter() - t0, 2)
        data = os.urandom(3 * 1024 * 1024 + 123)
        blob = v.seal(data, {"name": "conferencia.pdf"})
        v.lock()
        again = vault.Vault.load(work / vault.KEYFILE_NAME)
        t0 = time.perf_counter()
        out["unlock"] = again.unlock_password("senha de conferencia do cofre")
        out["unlock_s"] = round(time.perf_counter() - t0, 2)
        out["roundtrip"] = again.open(blob) == data
        bad = bytearray(blob)
        bad[-40] ^= 1
        try:
            again.open(bytes(bad))
            out["tamper_refused"] = False
        except vault.VaultError:
            out["tamper_refused"] = True
        third = vault.Vault.load(work / vault.KEYFILE_NAME)
        out["recovery"] = third.unlock_recovery(code)
        out["ok"] = all(out[k] is True for k in ("argon2_reference", "unlock", "roundtrip", "tamper_refused", "recovery"))
    except Exception as exc:  # noqa: BLE001
        out["error"] = repr(exc)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return out


def sandbox_check() -> dict:
    """
    Autoconferência do leitor isolado: abre o leitor, desenha uma página e confere que, lá dentro, não dá
    para ler um arquivo do usuário, gravar na pasta dele, usar a rede nem criar um processo.
    No Windows, a versão montada exige o AppContainer.
    """
    import tempfile
    from pathlib import Path

    import pypdfium2 as pdfium

    import sandbox
    out: dict = {}
    try:
        out["level"] = sandbox.worker("probe").ensure_started()
        doc = pdfium.PdfDocument.new()
        doc.new_page(200, 300)
        import io
        buf = io.BytesIO()
        doc.save(buf)
        doc.close()
        r = sandbox.render(buf.getvalue(), 0, 100, name="probe")
        out["render"] = list(r[:3]) if r else None
        secret = Path(tempfile.mkdtemp(prefix="prumo-conferencia-")) / "segredo.txt"
        secret.write_text("conferência do isolamento", encoding="utf-8")
        probe = sandbox.probe([str(secret)], str(Path.home()))
        out["probe"] = probe
        secret.unlink()
        secret.parent.rmdir()
        blocked = all(v != "ok" for v in probe["read"].values()) and all(
            probe.get(k) != "ok" for k in ("write", "list", "network", "process"))
        required = sys.platform == "win32" and getattr(sys, "frozen", False)
        out["isolated"] = blocked and probe.get("appcontainer") is True
        out["ok"] = bool(out["render"]) and (out["isolated"] or not required)
        import core
        if sys.platform == "win32" and core.find_tesseract():
            out["ocr"] = ocr_check()
            out["ok"] = out["ok"] and out["ocr"].get("ok", False)
    except Exception as exc:  # noqa: BLE001
        out["ok"] = False
        out["error"] = repr(exc)
    out["status"] = sandbox.status()
    return out


def ocr_check() -> dict:
    """OCR de uma página escaneada de teste dentro do AppContainer, com o Tesseract do pacote."""
    import io
    import shutil
    import tempfile
    from pathlib import Path

    import img2pdf
    from PIL import Image, ImageDraw, ImageFont

    import ocr_runner
    work = Path(tempfile.mkdtemp(prefix="prumo-conferencia-ocr-"))
    try:
        img = Image.new("L", (1240, 600), 255)
        draw = ImageDraw.Draw(img)
        try:
            font = ImageFont.truetype("arial.ttf", 64)
        except OSError:
            font = ImageFont.load_default()
        draw.text((80, 200), "Conferencia do OCR isolado", fill=0, font=font)
        buf = io.BytesIO()
        img.save(buf, "PNG")
        src = work / "escaneado.pdf"
        src.write_bytes(img2pdf.convert([buf.getvalue()]))
        job = {"input": str(src), "output": str(work / "saida.pdf"), "language": "por", "max_precision": False,
               "jobs": 1, "deskew": False, "allow_signed": False, "save_txt": False}
        code, events = ocr_runner.run_sandboxed_ocr(job, timeout=300)
        done = [e for e in events if e.get("type") == "done"]
        errors = [e.get("message") for e in events if e.get("type") == "error"]
        return {"code": code, "done": done[-1].get("status") if done else None, "errors": errors,
                "output": (work / "saida.pdf").exists(),
                "ok": code == 0 and bool(done) and (work / "saida.pdf").exists()}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": repr(exc)}
    finally:
        shutil.rmtree(work, ignore_errors=True)


def self_test(report_file: str) -> int:
    """Conferência do pacote, usada pelo script de build: grava um JSON com o resultado."""
    import json
    result = {}
    try:
        import core
        import ocrmypdf
        import ocr_plugin  # noqa: F401
        import pikepdf, pypdf, pypdfium2  # noqa: F401
        from PySide6 import QtSvg, QtWidgets  # noqa: F401
        result["ocrmypdf"] = ocrmypdf.__version__
        result["tessdata"] = str(core.tessdata_dir()) if core.tessdata_dir() else None
        result["tessdata_best"] = str(core.tessdata_dir(True)) if core.tessdata_dir(True) else None
        result["tesseract"] = str(core.find_tesseract()) if core.find_tesseract() else None
        import convert  # noqa: F401
        import fpdf, img2pdf, mammoth  # noqa: F401, E401
        from PySide6 import QtNetwork  # noqa: F401
        try:
            import pillow_heif  # noqa: F401
            result["heic"] = True
        except Exception as exc:  # noqa: BLE001
            result["heic"] = repr(exc)
        from ios_theme import _icon_file
        result["icon"] = str(_icon_file()) if _icon_file() else None
        import dewarp
        result["dewarp"] = dewarp.available()
        result["version"] = core.APP_VERSION
        import machine
        m = machine.current()
        result["machine"] = m.describe()
        import i18n
        i18n.set_language("de")
        from PySide6.QtWidgets import QApplication
        _qa = QApplication.instance() or QApplication([])
        result["qt_translations"] = i18n.install_qt_translator(_qa)
        result["locales"] = {c: len(i18n.load_catalog(c)) for c in i18n.CODES[1:]}
        i18n.set_language("pt")
        result["ocr_jobs"] = machine.ocr_jobs(False, m)
        import hardening
        hard = hardening.status()
        result["hardening"] = hard
        # Na versão montada, as duas proteções do processo têm de ter sido aplicadas (Windows 10 ou mais novo).
        hard_ok = not hard.get("release") or (hard.get("dll_search_restricted") is True
                                              and hard.get("image_load_policy") is True)
        result["sandbox"] = sandbox_check()
        result["vault"] = vault_check()
        import default_app
        result["packaged"] = default_app.is_packaged()
        # Ajustes gravados antes pela versão do instalador (HKCU\Software\Prumo\PrumoPDF) têm de continuar
        # visíveis no pacote da Store: o CI grava este valor antes de abrir o pacote.
        from PySide6.QtCore import QSettings
        result["settings_probe"] = QSettings("Prumo", "PrumoPDF").value("ci_settings_probe")
        result["ok"] = (bool(result["tessdata"]) and bool(result["icon"]) and result["heic"] is True and result["dewarp"]
                        and result["qt_translations"] and min(result["locales"].values()) > 0 and hard_ok
                        and result["sandbox"]["ok"] and result["vault"]["ok"])
    except Exception as exc:
        result["ok"] = False
        result["error"] = repr(exc)
    with open(report_file, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    return 0 if result["ok"] else 1


def main() -> int:
    import hardening
    hardening.harden_process()     # antes do Qt: variáveis de teste, plug-ins do Qt, busca de DLLs
    args = sys.argv[1:]
    if args[:1] == ["--sandbox-worker"]:
        try:
            import sandbox_worker  # leitor isolado: sem Qt, só lê PDFs e imagens a pedido do Prumo
            return sandbox_worker.main(args[1:])
        except BaseException:  # noqa: BLE001
            # Sem janela de erro (ela deixaria o processo parado): o motivo vai para o canal de erros e o
            # processo termina; o Prumo vê a queda e registra o motivo.
            import traceback
            try:
                import sandbox_worker
                sandbox_worker.write_stderr(traceback.format_exc())
            except BaseException:  # noqa: BLE001
                pass
            os._exit(70)
    if args[:1] == ["--ocr-worker"] and len(args) >= 2:
        return run_worker(args[1], args[2:])
    if args[:1] == ["--self-test"] and len(args) >= 2:
        return self_test(args[1])
    import multiprocessing
    multiprocessing.freeze_support()
    if "--demo" in args:
        return run_demo(args)
    if args[:1] in (["--classico"], ["--classic"]):
        return run_classic(args[1:])
    return run_gui(args)


if __name__ == "__main__":
    sys.exit(main())
