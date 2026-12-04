"""
Versão 1.17.0: endurecimento (etapa 1 do projeto de segurança).

- Variáveis de ambiente de teste (PRUMO_A1_STORE, PRUMO_CERT_NO_UI...) não valem na versão instalada.
- Variáveis do Qt que indicam pastas de DLLs são apagadas; a versão instalada não procura DLLs no PATH e
  recusa DLLs vindas da rede. LibreOffice e Tesseract só de pastas que só administradores mudam.
- Canal da janela única: nome com o SID, só o mesmo usuário, confere o processo do outro lado, mensagem
  limitada e só com caminhos absolutos. Caminhos de rede pedem confirmação.
- Senha de PDF: 12 caracteres ou mais, sem sequências; gerador; cópia fora do histórico do Windows.
- Trava: espera crescente depois de 5 erros, telas escondidas por baixo, trava com o Windows, opção de
  esconder das capturas de tela.
- Conversão pelo Office de arquivo baixado da internet: aviso e confirmação; conversão segura para .docx;
  vínculos externos desligados; LibreOffice num Job Object.
- Restauração de .zip com limite de arquivos e de espaço em disco.
- Montagem: uv com versão e SHA-256 fixos; só a main publica a versão.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import digital_pdf  # noqa: E402

WINDOWS = os.name == "nt"


def _wait(cond, timeout=30.0):
    from PySide6.QtCore import QEventLoop, QTimer
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        loop = QEventLoop()
        QTimer.singleShot(40, loop.quit)
        loop.exec()
    return False


def _gui_window(tmp):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    import ios_theme
    ios_theme.T.setup("light")
    from app_window import MainWindow
    from library import Library
    lib_root = tmp / "Biblioteca"
    lib_root.mkdir()
    digital_pdf(lib_root / "Laudo.pdf", 2)
    w = MainWindow(QSettings(str(tmp / "s.ini"), QSettings.IniFormat), Library(lib_root, local_dir=tmp / "local"))
    w.resize(1000, 760)
    w.show()
    return w


@pytest.fixture
def release(monkeypatch):
    """Simula a versão montada (PrumoPDF.exe)."""
    import hardening
    monkeypatch.setattr(hardening, "is_release", lambda: True)
    return hardening


# --- variáveis de teste ----------------------------------------------------------------------------

def test_test_env_reads_environment_only_outside_release(monkeypatch):
    import hardening
    monkeypatch.setenv("PRUMO_CERT_NO_UI", "1")
    assert hardening.test_env("PRUMO_CERT_NO_UI") == "1"
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    assert hardening.is_release()
    assert hardening.test_env("PRUMO_CERT_NO_UI") is None
    hardening.set_internal("PRUMO_CERT_NO_UI", "1")          # ajuste do próprio Prumo (demonstração) vale
    try:
        assert hardening.test_env("PRUMO_CERT_NO_UI") == "1"
    finally:
        hardening.set_internal("PRUMO_CERT_NO_UI", None)
    with pytest.raises(KeyError):
        hardening.test_env("PATH")


def test_release_ignores_certificate_downgrade_variables(tmp_path, monkeypatch, release):
    import demo
    import signing
    import wincert
    for k, v in (("PRUMO_A1_STORE", "file"), ("PRUMO_CERT_NO_UI", "1"), ("PRUMO_CERT_NO_TPM", "1"),
                 ("PRUMO_CERT_DIR", str(tmp_path / "outra"))):
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(wincert, "available", lambda: True)
    assert signing.store_mode() == "windows"
    monkeypatch.setattr(signing, "cert_dir", lambda: tmp_path / "certs")
    seen = {}

    def fake_import(data, password, protect=True, hwnd=None, use_tpm=True, title="", description=""):
        seen.update(protect=protect, use_tpm=use_tpm)
        return wincert.Imported("AB" * 20, "chave", "Microsoft Platform Crypto Provider", True, True)
    monkeypatch.setattr(wincert, "import_pfx", fake_import)
    signing.import_a1_windows(demo.demo_pfx("ANA:12345678909", "s3nha"), "s3nha")
    assert seen == {"protect": True, "use_tpm": True}
    assert not (tmp_path / "outra").exists()


def test_release_ignores_packaging_and_prompt_variables(monkeypatch, release):
    import default_app
    monkeypatch.setenv("PRUMO_FORCE_PACKAGED", "1")
    monkeypatch.setenv("PRUMO_NO_PROMPTS", "1")
    assert default_app.is_packaged() is ("\\windowsapps\\" in str(Path(sys.executable).resolve()).lower())


# --- código de fora ------------------------------------------------------------------------------

def test_qt_plugin_variables_are_removed(tmp_path, monkeypatch):
    import hardening
    env = {"QT_QPA_PLATFORM_PLUGIN_PATH": str(tmp_path), "QML2_IMPORT_PATH": str(tmp_path), "OUTRA": "x"}
    removed = hardening.clean_qt_environment(env)
    assert set(removed) == {"QT_QPA_PLATFORM_PLUGIN_PATH", "QML2_IMPORT_PATH"} and env == {"OUTRA": "x"}
    plugins = tmp_path / "PySide6" / "plugins"
    plugins.mkdir(parents=True)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    env = {"QT_PLUGIN_PATH": str(tmp_path / "malicioso")}
    hardening.clean_qt_environment(env)
    assert env["QT_PLUGIN_PATH"] == str(plugins)


def test_release_finds_tesseract_only_inside_the_package(tmp_path, monkeypatch, release):
    import core
    fake = tmp_path / ("tesseract.exe" if WINDOWS else "tesseract")
    fake.write_text("x")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setattr(core, "bundled_tesseract_dir", lambda: None)
    assert core.find_tesseract() is None


def test_release_finds_libreoffice_only_where_admins_write(tmp_path, monkeypatch, release):
    import convert
    import winsys
    fake = tmp_path / ("soffice.exe" if WINDOWS else "soffice")
    fake.write_text("x")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.setattr(winsys, "hklm_values", lambda *a, **k: [])
    monkeypatch.setattr(winsys, "program_files_dirs", lambda: (tmp_path / "Arquivos de Programas",))
    assert convert.find_libreoffice() is None
    real = tmp_path / "Arquivos de Programas" / "LibreOffice" / "program" / "soffice.exe"
    real.parent.mkdir(parents=True)
    real.write_text("x")
    assert convert.find_libreoffice() == real


@pytest.mark.skipif(not WINDOWS, reason="pastas do Windows")
def test_program_files_ignores_a_user_variable(tmp_path, monkeypatch):
    import winsys
    winsys.program_files_dirs.cache_clear()
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.setenv("ProgramW6432", str(tmp_path))
    try:
        dirs = winsys.program_files_dirs()
        assert dirs and all(Path(d) != tmp_path for d in dirs)
    finally:
        winsys.program_files_dirs.cache_clear()


@pytest.mark.skipif(not WINDOWS, reason="proteções do Windows")
def test_libraries_still_load_with_restricted_dll_search():
    """Como na versão montada: sem o PATH na busca de DLLs, tudo o que o Prumo usa continua carregando."""
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import hardening; "
            "assert hardening._restrict_dll_search(); assert hardening._image_load_policy(); "
            "import os; os.environ['QT_QPA_PLATFORM'] = 'offscreen'; "
            "from PySide6.QtWidgets import QApplication; from PySide6 import QtNetwork, QtSvg; a = QApplication([]); "
            "import pypdfium2, pikepdf, PIL.Image, pillow_heif, onnxruntime, fpdf, mammoth, pyhanko; "
            "print('CARREGOU')")
    out = subprocess.run([sys.executable, "-c", code, str(ROOT / "app")], capture_output=True, text=True,
                         timeout=240)
    assert "CARREGOU" in out.stdout, out.stdout + out.stderr


# --- canal da janela única ---------------------------------------------------------------------

def test_channel_message_keeps_only_absolute_paths():
    import main
    root = "C:\\" if WINDOWS else "/"
    good = os.path.join(root, "pasta", "a.pdf")
    msg = main.clean_message({"open": [good, "relativo.pdf", 3, None, "x\0y"], "convert": "não é lista",
                              "outra": [good]})
    assert msg == {"open": [good], "convert": []}
    assert main.clean_message(["lista"]) == {"open": [], "convert": []}
    many = main.clean_message({"open": [good] * (main.MAX_PATHS + 50)})
    assert len(many["open"]) == main.MAX_PATHS


def test_network_host():
    import winsys
    assert winsys.network_host(r"C:\Users\ana\a.pdf") is None
    assert winsys.network_host(r"\\?\C:\Users\ana\a.pdf") is None
    assert winsys.network_host(r"\\servidor\pasta\a.pdf") == "servidor"
    assert winsys.network_host("//servidor/pasta/a.pdf") == "servidor"
    assert winsys.network_host(r"\\?\UNC\outro\pasta\a.pdf") == "outro"


def test_network_paths_need_confirmation(tmp_path, monkeypatch):
    import app_window
    w = _gui_window(tmp_path)
    try:
        answers = []
        monkeypatch.setattr(app_window, "alert", lambda *a, **k: answers.append(a[1]) or 0)   # Cancelar
        local = str(tmp_path / "a.pdf")
        o, c = w._confirm_network_paths([local, r"\\servidor\pasta\b.pdf"], [r"\\servidor\pasta\c.docx"])
        assert answers and o == [local] and c == []
        monkeypatch.setattr(app_window, "alert", lambda *a, **k: 1)                            # Abrir
        o, c = w._confirm_network_paths([r"\\servidor\pasta\b.pdf"], [])
        assert o == [r"\\servidor\pasta\b.pdf"]
        answers.clear()
        monkeypatch.setattr(app_window, "alert", lambda *a, **k: answers.append(a[1]) or 0)
        assert w._confirm_network_paths([local], []) == ([local], []) and not answers, "local: sem pergunta"
    finally:
        w.hub.shutdown()
        w.close()


@pytest.mark.skipif(not WINDOWS, reason="named pipes do Windows")
def test_channel_name_uses_the_sid_and_peer_is_checked():
    import main
    import winsec
    sid = winsec.current_user_sid()
    assert sid and sid.startswith("S-1-") and main._server_name() == f"PrumoPDF-{sid}"
    sid2, image = winsec.process_info(os.getpid())
    assert sid2 == sid and image and Path(image).is_file()


_PS_SQUAT = r"""
$s = New-Object System.IO.Pipes.NamedPipeServerStream($env:PRUMO_PIPE, 'InOut', 4)
Set-Content -Path $env:PRUMO_READY -Value 'pronto'
$s.WaitForConnection()
$r = New-Object System.IO.StreamReader($s)
$t = $r.ReadLineAsync()
[void]$t.Wait(4000)
$got = if ($t.IsCompleted) { $t.Result } else { '' }
Set-Content -Path $env:PRUMO_GOT -Value ("[" + $got + "]")
"""


@pytest.mark.skipif(not WINDOWS, reason="named pipes do Windows")
def test_files_are_not_delivered_to_a_channel_created_by_another_program(tmp_path):
    """Outro programa cria o canal com o nome do Prumo antes dele: os caminhos não são entregues."""
    import main
    import winsys
    ready, got = tmp_path / "ready.txt", tmp_path / "got.txt"
    env = dict(os.environ, PRUMO_PIPE=main._server_name(), PRUMO_READY=str(ready), PRUMO_GOT=str(got))
    ps = subprocess.Popen([winsys.powershell(), "-NoProfile", "-NonInteractive", "-Command", _PS_SQUAT], env=env)
    try:
        end = time.time() + 30
        while not ready.exists() and time.time() < end:
            time.sleep(0.2)
        assert ready.exists()
        secret = str(tmp_path / "Contestação - Fulano.pdf")
        code = ("import sys, json; sys.path.insert(0, sys.argv[1]); "
                "from PySide6.QtCore import QCoreApplication; app = QCoreApplication([]); "
                "import main; print('ENVIADO' if main._send_to_running(json.loads(sys.argv[2])) else 'RECUSOU')")
        out = subprocess.run([sys.executable, "-c", code, str(ROOT / "app"),
                              json.dumps({"open": [secret], "convert": []})],
                             capture_output=True, text=True, timeout=60)
        assert "RECUSOU" in out.stdout, out.stdout + out.stderr
        ps.wait(timeout=30)
        assert "Fulano" not in (got.read_text(encoding="utf-8", errors="ignore") if got.exists() else "")
    finally:
        if ps.poll() is None:
            ps.kill()


_PS_CLIENT = r"""
$c = New-Object System.IO.Pipes.NamedPipeClientStream('.', $env:PRUMO_PIPE, 'InOut')
$c.Connect(5000)
$w = New-Object System.IO.StreamWriter($c)
$w.WriteLine($env:PRUMO_MSG)
$w.Flush()
Start-Sleep -Milliseconds 1500
$c.Dispose()
"""


@pytest.mark.skipif(not WINDOWS, reason="named pipes do Windows")
def test_window_ignores_messages_from_another_program(tmp_path):
    import main
    import winsys
    w = _gui_window(tmp_path)
    server = None
    try:
        server = main.start_instance_server(w, delay_ms=50)
        assert server.isListening()
        other = digital_pdf(tmp_path / "Downloads" / "Intruso.pdf", 1)
        env = dict(os.environ, PRUMO_PIPE=main._server_name(),
                   PRUMO_MSG=json.dumps({"open": [str(other)], "convert": []}))
        ps = subprocess.Popen([winsys.powershell(), "-NoProfile", "-NonInteractive", "-Command", _PS_CLIENT],
                              env=env)
        _wait(lambda: ps.poll() is not None, 30)
        _wait(lambda: False, 2)
        assert [i.name for i in w.lib.items] == ["Laudo"], "o PowerShell não é o PrumoPDF.exe"
    finally:
        if server is not None:
            server.close()
        w.hub.shutdown()
        w.close()


# --- senha de PDF ------------------------------------------------------------------------------

def test_pdf_password_rules():
    import passwords
    assert passwords.problem("Sigilo#2026") is not None                 # 11 caracteres
    assert passwords.problem("123456789012") is not None                # só números
    assert passwords.problem("aaaaaaaaaaab") is not None                # repetitiva
    assert passwords.problem("Caso-abcdef-ana") is not None             # sequência
    assert passwords.problem("Caso-qwerty!X9") is not None              # teclado
    assert passwords.problem("Caso2026!Ana") is None
    assert passwords.problem("cavalo bateria grampo") is None


def test_generated_password():
    import re

    import passwords
    seen = {passwords.generate() for _ in range(200)}
    assert len(seen) == 200
    for pw in seen:
        assert re.fullmatch(r"[a-z2-9]{5}(-[a-z2-9]{5}){3}", pw) and passwords.problem(pw) is None
        assert not set(pw) & set("01ilo")


def test_protect_dialog_requires_strong_password_and_generates_one(tmp_path):
    import screens
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QLineEdit

    from ios_kit import PrimaryButton, SheetOverlay, TextButton
    w = _gui_window(tmp_path)
    try:
        assert _wait(lambda: len(w.lib.items) == 1 and w.lib.items[0].meta.signature)
        item = w.lib.items[0]
        result = {}

        def step():
            ov = next((o for o in w.findChildren(SheetOverlay) if o.isVisible()), None)
            if ov is None:
                QTimer.singleShot(100, step)
                return
            fields = ov.findChildren(QLineEdit)
            btn = next(b for b in ov.findChildren(PrimaryButton) if b.title == "Proteger")
            for e in fields:
                e.setText("Sigilo#2026")
            result["weak_enabled"] = btn.isEnabled()
            next(b for b in ov.findChildren(TextButton) if b.title == "Gerar senha").click()
            result["generated"] = [e.text() for e in fields]
            result["strong_enabled"] = btn.isEnabled()
            ov.done(None)
        QTimer.singleShot(300, step)
        screens.protect_dialog(w, item)
        assert result["weak_enabled"] is False
        a, b = result["generated"]
        assert a == b and len(a) == 23 and result["strong_enabled"] is True
    finally:
        w.hub.shutdown()
        w.close()


# --- trava -----------------------------------------------------------------------------------------

def test_lock_waits_after_five_wrong_tries_and_hides_screens(tmp_path, monkeypatch):
    w = _gui_window(tmp_path)
    try:
        w.set_lock_password("senha-do-prumo")
        w.lock_now()
        assert w.is_locked and w.stack.isHidden()
        clock = [1_000_000.0]
        monkeypatch.setattr(time, "time", lambda: clock[0])
        for _ in range(4):
            assert w._try_unlock("errada") is False
        msg = w._try_unlock("errada")
        assert isinstance(msg, str) and "5" in msg
        assert isinstance(w._try_unlock("senha-do-prumo"), str), "durante a espera nem a certa entra"
        clock[0] += 6
        msg = w._try_unlock("errada")                    # 6º erro: espera dobra
        assert isinstance(msg, str) and "10" in msg
        clock[0] += 11
        w.lock.field.setText("senha-do-prumo")
        w.lock._try()
        assert not w.is_locked and w.stack.isVisible()
        assert int(w.setting("app_lock_failures", 0)) == 0
    finally:
        w.set_lock_password(None)
        w.hub.shutdown()
        w.close()


# Os testes rodam com a plataforma "offscreen" do Qt (sem janelas de verdade). O que depende de janela, mensagens
# e área de transferência do Windows roda num processo à parte, com a plataforma normal do Windows.
_NATIVE = r"""
import ctypes, json, os, sys, time, tempfile
from ctypes import wintypes
from pathlib import Path
sys.path.insert(0, sys.argv[1])
os.environ["QT_QPA_PLATFORM"] = "windows"
from PySide6.QtCore import QEventLoop, QSettings, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtWidgets import QApplication
app = QApplication([])
import ios_theme
ios_theme.T.setup("light")
from app_window import MainWindow
from library import Library
tmp = Path(tempfile.mkdtemp(prefix="prumo_native_"))
(tmp / "Biblioteca").mkdir()
w = MainWindow(QSettings(str(tmp / "s.ini"), QSettings.IniFormat), Library(tmp / "Biblioteca", local_dir=tmp / "local"))
w.show()

