"""
Versão 1.25.0: proteção da tela (capturas de tela, gravações, reuniões por vídeo e Windows Recall).

Pedido do usuário (16/12/2026): liga sozinha ao ligar o cofre, mas pode ser desligada independentemente dele; ao
desligar, pergunta "desligar permanentemente", "desligar por 15 minutos" ou "desligar por 1 hora", para desligar só
durante uma reunião sem ter de lembrar de religar.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fixtures import digital_pdf  # noqa: E402

app = QApplication.instance() or QApplication([])


@pytest.fixture()
def win():
    import ios_theme
    from app_window import MainWindow
    from library import Library
    ios_theme.T.setup("light")
    tmp = Path(tempfile.mkdtemp(prefix="prumo_v125_"))
    root = tmp / "Biblioteca"
    digital_pdf(root / "Laudo.pdf", 1)
    w = MainWindow(QSettings(str(tmp / "s.ini"), QSettings.IniFormat), Library(root, local_dir=tmp / "local"))
    w.resize(1000, 760)
    w.show()
    toasts = []
    w.toast = lambda text, *a, **k: toasts.append(text)
    w._toasts = toasts
    yield w
    deadline = time.time() + 30
    while time.time() < deadline and not all(i.meta.page_count for i in w.lib.items):
        app.processEvents()
    w.hub.shutdown()
    w.close()
    shutil.rmtree(tmp, ignore_errors=True)


def test_default_follows_the_vault(win):
    import vault
    assert not win.capture_chosen(), "sem cofre e sem escolha: desligada"
    v, _code = vault.Vault.create(win.lib.meta_dir, "senha do cofre de teste")
    v.lock()
    assert win.capture_chosen(), "cofre ligado (mesmo trancado) e nunca escolhida: ligada"
    win.set_capture_protection(False)
    assert not win.capture_chosen(), "pode ser desligada independentemente do cofre"


def test_pause_for_15_minutes_and_1_hour(win):
    import app_window
    win.set_capture_protection(True)
    assert win.capture_active()
    for minutes in app_window.CAPTURE_PAUSES:
        win.set_capture_protection(False, minutes)
        until = win.capture_paused_until()
        assert until == pytest.approx(time.time() + 60 * minutes, abs=5)
        assert win.capture_chosen() and not win.capture_active()
        assert win._capture_timer.isActive(), "confere sozinho quando a pausa acaba"
    win.set_capture_protection(True)
    assert win.capture_active() and not win.capture_paused_until()
    assert not win._capture_timer.isActive()


def test_pause_ends_by_itself_even_after_restart(win):
    import app_window
    win.set_capture_protection(False, 15)
    win.set_setting(app_window.CAPTURE_PAUSE_KEY, time.time() - 1)     # a pausa venceu (Prumo fechado no meio)
    win._capture_tick()
    assert win.capture_active()
    assert not win.settings.contains(app_window.CAPTURE_PAUSE_KEY)
    assert "A proteção da tela voltou a valer." in win._toasts


def test_pause_with_a_moved_clock_is_ignored(win):
    import app_window
    win.set_capture_protection(True)
    win.set_setting(app_window.CAPTURE_PAUSE_KEY, time.time() + 30 * 24 * 3600)
    assert win.capture_paused_until() == 0 and win.capture_active()


def test_permanent_off(win):
    win.set_capture_protection(False)
    assert not win.capture_chosen() and not win.capture_paused_until()


def test_turning_the_vault_on_turns_protection_on(win, monkeypatch):
    import vault_ui
    win.set_capture_protection(False)
    monkeypatch.setattr(vault_ui, "bitlocker_on", lambda: None)
    import ios_kit
    monkeypatch.setattr(ios_kit, "alert", lambda *a, **k: 1)
    monkeypatch.setattr(vault_ui, "new_password_sheet", lambda *a, **k: "senha do cofre de teste 2026")
    monkeypatch.setattr(vault_ui, "recovery_key_sheet", lambda *a, **k: None)
    assert vault_ui.enable_vault(win)
    assert win.capture_chosen() and win.capture_active()
    assert any("A proteção da tela também foi ligada" in t for t in win._toasts)


def test_off_dialog_offers_three_choices_in_order(win, monkeypatch):
    import screens
    seen = {}

    def sheet(_app, title, message, actions, *a, **k):
        seen["labels"] = [x[0] for x in actions]
        return 1                                                          # "por 15 minutos"
    monkeypatch.setattr(screens, "action_sheet", sheet)
    win.set_capture_protection(True)
    screens.capture_off_dialog(win)
    assert seen["labels"] == ["Desligar permanentemente", "Desligar por 15 minutos", "Desligar por 1 hora"]
    assert win.capture_paused_until() == pytest.approx(time.time() + 900, abs=5)
    monkeypatch.setattr(screens, "action_sheet", lambda *a, **k: 0)
    screens.capture_off_dialog(win)
    assert not win.capture_chosen()


def test_settings_show_the_state(win):
    import i18n
    import screens
    win.set_capture_protection(False, 60)
    s = screens.SettingsScreen(win)
    win.push(s)
    for _ in range(20):
        app.processEvents()
    from PySide6.QtWidgets import QLabel, QPushButton
    texts = [w.text() for w in s.findChildren(QLabel)] + [b.text() for b in s.findChildren(QPushButton)]
    want = i18n.trf("Proteção da tela: desligada até {}", i18n.fmt_time(win.capture_paused_until()))
    assert any(want in t for t in texts), texts[:40]
    assert any(i18n.tr("Ligar agora") in t for t in texts)
    win.back()


# Os testes rodam com a plataforma "offscreen" do Qt (sem janela de verdade): a afinidade da janela é conferida num
# processo à parte, com a plataforma normal do Windows (como em test_v117.test_windows_native_protections).
_NATIVE = r"""
import ctypes, json, os, sys, tempfile
from ctypes import wintypes
from pathlib import Path
sys.path.insert(0, sys.argv[1])
os.environ["QT_QPA_PLATFORM"] = "windows"
from PySide6.QtCore import QEventLoop, QSettings, QTimer
from PySide6.QtWidgets import QApplication
app = QApplication([])
import ios_theme
ios_theme.T.setup("light")
from app_window import MainWindow
from library import Library
tmp = Path(tempfile.mkdtemp(prefix="prumo_v125_"))
(tmp / "Biblioteca").mkdir()
w = MainWindow(QSettings(str(tmp / "s.ini"), QSettings.IniFormat), Library(tmp / "Biblioteca", local_dir=tmp / "local"))
w.show()

