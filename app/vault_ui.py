"""
Telas do cofre (1.19.0): oferecer, criar, mostrar a chave de recuperação, destrancar, recuperar, trocar a senha.

O cofre em si fica em vault.py; a biblioteca cifrada, em library.py (migrate_to_vault). Aqui só a conversa
com o usuário. Regras que valem aqui:
- Senha e chave de recuperação perdidas significam documentos perdidos: os avisos dizem isso com todas as
  letras e orientam guardar as duas num gerenciador de senhas, com a chave também impressa.
- O Prumo do iPhone abre o mesmo cofre (versão 1.17.0 ou mais nova), com a mesma senha.
- Tentativas erradas seguem a mesma espera crescente da trava (5 livres; depois 5 s, 10 s... até 5 min).
"""

from __future__ import annotations

import time
from pathlib import Path

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import (QApplication, QCheckBox, QHBoxLayout, QLabel, QLineEdit, QVBoxLayout, QWidget)

import vault
from i18n import tr, trf

FREE_TRIES, FIRST_WAIT, MAX_WAIT = 5, 5, 300
PASSWORD_RECHECK_DAYS = 30


# --- Espera depois de erros (a mesma regra da trava do Prumo) --------------------------------------------

def throttled(settings, attempt):
    """attempt() → bool. Devolve True, False ou o texto da espera (contagem guardada nos ajustes)."""
    now = time.time()
    until = float(settings.value("app_lock_wait_until", 0) or 0)
    if now < until:
        return trf("Muitas tentativas. Tente de novo em {} s.", int(until - now) + 1)
    QApplication.setOverrideCursor(Qt.WaitCursor)        # a senha passa pelo Argon2id: meio segundo
    try:
        ok = attempt()
    finally:
        QApplication.restoreOverrideCursor()
    if ok:
        settings.setValue("app_lock_failures", 0)
        settings.setValue("app_lock_wait_until", 0)
        return True
    fails = int(settings.value("app_lock_failures", 0) or 0) + 1
    settings.setValue("app_lock_failures", fails)
    if fails >= FREE_TRIES:
        wait = min(MAX_WAIT, FIRST_WAIT * 2 ** (fails - FREE_TRIES))
        settings.setValue("app_lock_wait_until", now + wait)
        return trf("Senha incorreta. Aguarde {} s para tentar de novo.", wait)
    return False


def unlock_with_password(v: vault.Vault, settings, password: str):
    def attempt():
        try:
            return v.unlock_password(password)
        except vault.VaultError:
            return False
    result = throttled(settings, attempt)
    if result is True:
        vault.set_current(v)
        settings.setValue("vault_password_checked", time.time())
    return result


# --- Peças das telas -----------------------------------------------------------------------------------

def _password_fields(card, first="Senha do cofre", second="Repita a senha"):
    from ios_kit import Label, TextButton
    pw1, pw2 = QLineEdit(), QLineEdit()
    for e, ph in ((pw1, first), (pw2, second)):
        e.setEchoMode(QLineEdit.Password)
        e.setPlaceholderText(tr(ph))
        card.lay.addWidget(e)
    show = QCheckBox(tr("Mostrar a senha"))
    show.toggled.connect(lambda on: [e.setEchoMode(QLineEdit.Normal if on else QLineEdit.Password) for e in (pw1, pw2)])
    gen = TextButton(tr("Gerar senha"))
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.addWidget(show)
    row.addStretch(1)
    row.addWidget(gen)
    card.lay.addLayout(row)
    info = Label("", 13, 500, "red")
    card.lay.addWidget(info)

    def generate():
        import passwords
        pw = passwords.generate()
        pw1.setText(pw)
        pw2.setText(pw)
        show.setChecked(True)
        passwords.copy_secret(pw)
    gen.clicked.connect(generate)
    return pw1, pw2, info