def pump(ms):
    end = time.time() + ms / 1000
    while time.time() < end:
        loop = QEventLoop(); QTimer.singleShot(20, loop.quit); loop.exec()

pump(500)
out = {}
hwnd = wintypes.HWND(int(w.winId()))
out["wts_registered"] = getattr(w, "_wts_hwnd", None) == int(w.winId())
w.set_lock_password("senha-do-prumo")
ctypes.windll.user32.SendMessageW(hwnd, 0x02B1, 0x7, 0)          # WM_WTSSESSION_CHANGE, WTS_SESSION_LOCK
pump(500)
out["locked_with_windows"] = w.is_locked
aff = wintypes.DWORD(99)
w.set_setting("hide_from_capture", "true")
out["capture_applied"] = w.apply_capture_protection()
ctypes.windll.user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(aff))
out["affinity_on"] = aff.value
w.set_setting("hide_from_capture", "false")
w.apply_capture_protection()
ctypes.windll.user32.GetWindowDisplayAffinity(hwnd, ctypes.byref(aff))
out["affinity_off"] = aff.value
import passwords
passwords.copy_secret("hb7kq-3mzra-tw9pe-xc4nd", clear_after_ms=800)
pump(200)
cb = QGuiApplication.clipboard()
out["clipboard_text"] = cb.text()
fmt = ctypes.windll.user32.RegisterClipboardFormatW("CanIncludeInClipboardHistory")
out["history_flag"] = bool(ctypes.windll.user32.IsClipboardFormatAvailable(fmt))
fmt = ctypes.windll.user32.RegisterClipboardFormatW("CanUploadToCloudClipboard")
out["cloud_flag"] = bool(ctypes.windll.user32.IsClipboardFormatAvailable(fmt))
pump(1500)
out["clipboard_after"] = cb.text()
w.set_lock_password(None)
w.hub.shutdown()
print("RESULT " + json.dumps(out), flush=True)   # os._exit não esvazia o buffer da saída
os._exit(0)
"""


@pytest.mark.skipif(not WINDOWS, reason="janela, mensagens e área de transferência do Windows")
def test_windows_native_protections():
    env = dict(os.environ)
    env.pop("QT_QPA_PLATFORM", None)
    out = subprocess.run([sys.executable, "-c", _NATIVE, str(ROOT / "app")], capture_output=True, text=True,
                         timeout=180, env=env)
    line = next((ln for ln in out.stdout.splitlines() if ln.startswith("RESULT ")), None)
    assert line, out.stdout + out.stderr
    r = json.loads(line[7:])
    assert r["wts_registered"] and r["locked_with_windows"], r
    assert r["capture_applied"] and r["affinity_on"] in (0x11, 0x1) and r["affinity_off"] == 0, r
    assert r["clipboard_text"] == "hb7kq-3mzra-tw9pe-xc4nd" and r["history_flag"] and r["cloud_flag"], r
    assert r["clipboard_after"] == "", r


# --- conversões ----------------------------------------------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="fluxos NTFS")
def test_mark_of_the_web(tmp_path):
    import convert
    f = tmp_path / "anexo.docx"
    f.write_bytes(b"x")
    assert not convert.from_internet(f)
    with open(f"{f}:Zone.Identifier", "w", encoding="utf-8") as zi:
        zi.write("[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://example.com/anexo.docx\r\n")
    assert convert.from_internet(f)
    with open(f"{f}:Zone.Identifier", "w", encoding="utf-8") as zi:
        zi.write("[ZoneTransfer]\r\nZoneId=1\r\n")
    assert not convert.from_internet(f)


def test_safe_conversion_never_opens_office(tmp_path, monkeypatch):
    import convert
    calls = []
    monkeypatch.setattr(convert, "office_app_for", lambda p: "Word.Application")
    monkeypatch.setattr(convert, "office_to_pdf", lambda *a, **k: calls.append(a))
    monkeypatch.setattr(convert, "docx_simplified", lambda src, dest: dest.write_bytes(b"%PDF-1.4\n"))
    doc = tmp_path / "Petição.docx"
    doc.write_bytes(b"x")
    xls = tmp_path / "Planilha.xlsx"
    xls.write_bytes(b"x")
    res = convert.convert([doc, xls], work_dir=tmp_path / "w", safe_only={str(doc), str(xls)})
    assert not calls, "o Office não foi chamado"
    assert res.simplified == ["Petição.docx"] and [n for n, _m in res.failed] == ["Planilha.xlsx"]


def test_downloaded_office_file_asks_before_converting(tmp_path, monkeypatch):
    import app_window
    import convert
    w = _gui_window(tmp_path)
    try:
        monkeypatch.setattr(convert, "needs_office_app", lambda p: True)
        monkeypatch.setattr(convert, "from_internet", lambda p: Path(p).name.startswith("baixado"))
        a, b, c = tmp_path / "baixado.docx", tmp_path / "local.docx", tmp_path / "baixado.xlsx"
        for answer, expect in ((0, ([b], set())), (1, ([a, b], set())), (2, ([a, b], {str(a)}))):
            monkeypatch.setattr(app_window, "alert", lambda *x, _ans=answer, **k: _ans)
            assert w._confirm_internet_office([a, b]) == expect
        buttons = []
        monkeypatch.setattr(app_window, "alert", lambda *x, **k: buttons.append([t for t, _r in x[3]]) or 0)
        w._confirm_internet_office([c])
        assert "Conversão segura" not in buttons[0], "só .docx tem conversão sem o Office"
    finally:
        w.hub.shutdown()
        w.close()


def test_office_scripts_turn_off_external_links():
    import convert
    assert "UpdateLinksAtOpen = $false" in convert._PS["Word.Application"]
    assert "AskToUpdateLinks = $false" in convert._PS["Excel.Application"]
    xcu = convert.LO_NO_MACROS
    assert 'Office.Writer/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>2<' in xcu.replace("\\\n", "")
    assert 'Office.Calc/Content/Update"><prop oor:name="Link" oor:op="fuse"><value>1<' in xcu.replace("\\\n", "")
    assert "BlockUntrustedRefererLinks" in xcu


@pytest.mark.skipif(not WINDOWS, reason="PowerShell do Windows")
def test_office_scripts_parse_in_powershell():
    import convert
    import winsys
    check = (r"$e = $null; [void][System.Management.Automation.Language.Parser]::ParseInput($env:PRUMO_SCRIPT, "
             r"[ref]$null, [ref]$e); if ($e.Count) { $e | ForEach-Object { $_.Message }; exit 1 } else { 'OK' }")
    for progid, script in convert._PS.items():
        out = subprocess.run([winsys.powershell(), "-NoProfile", "-NonInteractive", "-Command", check],
                             env=dict(os.environ, PRUMO_SCRIPT=script), capture_output=True, text=True, timeout=60)
        assert out.returncode == 0 and "OK" in out.stdout, f"{progid}: {out.stdout}{out.stderr}"


@pytest.mark.skipif(not WINDOWS, reason="Job Object do Windows")
def test_job_object_kills_the_whole_process_tree_on_timeout(tmp_path):
    import ctypes

    import winsys
    pid_file = tmp_path / "child.txt"
    code = ("import subprocess, sys, time; "
            "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)']); "
            f"open(r'{pid_file}', 'w').write(str(c.pid)); time.sleep(120)")
    with pytest.raises(subprocess.TimeoutExpired):
        winsys.run_in_job([sys.executable, "-c", code], 6, capture_output=True)
    child = int(pid_file.read_text())
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(0x1000, False, child)            # PROCESS_QUERY_LIMITED_INFORMATION
    if h:
        try:
            code_ = ctypes.c_ulong()
            k32.GetExitCodeProcess(h, ctypes.byref(code_))
            assert code_.value != 259, "o processo filho continuou rodando"   # STILL_ACTIVE
        finally:
            k32.CloseHandle(h)


# --- restauração de .zip ---------------------------------------------------------------------------

def test_zip_restore_limits(tmp_path, monkeypatch):
    import shutil as _sh

    import backup
    from pdfops import UserError
    z = tmp_path / "copia.zip"
    with zipfile.ZipFile(z, "w") as zf:
        for n in range(3):
            zf.writestr(f"Prumo PDF/doc{n}.pdf", b"%PDF-1.4\n" + b"0" * 1000)
        zf.writestr("Prumo PDF/leia.txt", b"x" * 10)
    out = backup._extract_zip(z)
    assert sorted(p.name for p in out.rglob("*.pdf")) == ["doc0.pdf", "doc1.pdf", "doc2.pdf"]
    _sh.rmtree(out)
    monkeypatch.setattr(backup, "ZIP_MAX_FILES", 2)
    with pytest.raises(UserError):
        backup._extract_zip(z)
    monkeypatch.setattr(backup, "ZIP_MAX_FILES", 100)
    monkeypatch.setattr(backup.shutil, "disk_usage", lambda p: _sh._ntuple_diskusage(10, 10, 100))
    with pytest.raises(UserError):
        backup._extract_zip(z)


# --- montagem --------------------------------------------------------------------------------------

def test_build_does_not_run_unverified_scripts_and_only_main_publishes():
    build = (ROOT / "build" / "build.ps1").read_text(encoding="utf-8")
    assert "| iex" not in build and "Invoke-Expression" not in build
    assert "$uvSha256" in build and "Get-FileHash $uvZip" in build
    wf = (ROOT / ".github" / "workflows" / "windows.yml").read_text(encoding="utf-8")
    # 1.20.0: nenhuma montagem publica instalador (distribuição só pela Microsoft Store; ver test_v120)
    assert "gh release create" not in wf
    audit = (ROOT / ".github" / "workflows" / "auditoria.yml").read_text(encoding="utf-8")
    assert "pip-audit" in audit and "contents: read" in audit
    for f in (ROOT / ".github" / "workflows").glob("*.yml"):
        for line in f.read_text(encoding="utf-8").splitlines():
            if line.strip().startswith(("- uses:", "uses:")):
                assert "@" in line and len(line.split("@")[1].split()[0]) == 40, f"{f.name}: {line.strip()}"
