"""Janela principal: navegação entre telas (como no iPhone), avisos, OCR e preferências."""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QAbstractNativeEventFilter, QCoreApplication, QMimeData, QSettings, Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QGuiApplication, QKeySequence, QShortcut
from PySide6.QtWidgets import QApplication, QFileDialog, QMainWindow, QStackedWidget

import core
import winsys
from i18n import tr, trf, trn
from ios_kit import JobBanner, Toast, alert
from ios_theme import T, app_icon
from library import Library, default_root
from pdfops import UserError
from services import JobCenter, LibraryHub


IMPORT_MOVE_TEXT = ("Mover: o PDF entra na biblioteca e o original é apagado de vez (não vai para a Lixeira), depois de o "
                    "Prumo conferir a cópia. Assim não ficam duas cópias do documento no computador. Se o original "
                    "estiver numa pasta da nuvem, a nuvem pode guardar uma cópia na lixeira dela; num SSD, apagar não "
                    "garante que o conteúdo suma do disco.\n\nCopiar: o original continua onde está.")


CAPTURE_KEY = "hide_from_capture"                       # "true"/"false"; sem a chave, segue o cofre
CAPTURE_PAUSE_KEY = "hide_from_capture_paused_until"   # time.time() em que a pausa acaba
CAPTURE_MAX_PAUSE = 60 * 60 + 60                       # a pausa mais longa oferecida é de 1 hora
CAPTURE_PAUSES = (15, 60)                              # minutos