def new_password_sheet(window, title: str, intro: str, current: vault.Vault | None = None) -> str | None:
    """Pede uma senha nova (duas vezes, com as regras do Prumo). Com `current`, pede antes a senha atual."""
    from ios_kit import Label, PrimaryButton, SheetOverlay, TileCard, sheet_header
    ov = SheetOverlay(window, 460)
    sheet_header(ov, title, scroll=True)
    card = TileCard()
    card.lay.setSpacing(8)
    card.lay.addWidget(Label(intro, 13, 400, "secondary"))
    old = None
    if current is not None:
        old = QLineEdit()
        old.setEchoMode(QLineEdit.Password)
        old.setPlaceholderText(tr("Senha atual do cofre"))
        card.lay.addWidget(old)
    pw1, pw2, info = _password_fields(card, "Senha nova", "Repita a senha nova")
    card.lay.addWidget(Label("Guarde a senha num gerenciador de senhas (Senhas do iCloud, do Google, Bitwarden, "
                             "1Password). Sem a senha e sem a chave de recuperação, ninguém abre os documentos, "
                             "nem a Color Software.", 13, 500, "orange"))
    wrap = QVBoxLayout()
    wrap.setContentsMargins(16, 4, 16, 16)
    wrap.addWidget(card)
    btn = PrimaryButton("Continuar", "blue")
    btn.setEnabled(False)
    wrap.addWidget(btn)
    ov.lay.addLayout(wrap)
    ov.focus_widget = old or pw1

    def check():
        import passwords
        a, b = pw1.text(), pw2.text()
        msg = passwords.problem(a) if a else None
        if not msg and b and a != b:
            msg = "As senhas não são iguais."
        info.setText(tr(msg) if msg else "")
        btn.setEnabled(bool(a) and a == b and msg is None and (old is None or bool(old.text())))
    for e in (pw1, pw2) + ((old,) if old is not None else ()):
        e.textChanged.connect(check)

    def confirm():
        if old is not None:
            QApplication.setOverrideCursor(Qt.WaitCursor)
            try:
                test = vault.Vault.load(current.keyfile)
                ok = test.unlock_password(old.text())
                test.lock()
            finally:
                QApplication.restoreOverrideCursor()
            if not ok:
                info.setText(tr("A senha atual não confere."))
                return
        ov.done(True)
    btn.clicked.connect(confirm)
    pw2.returnPressed.connect(lambda: btn.isEnabled() and confirm())
    if not ov.run():
        return None
    return pw1.text()


def recovery_key_sheet(window, code: str) -> None:
    """Mostra a chave de recuperação uma vez, com Copiar e Imprimir. Só fecha depois de confirmar que foi guardada."""
    from ios_kit import Label, PrimaryButton, SheetOverlay, TextButton, TileCard, sheet_header
    from ios_theme import font
    ov = SheetOverlay(window, 520)
    sheet_header(ov, "Chave de recuperação", cancel="Fechar", scroll=True)
    card = TileCard()
    card.lay.setSpacing(10)
    card.lay.addWidget(Label("Esta chave abre o cofre se você esquecer a senha. Ela aparece só agora: guarde-a "
                             "no seu gerenciador de senhas e imprima uma cópia para guardar fora do computador.",
                             13.5))
    key = QLabel(code)
    key.setTextInteractionFlags(Qt.TextSelectableByMouse)
    key.setAlignment(Qt.AlignCenter)
    key.setWordWrap(True)
    f = font(19, 600)
    f.setFamily("Consolas")
    key.setFont(f)
    card.lay.addWidget(key)
    row = QHBoxLayout()
    copy_b, print_b = TextButton(tr("Copiar")), TextButton(tr("Imprimir"))
    row.addWidget(copy_b)
    row.addWidget(print_b)
    row.addStretch(1)
    card.lay.addLayout(row)
    note = Label("", 13, 500, "green")
    card.lay.addWidget(note)

    def copy():
        import passwords
        passwords.copy_secret(code)
        note.setText(tr("Chave copiada. Cole no gerenciador de senhas; a cópia some da área de transferência em 1 minuto."))

    def print_key():
        from PySide6.QtGui import QTextDocument
        from PySide6.QtPrintSupport import QPrintDialog, QPrinter
        printer = QPrinter()
        if QPrintDialog(printer, window).exec():
            doc = QTextDocument()
            doc.setHtml("<h2>{}</h2><p>{}</p><p style='font-family:Consolas;font-size:18pt'>{}</p><p>{}</p>".format(
                tr("Prumo PDF - chave de recuperação do cofre"),
                tr("Guarde esta folha num lugar seguro, fora do computador."), code,
                trf("Cofre {}, criado em {}.", vault.current().vault_id[:8] if vault.current() else "",
                    time.strftime("%Y-%m-%d"))))
            doc.print_(printer)
    copy_b.clicked.connect(copy)
    print_b.clicked.connect(print_key)
    saved = QCheckBox(tr("Guardei a chave num lugar seguro"))
    card.lay.addWidget(saved)
    wrap = QVBoxLayout()
    wrap.setContentsMargins(16, 4, 16, 16)
    wrap.addWidget(card)
    btn = PrimaryButton("Concluir", "blue")
    btn.setEnabled(False)
    saved.toggled.connect(btn.setEnabled)
    btn.clicked.connect(lambda: ov.done(True))
    wrap.addWidget(btn)
    ov.lay.addLayout(wrap)
    from ios_kit import alert
    if not ov.run() or not saved.isChecked():
        alert(window, "Guarde a chave de recuperação",
              "Sem ela, perder a senha significa perder os documentos. Se não deu para guardar agora, gere outra "
              "em Ajustes › Cofre › Nova chave de recuperação.", [("OK", "default")])