def pump(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()

def affinity():
    aff = wintypes.DWORD(99)
    ok = ctypes.windll.user32.GetWindowDisplayAffinity(wintypes.HWND(int(w.winId())), ctypes.byref(aff))
    return aff.value if ok else -1

pump(400)
out = {}
w.set_capture_protection(True)
out["on"] = affinity()
w.set_capture_protection(False, 15)
out["paused"] = affinity()
w.set_capture_protection(True)
out["back_on"] = affinity()
w.set_capture_protection(False)
out["off"] = affinity()
w.hub.shutdown()
print("RESULT " + json.dumps(out), flush=True)
os._exit(0)
"""


@pytest.mark.skipif(sys.platform != "win32", reason="SetWindowDisplayAffinity é do Windows")
def test_window_affinity_follows_the_pause():
    import json
    import subprocess
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    out = subprocess.run([sys.executable, "-c", _NATIVE, str(ROOT / "app")], capture_output=True, text=True,
                         timeout=180, env=env)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line, out.stdout + out.stderr
    r = json.loads(line[7:])
    assert r["on"] in (0x11, 0x1), r              # fora das capturas (e do Recall)
    assert r["paused"] == 0, r                    # pausada: aparece nas capturas
    assert r["back_on"] in (0x11, 0x1), r
    assert r["off"] == 0, r