class _SessionWatch(QAbstractNativeEventFilter):
    """
    Avisa as janelas quando o Windows bloqueia a sessão (Win+L, troca de usuário) ou entra em suspensão.

    É um filtro do aplicativo, e não um nativeEvent da janela, para poder sair antes do fim do Python: um
    nativeEvent em Python chamado durante o encerramento do interpretador derruba o processo. O filtro sai,
    e as janelas deixam de receber os avisos (WTSUnRegisterSessionNotification), quando o aplicativo fecha
    ou o Python termina.
    """
    WM_WTSSESSION_CHANGE, WTS_SESSION_LOCK = 0x02B1, 0x7
    WM_POWERBROADCAST, PBT_APMSUSPEND = 0x0218, 0x4
    _instance = None

    def __init__(self):
        super().__init__()
        self.windows = {}  # hwnd -> weakref da janela

    @classmethod
    def watch(cls, window, hwnd: int) -> None:
        import weakref
        if cls._instance is None:
            app = QCoreApplication.instance()
            if app is None:
                return
            cls._instance = cls()
            app.installNativeEventFilter(cls._instance)
            app.aboutToQuit.connect(cls.stop)
            import atexit
            atexit.register(cls.stop)
        cls._instance.windows[hwnd] = weakref.ref(window)

    @classmethod
    def stop(cls) -> None:
        inst, cls._instance = cls._instance, None
        if inst is None:
            return
        app = QCoreApplication.instance()
        if app is not None:
            app.removeNativeEventFilter(inst)
        try:
            import ctypes
            for hwnd in inst.windows:
                ctypes.windll.wtsapi32.WTSUnRegisterSessionNotification(hwnd)
        except Exception:  # noqa: BLE001
            pass
        inst.windows.clear()

    def nativeEventFilter(self, event_type, message):
        try:
            if bytes(event_type) == b"windows_generic_MSG":
                from ctypes import wintypes
                msg = wintypes.MSG.from_address(int(message))
                if (msg.message == self.WM_WTSSESSION_CHANGE and msg.wParam == self.WTS_SESSION_LOCK) or \
                        (msg.message == self.WM_POWERBROADCAST and msg.wParam == self.PBT_APMSUSPEND):
                    ref = self.windows.get(int(msg.hWnd or 0))
                    window = ref() if ref else None
                    if window is not None:
                        window._on_session_lock()
        except Exception:  # noqa: BLE001
            pass
        return False, 0


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings | None = None, library: Library | None = None):
        super().__init__()
        self.settings = settings or QSettings("Prumo", "PrumoPDF")
        self.setWindowTitle(core.APP_NAME)
        self.setWindowIcon(app_icon())
        self.setMinimumSize(420, 600)
        self.setAcceptDrops(True)
        from ios_kit import install_wheel_guard
        install_wheel_guard(QApplication.instance())   # a roda do mouse não troca caixas de seleção
        if library is None:
            library = Library(self.setting("library_root", "") or str(default_root()))
        self.hub = LibraryHub(library)
        self.jobs = JobCenter(self.hub, self.setting)
        self.stack = QStackedWidget()
        self.setCentralWidget(self.stack)
        from screens import Actions, HomeScreen
        self.actions = Actions(self)
        self.toast_w = Toast(self)
        self.banner = JobBanner(self)
        self.banner.cancel_requested.connect(self._cancel_ocr)
        self.hub.changed.connect(self._library_changed)
        self.jobs.progress.connect(self._job_progress)
        self.jobs.finished.connect(self._job_finished)
        T.changed.connect(self._theme_changed)
        self._reload_timer = QTimer(self)
        self._reload_timer.setSingleShot(True)
        self._reload_timer.setInterval(400)
        self._reload_timer.timeout.connect(lambda: self.lib.reload())
        QShortcut(QKeySequence("Alt+Left"), self, self.back)
        QShortcut(QKeySequence(Qt.Key_Backspace), self, self._backspace)
        QShortcut(QKeySequence("Ctrl+F"), self, self._focus_search)
        QShortcut(QKeySequence("Ctrl+O"), self, lambda: self.import_dialog(self._drop_folder()))
        QShortcut(QKeySequence("F5"), self, lambda: self.lib.reload())
        # Biblioteca na nuvem: o que outro aparelho muda aparece aqui sozinho, sem precisar reabrir.
        self._sync_timer = QTimer(self)
        self._sync_timer.setInterval(20_000)
        self._sync_timer.timeout.connect(self._sync_tick)
        self._sync_timer.start()
        self.push(HomeScreen(self))
        self._setup_lock()
        geo = self.settings.value("geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        else:
            self._first_size()

    # --- trava com senha ---
    def _setup_lock(self):
        from PySide6.QtCore import QEvent as _E
        from ios_kit import LockOverlay
        self.lock = LockOverlay(self, self._try_unlock, self._forgot_lock)
        self.lock.hide()
        self.lock.unlocked.connect(self._after_unlock)
        self._pending_external = None
        self._idle = QTimer(self)
        self._idle.setSingleShot(True)
        self._idle.timeout.connect(self.lock_now)
        self._input_events = {_E.MouseButtonPress, _E.KeyPress, _E.Wheel, _E.MouseMove}
        QApplication.instance().installEventFilter(self)
        QShortcut(QKeySequence("Ctrl+L"), self, self.lock_now)
        if self.lock_enabled and not (self.lib.vault is not None and self.lib.vault.unlocked):
            self._show_lock()        # com cofre, a senha já foi pedida antes da janela abrir (vault_ui.startup_unlock)
        self._restart_idle()

    @property
    def lock_enabled(self) -> bool:
        return bool(self.setting("app_lock_hash", "")) or self.lib.vault is not None

    @property
    def is_locked(self) -> bool:
        return self.lock.isVisible()

    def _verify_lock(self, password: str) -> bool:
        import security
        return security.verify_password(password, self.setting("app_lock_hash", ""))

    # Depois de 5 erros seguidos na tela de trava, cada nova tentativa espera: 5 s, 10 s, 20 s... até 5 min.
    # A contagem fica nos ajustes, então fechar e abrir o Prumo não zera a espera.
    LOCK_FREE_TRIES, LOCK_FIRST_WAIT, LOCK_MAX_WAIT = 5, 5, 300

    def _try_unlock(self, password: str):
        """Para a tela de trava: True (certa), False (errada) ou o texto a mostrar quando há espera."""
        import time
        now = time.time()
        until = float(self.setting("app_lock_wait_until", 0) or 0)
        if now < until:
            return trf("Muitas tentativas. Tente de novo em {} s.", int(until - now) + 1)
        if self.lib.vault is not None:           # cofre: a senha do cofre destranca (e devolve a chave)
            import vault_ui
            return vault_ui.unlock_with_password(self.lib.vault, self.settings, password)
        if self._verify_lock(password):
            self.set_setting("app_lock_failures", 0)
            self.set_setting("app_lock_wait_until", 0)
            return True
        fails = int(self.setting("app_lock_failures", 0) or 0) + 1
        self.set_setting("app_lock_failures", fails)
        if fails >= self.LOCK_FREE_TRIES:
            wait = min(self.LOCK_MAX_WAIT, self.LOCK_FIRST_WAIT * 2 ** (fails - self.LOCK_FREE_TRIES))
            self.set_setting("app_lock_wait_until", now + wait)
            return trf("Senha incorreta. Aguarde {} s para tentar de novo.", wait)
        return False

    def _forgot_lock(self):
        if self.lib.vault is not None:
            import vault_ui
            if vault_ui.recovery_sheet(self, self.lib.vault, self.settings):
                self.lock.hide()
                self._after_unlock()
            return
        alert(self, "Esqueceu a senha do Prumo?",
              "Por segurança, não há como ver a senha. Dá para desfazer o bloqueio apagando a senha dos ajustes "
              "do Prumo: o passo a passo está no LEIA-ME (seção “Esqueci a senha do Prumo”). Os PDFs não são "
              "afetados: continuam na pasta da biblioteca, visíveis no Explorador de Arquivos.",
              [("OK", "default")])

    def lock_now(self):
        if self.lock_enabled and not self.is_locked:
            self._show_lock()

    def _show_lock(self):
        # As telas ficam escondidas por baixo da trava, e não só cobertas: programas que leem a janela pelas
        # funções de acessibilidade do Windows não veem nomes de arquivos nem o texto do PDF aberto.
        self.stack.hide()
        if self.lib.vault is not None:
            self._close_vault()
        self.lock.show_lock()

    def _close_vault(self):
        """
        Trancar de verdade: fecha os documentos abertos, encerra o OCR e os leitores isolados (que têm páginas
        decifradas na memória), esquece as miniaturas da memória e apaga a chave-mestra.
        """
        from screens import HomeScreen
        while self.stack.count() > 1:
            w = self.stack.widget(self.stack.count() - 1)
            self.stack.removeWidget(w)
            w.deleteLater()
        if not isinstance(self.stack.widget(0), HomeScreen):
            pass
        try:
            self.jobs.cancel_all()
        except Exception:  # noqa: BLE001
            pass
        self.hub.thumbs.mem.clear()
        self.hub.thumbs.best.clear()
        self.hub.thumbs.used = 0
        import sandbox
        sandbox.shutdown()
        self.lib._texts.clear()
        self._exchange = None       # 1.23.1: as chaves de troca (decifradas) também saem da memória
        self.lib.vault.lock()

    # --- Windows: travar junto com o Windows e esconder das capturas de tela ---
    def showEvent(self, e):
        super().showEvent(e)
        if sys.platform != "win32":
            return
        hwnd = int(self.winId())
        if getattr(self, "_wts_hwnd", None) != hwnd:
            try:  # avisos de bloqueio da sessão do Windows (Win+L, tampa fechada, troca de usuário)
                import ctypes
                if ctypes.windll.wtsapi32.WTSRegisterSessionNotification(hwnd, 0):   # NOTIFY_FOR_THIS_SESSION
                    self._wts_hwnd = hwnd
                    _SessionWatch.watch(self, hwnd)
            except Exception:  # noqa: BLE001
                pass
        self.apply_capture_protection()

    def _on_session_lock(self):
        QTimer.singleShot(0, self.lock_now)

    # --- proteção da tela (1.25.0) ---
    # Liga sozinha quando o cofre é ligado e pode ser desligada à parte: de vez, ou por 15 minutos ou 1 hora (para
    # mostrar o Prumo numa reunião sem ter de lembrar de religar). A pausa fica nas configurações com o horário de
    # volta, então vale mesmo se o Prumo for fechado e aberto no meio-tempo.
    def capture_chosen(self) -> bool:
        """A proteção está escolhida (ligada ou só pausada). Nunca escolhida: segue o cofre."""
        if self.settings.contains(CAPTURE_KEY):
            return str(self.setting(CAPTURE_KEY, "false")).lower() in ("true", "1")
        try:                                     # cofre ligado, mesmo trancado (o arquivo de chaves existe)
            import vault
            return self.lib.vault is not None or vault.Vault.exists(self.lib.meta_dir)
        except Exception:  # noqa: BLE001
            return False

    def capture_paused_until(self) -> float:
        """Horário (time.time) em que a pausa acaba; 0 sem pausa. Pausa vencida é apagada aqui."""
        import time
        try:
            until = float(self.setting(CAPTURE_PAUSE_KEY, 0) or 0)
        except (TypeError, ValueError):
            until = 0.0
        now = time.time()
        if until <= now or until > now + CAPTURE_MAX_PAUSE:      # vencida, ou relógio mexido: não vale mais
            if self.settings.contains(CAPTURE_PAUSE_KEY):
                self.settings.remove(CAPTURE_PAUSE_KEY)
            return 0.0
        return until

    def capture_active(self) -> bool:
        return self.capture_chosen() and not self.capture_paused_until()

    def set_capture_protection(self, on: bool, pause_minutes: int = 0) -> None:
        """Ligar; desligar de vez (on=False); ou desligar por `pause_minutes` (a escolha continua ligada)."""
        import time
        if on or pause_minutes:
            self.set_setting(CAPTURE_KEY, "true")
        else:
            self.set_setting(CAPTURE_KEY, "false")
        if pause_minutes and not on:
            self.set_setting(CAPTURE_PAUSE_KEY, time.time() + 60 * int(pause_minutes))
        elif self.settings.contains(CAPTURE_PAUSE_KEY):
            self.settings.remove(CAPTURE_PAUSE_KEY)
        self.apply_capture_protection()

    def _watch_capture_pause(self) -> None:
        """Enquanto pausada, confere a cada 15 s (um relógio só, que também cobre o computador ter dormido)."""
        if self.capture_paused_until():
            if getattr(self, "_capture_timer", None) is None:
                self._capture_timer = QTimer(self)
                self._capture_timer.setInterval(15_000)
                self._capture_timer.timeout.connect(self._capture_tick)
            if not self._capture_timer.isActive():
                self._capture_timer.start()
        elif getattr(self, "_capture_timer", None) is not None:
            self._capture_timer.stop()

    def _capture_tick(self) -> None:
        if self.capture_paused_until():
            return
        self._capture_timer.stop()
        self.apply_capture_protection()
        if self.capture_chosen():
            self.toast("A proteção da tela voltou a valer.")
        if type(self.current()).__name__ == "SettingsScreen" and hasattr(self.current(), "refresh"):
            self.current().refresh()

    def apply_capture_protection(self) -> bool:
        """
        Com a proteção valendo, a janela sai preta (ou some) em capturas de tela, gravações, compartilhamentos
        de tela e nas fotos do Windows Recall (SetWindowDisplayAffinity; WDA_EXCLUDEFROMCAPTURE desde o Windows 10
        versão 2004; antes, WDA_MONITOR).
        """
        self._watch_capture_pause()
        if sys.platform != "win32":
            return False
        on = self.capture_active()
        try:
            import ctypes
            user32 = ctypes.windll.user32
            hwnd = int(self.winId())
            if not on:
                return bool(user32.SetWindowDisplayAffinity(hwnd, 0))
            return bool(user32.SetWindowDisplayAffinity(hwnd, 0x11) or user32.SetWindowDisplayAffinity(hwnd, 0x1))
        except Exception:  # noqa: BLE001
            return False

    def _restart_idle(self):
        minutes = int(self.setting("app_lock_idle", 10) or 0)
        if self.lock_enabled and minutes > 0:
            self._idle.start(minutes * 60_000)
        else:
            self._idle.stop()

    def _after_unlock(self):
        self.stack.show()
        if self.lib.vault is not None:
            self.lib.reload()
            self.hub.analyze_pending()
            self._library_changed()
            import vault_ui
            vault_ui.maybe_recheck_password(self)
        self._restart_idle()
        if self._pending_external:
            o, c = self._pending_external
            self._pending_external = None
            self.handle_external(o, c)

    def eventFilter(self, obj, ev):
        if getattr(self, "_input_events", None) and ev.type() in self._input_events and not self.is_locked:
            if not self._idle.isActive() or self._idle.remainingTime() < self._idle.interval() - 2000:
                self._restart_idle()
        return False

    def set_lock_password(self, password: str | None):
        import security
        self.set_setting("app_lock_hash", security.hash_password(password) if password else "")
        self._restart_idle()

    # --- preferências ---
    def setting(self, key, default=None):
        v = self.settings.value(key, default)
        if isinstance(default, bool) and isinstance(v, str):
            return v.lower() == "true"
        return v

    def set_setting(self, key, value):
        self.settings.setValue(key, value)

    def set_appearance(self, mode):
        self.set_setting("appearance", mode)
        T.set_mode(mode)

    @property
    def lib(self) -> Library:
        return self.hub.lib

    # --- navegação ---
    def current(self):
        return self.stack.currentWidget()

    def push(self, screen):
        self.stack.addWidget(screen)
        self.stack.setCurrentWidget(screen)
        screen.on_shown()

    def back(self, force=False):
        if self.stack.count() <= 1 or self._overlay_open():
            return
        top = self.stack.currentWidget()
        if not force and hasattr(top, "can_leave") and not top.can_leave():
            return
        if hasattr(top, "closing"):
            top.closing()
        self.stack.removeWidget(top)
        top.deleteLater()
        self.current().on_shown()

    def replace_top(self, screen):
        """Troca a tela de cima por outra (ex.: leitor do original ↔ leitor da cópia com OCR)."""
        top = self.stack.currentWidget()
        if hasattr(top, "closing"):
            top.closing()
        self.stack.removeWidget(top)
        top.deleteLater()
        self.push(screen)

    def _backspace(self):
        from PySide6.QtWidgets import QLineEdit
        if not isinstance(QApplication.focusWidget(), QLineEdit):
            self.back()

    def _overlay_open(self) -> bool:
        from ios_kit import _Overlay
        if getattr(self, "lock", None) is not None and self.is_locked:
            return True
        return any(isinstance(c, _Overlay) and c.isVisible() for c in self.children())

    def _focus_search(self):
        if hasattr(self.current(), "open_search"):   # leitor: abre a barra de busca do documento
            self.current().open_search()
            return
        s = getattr(self.current(), "search", None)
        if s is not None:
            s.edit.setFocus()
            s.edit.selectAll()

    def home(self):
        while self.stack.count() > 1:
            before = self.stack.count()
            self.back()
            if self.stack.count() == before:   # a tela pediu para ficar (ex.: edição não salva)
                break

    def open_document(self, item_id: str):
        from screens import DocumentScreen
        if self.lib.item(item_id) is not None:
            self.push(DocumentScreen(self, item_id))

    def mousePressEvent(self, e):
        if e.button() == Qt.BackButton:
            self.back()
        else:
            super().mousePressEvent(e)

    # --- avisos ---
    def toast(self, text, action=None, callback=None):
        self.toast_w.show_message(text, action, callback)
        self._place_bottom()

    def show_error(self, message: str):
        alert(self, "Não foi possível concluir", message, [("OK", "default")])

    def attempt(self, fn, busy: str | None = None) -> bool:
        """Executa uma ação e mostra o erro em português, se houver."""
        if busy:
            QApplication.setOverrideCursor(Qt.WaitCursor)
        try:
            fn()
            return True
        except UserError as exc:
            self._restore_cursor(busy)
            self.show_error(str(exc))
        except PermissionError:
            self._restore_cursor(busy)
            if self._blocked_by_cfa():
                return False
            self.show_error("O Windows não permitiu a operação. O arquivo pode estar aberto em outro programa "
                            "(feche o leitor de PDF e tente de novo).")
        except OSError as exc:
            self._restore_cursor(busy)
            self.show_error(trf("Erro ao acessar o arquivo: {}", exc.strerror or exc))
        except Exception as exc:  # noqa: BLE001 - mostra qualquer erro em vez de fechar o app
            self._restore_cursor(busy)
            self.show_error(f"{type(exc).__name__}: {exc}")
        finally:
            self._restore_cursor(busy)
        return False

    def _blocked_by_cfa(self) -> bool:
        """
        Gravar na biblioteca deu "acesso negado" e o Acesso controlado a pastas está ligado: o Windows bloqueou o
        Prumo (programa ainda não permitido). Explica e oferece permitir. Devolve True se tratou o erro.
        """
        import protection
        if protection.state(timeout=15) not in ("on", "disk"):
            return False
        idx = alert(self, "O Windows bloqueou o Prumo",
                    "O Acesso controlado a pastas (proteção contra ransomware do Windows) não deixou o Prumo gravar "
                    "na pasta dos PDFs. Para o Prumo poder salvar, coloque-o na lista de programas permitidos. Isso "
                    "pede permissão de administrador.",
                    [("Agora não", "cancel"), ("Permitir o Prumo…", "default")])
        if idx == 1:
            ok = protection.allow_prumo(int(self.winId()))
            if ok:
                self.toast("Prumo permitido. Tente de novo.")
            elif ok is None:
                self.toast("Nada mudou: o Windows não recebeu a permissão de administrador.")
            else:
                from PySide6.QtCore import QUrl
                from PySide6.QtGui import QDesktopServices
                QDesktopServices.openUrl(QUrl(protection.ALLOW_APP_PAGE))
        return True

    @staticmethod
    def _restore_cursor(busy):
        if busy and QApplication.overrideCursor() is not None:
            QApplication.restoreOverrideCursor()

    def coming_soon(self, what: str):
        self.toast(trf("“{}” chega na próxima etapa da versão para Windows.", tr(what)))

    # --- arquivos ---
    def reveal(self, path):
        from ui_common import reveal_in_folder
        reveal_in_folder(str(path))

    def open_external(self, item):
        self.lib.mark_opened(item)
        if self.lib.vault is not None:
            # No cofre, o outro programa recebe uma cópia sem cifra numa pasta temporária (com aviso).
            paths = self._plain_copies([item])
            if paths:
                QDesktopServices.openUrl(QUrl.fromLocalFile(str(paths[0])))
            return
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(item.path)))

    def _confirm_leave_vault(self, n: int = 1) -> bool:
        """Aviso antes de uma cópia sair do cofre sem cifra (uma vez por sessão)."""
        if self.lib.vault is None or getattr(self, "_leave_ok", False):
            return True
        idx = alert(self, "A cópia sai do cofre sem cifra",
                    "Quem tiver acesso à cópia consegue ler o PDF. Para mandar a alguém com proteção, use "
                    "“Proteger com senha” e envie a senha por outro canal.",
                    [("Cancelar", "cancel"), ("Continuar", "default")])
        self._leave_ok = idx == 1
        return self._leave_ok

    def _plain_copy(self, item, dest) -> None:
        """Cópia decifrada de um PDF da biblioteca (com a marca de "baixado da internet", se houver)."""
        import vault
        vault.write_doc(Path(dest), vault.read_doc(item.path))
        winsys.carry_zone(item.path, dest)

    def _plain_copies(self, items) -> list:
        """Cópias decifradas numa pasta temporária (apagada pela limpeza de temporários do Prumo)."""
        if not self._confirm_leave_vault(len(items)):
            return []
        import tempfile
        folder = Path(tempfile.mkdtemp(prefix="prumo_saida_"))
        out = []

        def run():
            for it in items:
                target = core.unique_path(folder / f"{it.name}.pdf")
                self._plain_copy(it, target)
                out.append(target)
        return out if self.attempt(run) else []

    def read(self, item):
        """Leitor do próprio Prumo. Se houver as duas versões, pergunta qual ler (como no iPhone)."""
        from ios_kit import action_sheet
        from reader import ReaderScreen
        from reader import TextReaderScreen
        lib = self.lib
        if self.needs_password(item):
            pw = self.ask_pdf_password(item)
            if pw is not None:
                self.lib.mark_opened(item)
                self.push(ReaderScreen(self, item.id, password=pw))
            return
        ocr = lib.ocr_copy(item)
        if ocr is not None and not item.meta.is_ocr_result:
            idx = action_sheet(self, "Como você quer ler?",
                               "O modo leitor mostra o texto reconhecido pelo OCR em parágrafos, como uma nota. "
                               "Dá para alternar entre os modos a qualquer momento, no alto do leitor.",
                               [("Como foi escaneado", "default", "docs"), ("Com OCR (página com texto)", "default", "textscan"),
                                ("Modo leitor (só o texto)", "default", "text")])
            if idx is None:
                return
            if idx == 2:
                self.push(TextReaderScreen(self, ocr.id))
                return
            item = ocr if idx == 1 else item
        self.push(ReaderScreen(self, item.id))

    def needs_password(self, item) -> bool:
        """
        O PDF pede senha para abrir? A marca `locked` vem da análise em segundo plano. Um PDF que acabou de entrar
        (escolhido no computador pelo “Ler” da tela inicial, “Abrir com o Prumo”) ainda não foi analisado: o leitor
        abria sem pedir a senha e só mostrava o erro (1.23.3). Nesse caso a pergunta vai ao leitor isolado das
        páginas (“view”), que não espera a análise na fila do outro leitor.
        """
        import library
        if getattr(item.meta, "locked", False):
            return True
        if item.meta.signature == library.signature(item.size, item.modified):
            return False                                   # já analisado: a análise saberia da senha
        import sandbox
        try:
            sandbox.page_count(item.path, name="view")
        except (sandbox.SandboxCrashed, sandbox.SandboxTimeout):
            return False                                   # o leitor mostra o aviso de arquivo inseguro
        except sandbox.SandboxError as exc:
            if "password" in str(exc).lower():
                self.lib.update(item.id, locked=True)      # o cartão já mostra “Com senha”
                return True
        except OSError:
            pass
        return False

    def ask_pdf_password(self, item, title: str | None = None):
        """Pede a senha de um PDF protegido. Devolve a senha certa ou None."""
        import pdfops
        msg = "Este PDF está protegido. Digite a senha para abrir."
        while True:
            idx, pw = alert(self, title or trf("“{}” tem senha", item.name), msg,
                            [("Cancelar", "cancel"), ("Abrir", "default")], text="", placeholder="Senha",
                            secret=True)
            if idx != 1:
                return None
            if pdfops.check_password(item.path, pw):
                return pw
            msg = "Senha incorreta. Tente de novo (maiúsculas e minúsculas fazem diferença)."

    def organize(self, item):
        from organize import OrganizeScreen
        if self.jobs.is_busy(item.id):
            self.toast("Espere o OCR deste PDF terminar para organizar as páginas.")
            return
        if self.needs_password(item):   # 1.23.3: pelo menu ⋮ chegava aqui e o erro não tratado escapava
            self.toast("Este PDF tem senha. Para fazer OCR, organizar ou dividir, crie antes uma cópia sem senha.")
            return
        from screens import blocked_signed
        if blocked_signed(self, self.lib.item(item.id) or item):
            return
        self.push(OrganizeScreen(self, item.id))

    def pick_and_import(self, folder: str = "", multiple: bool = True):
        """Escolhe PDFs no Windows, copia para a biblioteca e devolve os itens."""
        import convert
        start = self.setting("import_dir", str(Path.home() / "Documents"))
        if multiple:
            files, _ = QFileDialog.getOpenFileNames(self, "Escolher PDFs no computador", start, convert.dialog_filter())
        else:
            f, _ = QFileDialog.getOpenFileName(self, "Escolher PDF no computador", start, convert.dialog_filter())
            files = [f] if f else []
        if not files:
            return []
        self.set_setting("import_dir", str(Path(files[0]).parent))
        converted = []
        others = [f for f in files if convert.is_convertible(f)]
        if others:
            converted = self.convert_files(others, folder, offer_ocr=False)
            files = [f for f in files if f not in others]
        root = self.lib.root.resolve()
        inside, outside = [], []
        for f in files:
            (inside if root in Path(f).resolve().parents else outside).append(f)
        items = []
        for f in inside:   # já está na biblioteca: usa o próprio arquivo
            it = self.lib.item_by_path(self.lib.rel_of(Path(f).resolve()))
            if it:
                items.append(it)
        res = {}
        move = self.import_move() if outside else False
        if move is None:
            return items + converted
        if outside and self.attempt(lambda: res.setdefault("items", self.lib.import_files(outside, folder, move)),
                                    busy="Importando…"):
            items.extend(res["items"])
            self._report_kept()
        return items + converted

    # --- converter outros arquivos em PDF ---
    def convert_dialog(self, folder: str = ""):
        import convert
        start = self.setting("import_dir", str(Path.home() / "Documents"))
        flt = convert.dialog_filter().replace("PDF e arquivos para converter", "Arquivos para converter", 1)
        files, _ = QFileDialog.getOpenFileNames(self, "Converter em PDF", start, flt)
        if not files:
            return []
        self.set_setting("import_dir", str(Path(files[0]).parent))
        pdfs = [f for f in files if f.lower().endswith(".pdf")]
        if pdfs:
            self.import_paths(pdfs, folder)
        return self.convert_files([f for f in files if not f.lower().endswith(".pdf")], folder)

    def run_with_progress(self, title: str, fn):
        """Roda `fn(progress)` numa linha separada, com o aviso "Convertendo…" na tela."""
        import threading

        from PySide6.QtCore import QEventLoop
        from ios_kit import BusyOverlay

        ov = BusyOverlay(self, title)
        state = {"done": False, "result": None, "error": None, "p": (0, 0, "")}

        def progress(i, total, name):
            state["p"] = (i - 1, total, name)

        def work():
            try:
                state["result"] = fn(progress)
            except BaseException as exc:  # noqa: BLE001
                state["error"] = exc
            finally:
                state["done"] = True

        ov._place()
        ov.show()
        ov.raise_()
        t = threading.Thread(target=work, daemon=True)
        t.start()
        while not state["done"]:
            i, total, name = state["p"]
            ov.set_progress(i, total, trf("{} de {}: {}", i + 1, total, name) if total > 1 else name)
            loop = QEventLoop()
            QTimer.singleShot(60, loop.quit)
            loop.exec()
        self.removeEventFilter(ov)
        ov.hide()
        ov.deleteLater()
        if state["error"] is not None:
            raise state["error"]
        return state["result"]

    def convert_files(self, paths, folder: str = "", offer_ocr: bool = True) -> list:
        """Converte arquivos em PDF e guarda na biblioteca (na pasta `folder`). Devolve os novos itens."""
        import time as _time

        import convert
        paths = [Path(p) for p in paths if convert.is_convertible(p)]
        if not paths:
            return []
        images = [p for p in paths if convert.kind(p) == "image"]
        combine, name = False, None
        if len(images) > 1:
            idx = alert(self, trf("{} imagens", len(images)),
                        "Juntar todas num PDF só (uma imagem por página, na ordem escolhida) ou criar um PDF "
                        "para cada imagem?",
                        [("Um PDF só", "default"), ("Um PDF para cada", "default"), ("Cancelar", "cancel")])
            if idx is None or idx == 2:
                return []
            combine = idx == 0
            if combine:
                default = trf("Imagens {}", _time.strftime("%Y-%m-%d %Hh%M"))
                ans, text = alert(self, "Nome do PDF", "", [("Cancelar", "cancel"), ("Criar", "default")],
                                  text=default, placeholder="Nome")
                if ans != 1:
                    return []
                name = text.strip() or default
        paths, safe_only = self._confirm_internet_office(paths)
        if not paths:
            return []
        title = "Convertendo em PDF…"
        try:
            res = self.run_with_progress(title, lambda progress: convert.convert(
                paths, combine_images=combine, combined_name=name, work_dir=self.lib.temp_path().with_suffix(""),
                progress=progress, dewarp_photos=bool(self.setting("dewarp_photos", False)), safe_only=safe_only,
                ext=self.lib.ext))
        except Exception as exc:  # noqa: BLE001
            self.show_error(f"{type(exc).__name__}: {exc}")
            return []
        items, image_items = [], []
        for tmp, nm, k in zip(res.created, res.names, res.kinds):
            try:
                it = self.lib.adopt(tmp, nm, folder)
            except Exception as exc:  # noqa: BLE001
                res.failed.append((nm, str(exc)))
                continue
            items.append(it)
            if k == "images":
                image_items.append(it)
        if res.failed:
            lines = "\n".join(f"• {n}: {m}" for n, m in res.failed[:6])
            more = "\n" + trf("… e mais {}.", len(res.failed) - 6) if len(res.failed) > 6 else ""
            alert(self, "Alguns arquivos não foram convertidos" if items else "Não foi possível converter",
                  lines + more, [("OK", "default")])
        if not items:
            return []
        msg = (trf("PDF criado: {}", items[0].name) if len(items) == 1 else trf("{} PDFs criados", len(items)))
        if res.simplified:
            msg += ". " + tr("Sem o Word instalado, a conversão foi simplificada: o layout pode mudar.")
        if offer_ocr and image_items:
            idx = alert(self, "Usar OCR agora?",
                        "Fotos e imagens viram páginas sem texto selecionável. O OCR cria um novo PDF com o texto "
                        "pesquisável, com “OCR” no nome. O PDF da imagem continua salvo.",
                        [("Mais tarde", "cancel"), ("Sim", "default")])
            for it in image_items:
                if idx == 1:
                    self.start_ocr(it, quiet=True)
                else:
                    self.lib.set_pending_ocr(it, True)
        first = items[0]
        self.toast(msg, "Abrir" if len(items) == 1 else None,
                   (lambda: self.open_document(first.id)) if len(items) == 1 else None)
        return items

    def _confirm_internet_office(self, paths):
        """
        Arquivos do Office baixados da internet: a automação abre o arquivo fora do Modo de Exibição Protegido
        do Office (que protege quem abre um anexo com dois cliques). Antes de converter, o Prumo avisa e pede
        confirmação; para .docx, oferece a conversão sem o Office. Devolve (caminhos, caminhos só sem Office).
        """
        import convert
        risky = [p for p in paths if convert.needs_office_app(p) and convert.from_internet(p)]
        if not risky:
            return paths, set()
        names = ", ".join(f"“{p.name}”" for p in risky[:3]) + ("…" if len(risky) > 3 else "")
        docx_only = all(p.suffix.lower() == ".docx" for p in risky)
        message = trf("{} veio da internet. Para converter, o Prumo abre o arquivo no Office (ou no LibreOffice) "
                      "fora do Modo de Exibição Protegido, e um arquivo malicioso pode explorar falhas desses "
                      "programas. Converta só se você confia em quem mandou.", names)
        buttons = [("Cancelar", "cancel"), ("Converter mesmo assim", "destructive")]
        if docx_only:
            message += " " + tr("A conversão segura não usa o Office, mas o layout pode mudar.")
            buttons.append(("Conversão segura", "default"))
        idx = alert(self, "Arquivo baixado da internet", message, buttons)
        if idx == 1:
            return paths, set()
        if idx == 2:
            return paths, {str(p) for p in risky}
        return [p for p in paths if p not in risky], set()

    def copy_files(self, paths):
        if self.lib.vault is not None:
            by_path = {str(i.path): i for i in self.lib.items}
            items = [by_path[str(p)] for p in paths if str(p) in by_path]
            paths = self._plain_copies(items)
            if not paths:
                return
        import passwords
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])
        QGuiApplication.clipboard().setMimeData(passwords.mark_private(mime))   # sem histórico nem nuvem

    def export_copies(self, items):
        start = self.setting("export_dir", str(Path.home() / "Desktop"))
        if len(items) == 1:
            dest, _ = QFileDialog.getSaveFileName(self, "Exportar cópia", str(Path(start) / f"{items[0].name}.pdf"),
                                                  "PDF (*.pdf)")
            if not dest:
                return
            if not self._confirm_leave_vault():
                return
            if self.attempt(lambda: self._plain_copy(items[0], dest)):
                self.set_setting("export_dir", str(Path(dest).parent))
                self.toast("Cópia exportada.", "Mostrar", lambda: self.reveal(dest))
        else:
            folder = QFileDialog.getExistingDirectory(self, "Exportar cópias para", start)
            if not folder:
                return

            if not self._confirm_leave_vault(len(items)):
                return

            def run():
                for it in items:
                    target = core.unique_path(Path(folder) / f"{it.name}.pdf")
                    self._plain_copy(it, target)
            if self.attempt(run):
                self.set_setting("export_dir", folder)
                self.toast(trf("{} cópias exportadas.", len(items)), "Mostrar", lambda: self.reveal(folder))

    def import_dialog(self, folder: str = ""):
        import convert
        start = self.setting("import_dir", str(Path.home() / "Documents"))
        files, _ = QFileDialog.getOpenFileNames(self, "Importar PDFs (ou arquivos para converter)", start,
                                                convert.dialog_filter())
        if files:
            self.set_setting("import_dir", str(Path(files[0]).parent))
            self.import_paths(files, folder)

    # --- mover ou copiar ao importar (1.22.0) ---
    def import_move(self) -> bool | None:
        """
        True: mover (o original é apagado de vez depois de conferido); False: copiar; None: cancelou.
        Pergunta uma vez e guarda a escolha (Ajustes › Importar PDFs).
        """
        mode = str(self.setting("import_mode", "") or "")
        if mode in ("move", "copy"):
            return mode == "move"
        from ios_kit import alert
        msg = tr(IMPORT_MOVE_TEXT)
        if self.lib.vault is not None:
            msg += "\n\n" + tr("Com o cofre ligado, mover é o recomendado: o original fora do cofre continua legível "
                                "por qualquer programa.")
        msg += "\n\n" + tr("A escolha fica guardada; dá para mudar em Ajustes › Importar PDFs.")
        idx = alert(self, "Mover ou copiar para a biblioteca?", msg,
                    [("Cancelar", "cancel"), ("Copiar", "default"), ("Mover", "default")])
        if idx not in (1, 2):
            return None
        self.set_setting("import_mode", "move" if idx == 2 else "copy")
        return idx == 2

    def _report_kept(self) -> None:
        kept = getattr(self.lib, "import_kept", [])
        if kept:
            self.lib.import_kept = []
            self.toast(trn(len(kept), "1 original não pôde ser apagado e continua onde estava: {}.",
                           "{} originais não puderam ser apagados e continuam onde estavam.", ", ".join(kept[:1])))

    def import_paths(self, paths, folder: str = ""):
        import convert
        pdfs, others = [], []
        for p in paths:
            p = Path(p)
            if p.is_dir():
                pdfs.extend(sorted(p.glob("*.pdf")))
            elif p.suffix.lower() == ".pdf":
                pdfs.append(p)
            elif convert.is_convertible(p):
                others.append(p)
        if others:
            self.convert_files(others, folder)
        if not pdfs:
            if not others:
                self.toast("Nenhum PDF (ou arquivo que dê para converter) para importar.")
            return
        root = self.lib.root.resolve()
        inside = [p for p in pdfs if root in p.resolve().parents]
        if inside and len(inside) == len(pdfs):
            self.toast("Esses PDFs já estão na biblioteca.")
            return
        res = {}
        move = self.import_move()
        if move is None:
            return
        if self.attempt(lambda: res.setdefault("items", self.lib.import_files(pdfs, folder, move)), busy="Importando…"):
            items = res["items"]
            self._report_kept()
            if len(items) == 1:
                self.toast(trf("PDF importado: {}", items[0].name), "Abrir", lambda: self.open_document(items[0].id))
            elif items:
                self.toast(trf("{} PDFs importados.", len(items)))

    def _drop_folder(self) -> str:
        f = getattr(self.current(), "drop_folder", None)
        return f() if f else ""

    def dragEnterEvent(self, e):
        import convert
        if e.mimeData().hasUrls() and any(u.toLocalFile().lower().endswith(".pdf") or os.path.isdir(u.toLocalFile())
                                          or convert.is_convertible(u.toLocalFile())
                                          for u in e.mimeData().urls()):
            e.acceptProposedAction()

    def dropEvent(self, e):
        paths = [u.toLocalFile() for u in e.mimeData().urls() if u.toLocalFile()]
        self.import_paths(paths, self._drop_folder())

    def change_library(self):
        new = QFileDialog.getExistingDirectory(self, "Escolher a pasta da biblioteca", str(self.lib.root.parent))
        if new:
            self.change_library_to(Path(new))

    def change_library_to(self, new_root: Path):
        """Muda a pasta da biblioteca (por exemplo, para dentro do OneDrive), movendo os PDFs se o usuário quiser."""
        new_root = Path(new_root)
        if new_root.name != "Prumo PDF" and new_root.exists() and any(new_root.iterdir()):
            new_root = new_root / "Prumo PDF"
        old = self.lib.root
        if new_root.resolve() == old.resolve():
            self.toast("A biblioteca já está nessa pasta.")
            return
        if self.jobs.is_busy():
            self.show_error("Espere o OCR terminar antes de mudar a pasta da biblioteca.")
            return
        import backup
        joining = new_root.is_dir() and any(p for p in new_root.rglob("*") if p.suffix.lower() in (".pdf", ".prumo")
                                            and backup.META_DIR not in p.parts)
        if joining and self.lib.vault is not None:
            self.show_error("Com o cofre ligado, a biblioteca só pode ir para uma pasta vazia: juntar com os PDFs de "
                            "outra pasta deixaria parte deles fora do cofre.")
            return
        if joining:
            idx = alert(self, "Juntar com a biblioteca da nuvem",
                        f"{new_root}\n\n" + tr("Essa pasta já tem PDFs (por exemplo, do Prumo no iPhone ou em outro "
                        "computador). Juntar: os PDFs deste computador vão para lá, nas mesmas pastas, sem duplicar "
                        "os iguais, e a pasta antiga fica vazia. Se escolher “Não juntar”, os PDFs deste "
                        "computador continuam na pasta antiga."),
                        [("Juntar", "default"), ("Não juntar", "cancel"), ("Cancelar", "cancel")])
            if idx is None or idx == 2:
                return
            if idx == 0:
                self.set_setting("library_root", str(new_root))
                self._swap_library(str(new_root))
                try:
                    added, same = self.run_with_progress("Juntando os PDFs…",
                                                         lambda _p: backup.merge_move(old, self.lib))
                except UserError as exc:
                    self.show_error(str(exc))
                    return
                except OSError as exc:
                    self.show_error(trf("Não foi possível juntar: {}. Os arquivos que faltaram continuam em {}.",
                                        exc.strerror or exc, old))
                    return
                self.lib.reload()
                cloud = backup.cloud_of(new_root)
                msg = trn(added, "Pronto: 1 PDF juntado.", "Pronto: {} PDFs juntados.")
                if same:
                    msg += " " + trn(same, "1 já estava lá.", "{} já estavam lá.")
                if cloud:
                    msg += " " + trf("A biblioteca agora está no {}.", cloud)
                self.toast(msg)
                return
        else:
            idx = alert(self, "Mudar a pasta da biblioteca",
                        trf("Nova pasta: {}", new_root) + "\n\n" + tr("Mover os PDFs atuais para lá? Se escolher "
                        "“Não mover”, os PDFs continuam na pasta antiga e a biblioteca passa a mostrar a nova."),
                        [("Mover os PDFs", "default"), ("Não mover", "cancel"), ("Cancelar", "cancel")])
            if idx is None or idx == 2:
                return

        def run():
            new_root.mkdir(parents=True, exist_ok=True)
            if idx == 0:
                for entry in list(old.iterdir()):
                    target = new_root / entry.name
                    if target.exists():
                        if entry.is_dir() and entry.name == ".prumo":
                            if self.lib.vault is not None:      # o cofre (chaves e metadados) vai junto
                                for f in list(entry.iterdir()):
                                    if (target / f.name).exists():
                                        raise UserError(trf("Já existe “{}” na nova pasta. Nada foi movido depois dele.",
                                                            f.name))
                                    shutil.move(str(f), str(target / f.name))
                            continue
                        raise UserError(trf("Já existe “{}” na nova pasta. Nada foi movido depois dele.", entry.name))
                    shutil.move(str(entry), str(target))
                if self.lib.vault is not None:
                    import vault
                    self.lib.vault.keyfile = new_root / ".prumo" / vault.KEYFILE_NAME
        try:
            self.run_with_progress("Movendo os PDFs…", lambda _p: run())
        except UserError as exc:
            self.show_error(str(exc))
            return
        except OSError as exc:
            self.show_error(trf("Não foi possível mover: {}. O arquivo pode estar aberto em outro programa.",
                                exc.strerror or exc))
            return
        self.set_setting("library_root", str(new_root))
        self._swap_library(str(new_root))
        import backup
        cloud = backup.cloud_of(new_root)
        self.toast(trf("Pronto: a biblioteca agora está no {}, com backup na nuvem.", cloud) if cloud
                   else "Pasta da biblioteca alterada.")

    # --- cópia de segurança ---
    def backup_now(self):
        import backup
        start = self.setting("backup_dir", str(Path.home()))
        dest = QFileDialog.getExistingDirectory(self, "Onde guardar a cópia? (pendrive, HD externo…)", start)
        if not dest:
            return
        try:
            target, n = self.run_with_progress("Fazendo a cópia de segurança…",
                                               lambda _p: backup.make_copy(self.lib.root, Path(dest)))
        except UserError as exc:
            self.show_error(str(exc))
            return
        except OSError as exc:
            self.show_error(trf("Não foi possível copiar: {}", exc.strerror or exc))
            return
        self.set_setting("backup_dir", dest)
        self.set_setting("last_backup", __import__("time").time())
        self.toast(trn(n, "Cópia feita: 1 PDF em “{}”.", "Cópia feita: {} PDFs em “{}”.", target.name), "Mostrar",
                   lambda: self.reveal(target))
        self.current().refresh()

    def restore_from(self):
        import backup
        idx = alert(self, "Restaurar de uma cópia",
                    "Escolha a pasta da cópia (ou qualquer pasta com PDFs). Os PDFs voltam para a biblioteca nas "
                    "mesmas pastas; os que já estão aqui não são duplicados. Também dá para escolher um arquivo .zip.",
                    [("Escolher pasta", "default"), ("Escolher .zip", "default"), ("Cancelar", "cancel")])
        if idx is None or idx == 2:
            return
        start = self.setting("backup_dir", str(Path.home()))
        if idx == 0:
            src = QFileDialog.getExistingDirectory(self, "Pasta da cópia", start)
        else:
            src, _ = QFileDialog.getOpenFileName(self, "Arquivo .zip da cópia", start, "ZIP (*.zip)")
        if not src:
            return
        try:
            res = self.run_with_progress("Restaurando…", lambda _p: backup.restore(Path(src), self.lib))
        except Exception as exc:  # noqa: BLE001
            self.show_error(trf("Não foi possível restaurar: {}", exc))
            return
        msg = trn(res.added, "1 PDF restaurado.", "{} PDFs restaurados.")
        if res.skipped:
            msg += " " + trn(res.skipped, "1 já estava na biblioteca.", "{} já estavam na biblioteca.")
        self.toast(msg)

    # --- arquivos vindos do Explorador ("Abrir com", botão direito) ---
    def handle_external(self, open_paths=(), convert_paths=()):
        """PDFs abertos pelo Windows: abre no leitor (sem importar duas vezes). Outros arquivos: converte."""
        import backup
        import convert
        if getattr(self, "lock", None) is not None and self.is_locked:
            # travado: guarda os arquivos e trata depois da senha
            prev = self._pending_external or ([], [])
            self._pending_external = (list(prev[0]) + list(open_paths), list(prev[1]) + list(convert_paths))
            self.showNormal()
            self.raise_()
            self.activateWindow()
            return
        self.showNormal()
        self.raise_()
        self.activateWindow()
        open_paths, convert_paths = self._confirm_network_paths(open_paths, convert_paths)
        import exchange_ui
        envelopes = [p for p in open_paths if exchange_ui.is_envelope(p)]
        if envelopes:
            # 1.23.0: envio cifrado do Got It!: entra na biblioteca pelo cofre (nunca como PDF solto)
            open_paths = [p for p in open_paths if p not in envelopes]
            got = exchange_ui.receive(self, envelopes)
            if got and not open_paths and not convert_paths:
                if len(got) == 1:
                    self.read(got[0])
                else:
                    self.toast(trf("{} PDFs recebidos do Got It! (Sem pasta).", len(got)))
                return
        pdfs = [Path(p) for p in open_paths if str(p).lower().endswith(".pdf") and Path(p).is_file()]
        others = [Path(p) for p in list(open_paths) + list(convert_paths)
                  if convert.is_convertible(p) and Path(p).is_file()]
        opened = None
        outside = [p for p in pdfs if not self.lib.contains(p)]
        move = self.import_move() if outside else False
        if move is None:
            pdfs = [p for p in pdfs if self.lib.contains(p)]
        kept = []
        for p in pdfs:
            same = backup.find_same_file(p, self.lib)
            if same is None:
                res = {}
                if self.attempt(lambda: res.setdefault("items", self.lib.import_files([p], "", bool(move)))) \
                        and res["items"]:
                    same = res["items"][0]
                kept += getattr(self.lib, "import_kept", [])
            opened = same or opened
        self.lib.import_kept = kept
        self._report_kept()
        if others:
            made = self.convert_files(others, "")
            if made and opened is None and len(made) == 1:
                opened = made[0]
                return
        if opened is not None and len(pdfs) == 1:
            self.read(opened)
        elif len(pdfs) > 1:
            self.toast(trf("{} PDFs abertos na biblioteca (Sem pasta).", len(pdfs)))

    def _confirm_network_paths(self, open_paths, convert_paths):
        """
        Arquivos em outro computador da rede (\\\\servidor\\...) só com confirmação: só de conferir se o arquivo
        existe, o Windows já se apresenta àquele computador com as credenciais do usuário.
        """
        import winsys
        hosts = sorted({h for p in list(open_paths) + list(convert_paths) if (h := winsys.network_host(p))})
        if not hosts:
            return list(open_paths), list(convert_paths)
        idx = alert(self, "Abrir arquivos de outro computador?",
                    trf("Estes arquivos estão em outro computador da rede ({}). Abra só se você reconhece "
                        "esse endereço.", ", ".join(hosts)),
                    [("Cancelar", "cancel"), ("Abrir", "default")])
        if idx == 1:
            return list(open_paths), list(convert_paths)
        return ([p for p in open_paths if not winsys.network_host(p)],
                [p for p in convert_paths if not winsys.network_host(p)])

    def refresh_settings(self):
        from screens import SettingsScreen
        self.back()
        self.push(SettingsScreen(self))

    def _swap_library(self, root: str):
        from screens import HomeScreen, SettingsScreen
        import vault
        meta = Path(root) / ".prumo"
        cur = vault.current()
        if vault.Vault.exists(meta) and (cur is None or not cur.unlocked or
                                         cur.keyfile.resolve() != (meta / vault.KEYFILE_NAME).resolve()):
            v = vault.Vault.load(meta / vault.KEYFILE_NAME)
            res = alert(self, "Esta biblioteca tem cofre", "Digite a senha do cofre desta pasta.",
                        [("Cancelar", "cancel"), ("Abrir", "default")], text="", secret=True)
            if not isinstance(res, tuple) or res[0] != 1:
                raise UserError("A biblioteca não foi trocada: o cofre dela continua trancado.")
            import vault_ui
            if vault_ui.unlock_with_password(v, self.settings, res[1]) is not True:
                raise UserError("Senha incorreta. A biblioteca não foi trocada.")
        self.hub.shutdown()
        self.hub.changed.disconnect(self._library_changed)
        self.hub = LibraryHub(Library(root))
        self.hub.changed.connect(self._library_changed)
        self.jobs.hub = self.hub
        while self.stack.count():
            w = self.stack.widget(0)
            self.stack.removeWidget(w)
            w.deleteLater()
        self.push(HomeScreen(self))
        self.push(SettingsScreen(self))

    # --- OCR ---
    def start_ocr(self, item, quiet=False, allow_signed=False):
        if self.jobs.start(item, allow_signed):
            if not quiet and self.jobs.is_busy() and self.jobs.current and self.jobs.current.item_id != item.id:
                self.toast(trf("“{}” entrou na fila do OCR.", item.name))
        elif not quiet:
            self.toast("O OCR deste PDF já está em andamento.")
        self.current().refresh()

    def offer_default_pdf(self, force: bool = False):
        """Convida o usuário a tornar o Prumo o leitor padrão de PDF (a troca em si é feita por ele, no Windows)."""
        import default_app
        if not force and not default_app.should_offer(self.setting):
            return
        import core
        self.set_setting("default_pdf_prompt_version", core.APP_VERSION)
        idx = alert(self, "Abrir PDFs com o Prumo?",
                    "Assim, dois cliques em qualquer PDF abrem no Prumo. O Windows pede que você mesmo escolha: "
                    "vou abrir a página certa dos Ajustes.",
                    [("Agora não", "cancel"), ("Não perguntar de novo", "destructive"), ("Abrir os Ajustes", "default")])
        if idx == 1:
            self.set_setting("default_pdf_prompt", "never")
        elif idx == 2:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl(default_app.settings_uri()))

    def warn_old_install(self):
        """
        Na versão da Store: a cópia instalada antes pelo instalador do site fica parada na versão dela, sem
        correções de segurança, e continua abrindo PDFs se for a escolhida no Windows. Avisa uma vez por versão.
        """
        import default_app
        if not default_app.should_warn_old_install(self.setting):
            return
        import core
        self.set_setting("old_install_warned", core.APP_VERSION)
        version = default_app.old_installer_version() or "?"
        idx = alert(self, "Desinstalar o Prumo antigo?",
                    trf("A versão {} do Prumo, instalada pelo site, continua neste computador. Ela não recebe "
                        "atualizações nem correções de segurança. Desinstalar tira só o programa antigo: os PDFs "
                        "continuam na biblioteca.", version),
                    [("Agora não", "cancel"), ("Abrir Aplicativos instalados", "default")])
        if idx == 1:
            from PySide6.QtCore import QUrl
            from PySide6.QtGui import QDesktopServices
            QDesktopServices.openUrl(QUrl("ms-settings:appsfeatures"))

    def _cancel_ocr(self):
        idx = alert(self, "Cancelar o OCR?", "O arquivo original não muda.",
                    [("Continuar", "cancel"), ("Cancelar OCR", "destructive")])
        if idx == 1:
            self.jobs.cancel_all()

    def _job_progress(self):
        job = self.jobs.current
        if job is None:
            self.banner.hide()
        else:
            self.banner.update_job(job.name, job.stage, job.fraction, len(self.jobs.queue))
        self._place_bottom()

    def _job_finished(self, item_id, status, data):
        item = self.lib.item(item_id)
        name = item.name if item else "PDF"
        if status == "ok":
            result = self.lib.item(data["result_id"])
            review = data.get("review") or []
            msg = trf("OCR concluído: {}", result.name if result else name)
            if review:
                from pdfops import format_ranges
                msg += ". " + trf("Revise as páginas {}.", format_ranges(review))
            self.toast(msg, "Abrir", (lambda: self.open_document(result.id)) if result else None)
        elif status == "nothing":
            self.toast(trf("“{}”: todas as páginas já têm texto. O OCR não foi necessário.", name))
        elif status == "signed" and item is not None:
            idx = alert(self, "PDF com assinatura digital",
                        "Fazer OCR cria uma cópia sem a assinatura digital. O arquivo original continua "
                        "assinado e válido. Fazer o OCR mesmo assim?",
                        [("Cancelar", "cancel"), ("Fazer OCR", "default")])
            if idx == 1:
                self.start_ocr(item, allow_signed=True)
        elif status == "error":
            alert(self, trf("OCR de “{}” não concluído", name), str(data), [("OK", "default")])
        cur = self.current()
        if cur is not None:
            cur.refresh()

    # --- eventos ---
    def _library_changed(self):
        cur = self.current()
        if cur is not None:
            cur.refresh()

    def _theme_changed(self):
        for i in range(self.stack.count()):
            w = self.stack.widget(i)
            if hasattr(w, "refresh") and w is self.current():
                w.refresh()
            w.update()
        self._job_progress()

    def _place_bottom(self):
        self.banner.reposition() if self.banner.isVisible() else None
        offset = self.banner.height() + 10 if self.banner.isVisible() else 0
        if self.toast_w.isVisible():
            self.toast_w.reposition(offset)
            self.toast_w.raise_()

    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._place_bottom()
        if getattr(self, "lock", None) is not None and self.lock.isVisible():
            self.lock.raise_()

    def _first_size(self):
        """Primeira abertura: 1100 × 780, mas nunca maior que a tela (notebooks com tela pequena ou zoom alto)."""
        screen = self.screen() or QGuiApplication.primaryScreen()
        if screen is None:
            self.resize(1100, 780)
            return
        area = screen.availableGeometry()
        w = max(self.minimumWidth(), min(1100, int(area.width() * 0.92)))
        h = max(self.minimumHeight(), min(780, int(area.height() * 0.92)))
        self.resize(w, h)
        self.move(area.x() + (area.width() - w) // 2, area.y() + max(0, (area.height() - h) // 2))

    SYNC_MIN_MS, SYNC_MAX_MS = 20_000, 120_000

    def _sync_tick(self):
        import time
        from ios_kit import BusyOverlay, _Overlay
        busy = any(o.isVisible() for o in self.findChildren(_Overlay)) or \
            any(o.isVisible() for o in self.findChildren(BusyOverlay))
        if self.isVisible() and not self.isMinimized() and not busy:
            t0 = time.perf_counter()
            try:
                self.lib.reload_if_changed()
            except OSError:
                pass
            # Biblioteca grande (ou numa nuvem lenta): confere com menos frequência, para a conferência
            # nunca passar de ~0,5% do tempo. Quando o Prumo volta para a frente, confere na hora.
            spent_ms = (time.perf_counter() - t0) * 1000
            interval = int(min(self.SYNC_MAX_MS, max(self.SYNC_MIN_MS, spent_ms * 200)))
            if not self.isActiveWindow():
                interval = min(self.SYNC_MAX_MS, interval * 3)
            if abs(interval - self._sync_timer.interval()) > 1000:
                self._sync_timer.setInterval(interval)

    def changeEvent(self, e):
        from PySide6.QtCore import QEvent
        if e.type() == QEvent.ActivationChange and self.isActiveWindow():
            # Volta para o Prumo: confere se algo mudou na pasta pelo Explorador.
            self._reload_timer.start()
        super().changeEvent(e)

    def closeEvent(self, e):
        if self.jobs.is_busy():
            idx = alert(self, "OCR em andamento", "Fechar o Prumo PDF cancela o OCR. O arquivo original não muda.",
                        [("Continuar", "cancel"), ("Fechar", "destructive")])
            if idx != 1:
                e.ignore()
                return
            self.jobs.cancel_all()
        self.hub.shutdown()
        self.settings.setValue("geometry", self.saveGeometry())
        e.accept()