def recovery_sheet(window, v: vault.Vault, settings) -> bool:
    """Esqueci a senha: abre com a chave de recuperação e cria uma senha nova."""
    from ios_kit import Label, PrimaryButton, SheetOverlay, TileCard, sheet_header
    ov = SheetOverlay(window, 460)
    sheet_header(ov, "Abrir com a chave de recuperação")
    card = TileCard()
    card.lay.addWidget(Label("Digite a chave de recuperação que o Prumo mostrou ao criar o cofre (36 letras e "
                             "números, em 9 grupos de 4). Depois, crie uma senha nova.", 13.5))
    field = QLineEdit()
    field.setPlaceholderText("XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX-XXXX")
    card.lay.addWidget(field)
    info = Label("", 13, 500, "red")
    card.lay.addWidget(info)
    wrap = QVBoxLayout()
    wrap.setContentsMargins(16, 4, 16, 16)
    wrap.addWidget(card)
    btn = PrimaryButton("Abrir o cofre", "blue")
    wrap.addWidget(btn)
    ov.lay.addLayout(wrap)
    ov.focus_widget = field

    def attempt_unlock():
        def attempt():
            try:
                return v.unlock_recovery(field.text())
            except vault.VaultDamaged:
                return False
            except vault.VaultError as exc:
                info.setText(tr(str(exc)))
                raise
        try:
            result = throttled(settings, attempt)
        except vault.VaultError:
            return
        if result is True:
            ov.done(True)
        else:
            info.setText(result if isinstance(result, str) else tr("A chave de recuperação não abre este cofre."))
    btn.clicked.connect(attempt_unlock)
    field.returnPressed.connect(attempt_unlock)
    if not ov.run():
        return False
    vault.set_current(v)
    pw = None
    while pw is None:
        pw = new_password_sheet(window, "Senha nova do cofre",
                                "O cofre está aberto. Crie a senha nova que vai usar daqui em diante.")
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        v.change_password(pw)
    finally:
        QApplication.restoreOverrideCursor()
    settings.setValue("vault_password_checked", time.time())
    return True


# --- Abrir o Prumo com o cofre ----------------------------------------------------------------------------

def library_root(settings) -> Path:
    from library import default_root
    return Path(str(settings.value("library_root", "") or "") or str(default_root()))


def startup_unlock(settings) -> bool:
    """
    Antes da janela principal: se a biblioteca tem cofre, pede a senha (ou a chave de recuperação).
    Devolve False se a pessoa fechou sem abrir.
    """
    meta = library_root(settings) / ".prumo"
    if not vault.Vault.exists(meta):
        return True
    try:
        v = vault.Vault.load(meta / vault.KEYFILE_NAME)
    except vault.VaultError as exc:
        from PySide6.QtWidgets import QMessageBox
        QMessageBox.critical(None, tr("Não foi possível abrir o cofre"), tr(str(exc)))
        return False
    from ios_kit import LockOverlay
    from ios_theme import app_icon
    win = QWidget()
    win.setWindowTitle("Prumo PDF")
    win.setWindowIcon(app_icon())
    win.resize(900, 640)
    loop = QEventLoop()
    state = {"ok": False}

    def forgot():
        if recovery_sheet(win, v, settings):
            state["ok"] = True
            loop.quit()
    lock = LockOverlay(win, lambda pw: unlock_with_password(v, settings, pw), forgot)
    lock.unlocked.connect(lambda: (state.update(ok=True), loop.quit()))
    win.closeEvent = lambda e: (loop.quit(), e.accept())
    win.show()
    lock.show_lock()
    loop.exec()
    win.hide()
    win.deleteLater()
    return state["ok"] and v.unlocked


# --- Ligar o cofre ---------------------------------------------------------------------------------------

def bitlocker_on() -> bool | None:
    """Disco C: com BitLocker? (propriedade do Windows que não exige administrador; None se não deu para saber)"""
    import sys
    if sys.platform != "win32":
        return None
    import subprocess

    import winsys
    try:
        r = subprocess.run([winsys.powershell(), "-NoProfile", "-NonInteractive", "-Command",
                            "(New-Object -ComObject Shell.Application).NameSpace('C:').Self."
                            "ExtendedProperty('System.Volume.BitLockerProtection')"],
                           capture_output=True, text=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        value = int(r.stdout.strip() or "0")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None
    return value in (1, 3, 5)


def enable_vault(app) -> bool:
    """Explica, cria o cofre, mostra a chave de recuperação e cifra a biblioteca."""
    from ios_kit import alert
    lib = app.lib
    if lib.vault is not None:
        return True
    bl = bitlocker_on()
    bl_text = {True: tr("O BitLocker está ligado neste computador."),
               False: tr("O BitLocker está desligado neste computador: recomendamos ligá-lo também."),
               None: tr("Não foi possível conferir o BitLocker.")}[bl]
    idx = alert(app, "Ligar o cofre do Prumo?",
                tr("Com o cofre, cada PDF da biblioteca fica cifrado (AES-256). Sem a senha, ninguém lê os "
                   "documentos: nem um programa malicioso que copie a pasta, nem quem pegar o computador ou a "
                   "conta da nuvem.") + "\n\n" +
                tr("Atenção:") + "\n" +
                tr("• Se você perder a senha e a chave de recuperação, os documentos ficam perdidos para sempre. "
                   "Nem a Color Software consegue abrir.") + "\n" +
                tr("• Os PDFs deixam de abrir direto no Explorador ou em outros programas: use “Exportar cópia”.") +
                "\n" + tr("• O Prumo do iPhone (1.17 ou mais novo) abre o mesmo cofre, com a mesma senha, se a biblioteca "
                   "estiver na mesma nuvem.") + "\n" +
                tr("• A nuvem pode guardar versões antigas, sem cifra, dos arquivos de antes. Num SSD, apagar não "
                   "garante que o conteúdo antigo suma do disco.") + "\n\n" + bl_text,
                [("Agora não", "cancel"), ("Criar o cofre", "default")])
    if idx != 1:
        return False
    pw = new_password_sheet(app, "Senha do cofre",
                            "Esta senha abre o cofre. Use 12 ou mais caracteres; uma frase longa é fácil de "
                            "lembrar e difícil de adivinhar.")
    if not pw:
        return False
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        v, code = vault.Vault.create(lib.meta_dir, pw)
    finally:
        QApplication.restoreOverrideCursor()
    vault.set_current(v)
    app.set_setting("vault_password_checked", time.time())
    recovery_key_sheet(app, code)
    res = {}
    ok = app.attempt(lambda: res.setdefault("n", app.run_with_progress(
        "Cifrando a biblioteca…", lambda progress: lib.migrate_to_vault(v, progress))))
    app.hub.thumbs.mem.clear()
    app.hub.thumbs.best.clear()
    app._restart_idle()
    app._library_changed()
    # 1.25.0: o cofre liga junto a proteção da tela (capturas, reuniões, Windows Recall); dá para desligá-la à parte
    app.set_capture_protection(True)
    if ok:
        app.toast(trf("Cofre ligado: {} PDFs cifrados. A proteção da tela também foi ligada.", res.get("n", 0)))
    return ok


def change_password(app) -> None:
    v = app.lib.vault
    if v is None:
        return
    pw = new_password_sheet(app, "Mudar a senha do cofre",
                            "A senha nova passa a abrir o cofre. Nenhum PDF é reescrito.", current=v)
    if not pw:
        return
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        v.change_password(pw)
    finally:
        QApplication.restoreOverrideCursor()
    app.set_setting("vault_password_checked", time.time())
    app.toast("Senha do cofre trocada.")


def new_recovery_key(app) -> None:
    from ios_kit import alert
    v = app.lib.vault
    if v is None:
        return
    if alert(app, "Gerar outra chave de recuperação?",
             "A chave de recuperação anterior deixa de abrir o cofre.",
             [("Cancelar", "cancel"), ("Gerar", "default")]) != 1:
        return
    recovery_key_sheet(app, v.new_recovery())


DISABLE_TEXT = ("Os PDFs voltam a ser arquivos PDF comuns, na mesma pasta: qualquer programa deste computador, quem "
                "pegar o computador e quem tiver acesso à pasta ou à conta da nuvem passa a conseguir lê-los. A senha "
                "e a chave de recuperação deixam de valer, aqui e no iPhone.")


def disable_vault(app) -> bool:
    """Desliga o cofre: confirma, pede a senha de novo e decifra a biblioteca (Library.migrate_from_vault)."""
    from ios_kit import alert
    lib = app.lib
    v = lib.vault
    if v is None:
        return False
    if alert(app, "Desligar o cofre?", DISABLE_TEXT,
             [("Cancelar", "cancel"), ("Continuar", "destructive")]) != 1:
        return False
    # a senha de novo: com o Prumo aberto e destravado por outra pessoa, o cofre não pode ser desligado
    while True:
        res = alert(app, "Senha do cofre", "Digite a senha do cofre para desligá-lo.",
                    [("Cancelar", "cancel"), ("Desligar o cofre", "destructive")], text="", secret=True)
        if not res or res[0] != 1:
            return False
        check = vault.Vault.load(v.keyfile)
        ok = throttled(app.settings, lambda: check.unlock_password(res[1]))
        check.lock()
        if ok is True:
            break
        alert(app, "Senha incorreta", ok if isinstance(ok, str) else tr("A senha do cofre não confere."),
              [("OK", "default")])
    out = {}
    ok = app.attempt(lambda: out.setdefault("n", app.run_with_progress(
        "Decifrando a biblioteca…", lambda progress: lib.migrate_from_vault(v, progress))))
    app.hub.thumbs.mem.clear()
    app.hub.thumbs.best.clear()
    if not ok:
        return False
    vault.set_current(None)            # apaga a chave-mestra da memória
    app.set_setting("vault_password_checked", "")
    app._restart_idle()                # sem cofre, a trava só existe se houver senha do app
    app._library_changed()
    app.toast(trf("Cofre desligado: {} PDFs voltaram a ser PDF comuns.", out.get("n", 0)))
    return True


def vault_section(app, c, SectionTitle, small_button, status_row) -> None:
    """Ajustes > Cofre."""
    from ios_kit import Label, TileCard
    c.addWidget(SectionTitle("Cofre"))
    card = TileCard()
    on = app.lib.vault is not None
    card.lay.addLayout(status_row("lock" if on else "lock_open", "green" if on else "secondary",
                                  "Cofre ligado: os PDFs estão cifrados" if on else "Cofre desligado",
                                  "Cada PDF fica cifrado com AES-256. A senha abre o cofre; o Prumo pede de novo depois "
                                  "de um tempo sem uso e quando o Windows é bloqueado."
                                  if on else "Os PDFs ficam como arquivos comuns, legíveis por qualquer programa "
                                             "deste computador."))
    row = QHBoxLayout()
    if on:
        import exchange_ui
        linked = exchange_ui.status_text(app)
        if linked:
            card.lay.addWidget(Label(linked, 13, 400, "secondary"))
        row.addWidget(small_button("Mudar senha do cofre…", lambda: change_password(app)))
        row.addWidget(small_button("Nova chave de recuperação…", lambda: new_recovery_key(app)))
        row.addWidget(small_button("Desligar o cofre…", lambda: disable_vault(app) and app.refresh_settings(), "red"))
        # 1.23.0: envios cifrados com o Got It! (exchange_ui.py)
        link_row = QHBoxLayout()
        link_row.addWidget(small_button("Conectar ao Got It!…",
                                        lambda: (exchange_ui.connect(app), app.refresh_settings())))
        link_row.addStretch(1)
        card.lay.addLayout(link_row)
    else:
        row.addWidget(small_button("Ligar o cofre…", lambda: enable_vault(app) and app.refresh_settings()))
    card.lay.addWidget(Label(
        "Sem a senha e sem a chave de recuperação, ninguém abre os documentos, nem a Color Software."
        if on else "Ligado, o cofre cifra cada PDF: sem a sua senha, ninguém lê os documentos, nem um programa "
                   "malicioso que copie a pasta, nem quem pegar o computador ou a conta da nuvem.",
        13, 400, "secondary"))
    row.addStretch(1)
    card.lay.addLayout(row)
    c.addWidget(card)


def maybe_recheck_password(app) -> None:
    """
    Reservado para o desbloqueio pelo Windows Hello: quem destranca sem digitar a senha precisa digitá-la de vez
    em quando (a cada 30 dias) para não esquecê-la. Sem o Windows Hello, a senha é digitada a cada abertura.
    """
    return


def maybe_offer(app) -> None:
    """Na primeira abertura (1.19.0), oferece o cofre uma vez."""
    if app.lib.vault is not None or str(app.setting("vault_offered", "")) == "1":
        return
    app.set_setting("vault_offered", "1")
    from ios_kit import alert
    if alert(app, "Proteger os PDFs com o cofre?",
             "O cofre cifra os documentos da biblioteca: sem a sua senha, ninguém consegue lê-los, nem um programa "
             "malicioso que copie a pasta. Dá para ligar agora ou depois, em Ajustes › Cofre.",
             [("Agora não", "cancel"), ("Conhecer o cofre", "default")]) == 1:
        enable_vault(app)
