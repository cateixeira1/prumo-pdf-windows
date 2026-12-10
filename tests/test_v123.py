"""
Versão 1.23.0: envios cifrados entre o Prumo e o Got It! (Envelope Color v1).

O formato e a pasta de troca têm testes próprios (tests/test_envelope.py, o mesmo arquivo do Got It!). Aqui: o
Prumo conectado a um Got It! (simulado pelo mesmo exchange.py), recebendo um envio direto no cofre, sem PDF solto
no disco, e mandando um PDF da biblioteca que só o cofre do Got It! abre.
"""
from __future__ import annotations

import os
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fixtures import digital_pdf  # noqa: E402

app = QApplication.instance() or QApplication([])

import envelope  # noqa: E402
import exchange  # noqa: E402
import vault  # noqa: E402

PW = "senha do cofre de teste"


def _close(w):
    """A análise dos PDFs novos roda em segundo plano: espera terminar antes de fechar a janela (como em
    test_v122.py; fechar no meio derruba o Python no fim dos testes no Windows)."""
    import time
    deadline = time.time() + 60
    while time.time() < deadline and not all(i.page_count for i in w.lib.items):
        app.processEvents()
        time.sleep(0.05)
    w.hub.shutdown()
    w.close()
    app.processEvents()


def _window(tmp_path, monkeypatch):
    import exchange_ui
    import ios_kit
    from app_window import MainWindow
    from test_v119 import _library
    folder = tmp_path / "Envios cifrados"
    monkeypatch.setattr(exchange, "default_folder", lambda: folder)
    answers = []
    monkeypatch.setattr(ios_kit, "alert", lambda *a, **k: answers.append(" ".join(map(str, a[1:3]))) or 1)
    opened = []
    from PySide6.QtGui import QDesktopServices
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toLocalFile()) or True)
    root, lib = _library(tmp_path)
    v, _ = vault.Vault.create(lib.meta_dir, PW)
    vault.set_current(v)
    lib.migrate_to_vault(v)
    w = MainWindow(QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat), lib)
    gotit = exchange.Exchange("gotit", uuid.uuid4().hex, tmp_path / "gotit" / "troca.gotit", bytes, bytes, folder)
    return w, gotit, folder, answers, opened, exchange_ui


def test_connect_receive_and_send(tmp_path, monkeypatch):
    w, gotit, folder, answers, opened, exchange_ui = _window(tmp_path, monkeypatch)
    # sem o cartão do Got It!: explica o caminho e não conecta
    assert exchange_ui.connect(w) is False
    assert (folder / "cartao-prumo.json").is_file()
    assert exchange_ui.exchange_for(w).partner("gotit") is None
    # com o cartão: o código é o mesmo que o Got It! calcula, e só então conecta
    gotit.publish_card()
    assert exchange_ui.connect(w) is True
    prumo_card = gotit.published_card("prumo")
    code = gotit.code_with(prumo_card)
    assert any(code in str(a) for a in answers)
    gotit.connect(prumo_card)
    store = w.lib.meta_dir / "troca.prumo"
    assert vault.is_sealed(store) and b"gotit" not in store.read_bytes()
    assert exchange_ui.status_text(w)
    # recebe: entra cifrado na biblioteca e o envio some
    pdf = digital_pdf(tmp_path / "nota.pdf", pages=1).read_bytes()
    sent = gotit.send(pdf, "Ata da reunião.pdf", gotit.partner("prumo"))
    before = {i.rel for i in w.lib.items}
    w.handle_external([str(sent)], [])
    new = [i for i in w.lib.items if i.rel not in before]
    assert [i.rel for i in new] == ["Ata da reunião.prumo"] and not sent.exists()
    assert vault.is_sealed(new[0].path) and vault.read_doc(new[0].path) == pdf
    assert not list(w.lib.root.rglob("*.pdf"))
    # manda: só o cofre do Got It! abre, e o Windows é chamado para abrir o envio
    exchange_ui.send(w, [new[0]])
    out = [Path(p) for p in opened]
    assert len(out) == 1 and out[0].suffix == ".gotitenv"
    got = gotit.receive(out[0])
    assert got.data == pdf and got.meta["from_app"] == "prumo" and got.meta["name"] == "Ata da reunião.pdf"
    _close(w)


def test_envelope_from_an_unknown_vault_is_refused(tmp_path, monkeypatch):
    w, gotit, folder, answers, opened, exchange_ui = _window(tmp_path, monkeypatch)
    me = exchange_ui.exchange_for(w)
    other = exchange.Exchange("gotit", uuid.uuid4().hex, tmp_path / "outro", bytes, bytes, folder)
    other.connect(me.my_card())                       # o outro conhece o Prumo, mas o Prumo não o conhece
    sent = other.send(b"%PDF-1.7 x", "x.pdf", other.partner("prumo"))
    monkeypatch.setattr(exchange_ui, "connect", lambda app: False)
    before = {i.rel for i in w.lib.items}
    assert exchange_ui.receive(w, [sent]) == []
    assert {i.rel for i in w.lib.items} == before and sent.exists()
    assert any("não está conectado" in str(a) for a in answers)
    _close(w)


def test_without_the_vault_nothing_is_received(tmp_path, monkeypatch):
    import exchange_ui
    import ios_kit
    from app_window import MainWindow
    from test_v119 import _library
    monkeypatch.setattr(exchange, "default_folder", lambda: tmp_path / "Envios")
    monkeypatch.setattr(ios_kit, "alert", lambda *a, **k: 1)
    vault.set_current(None)
    _, lib = _library(tmp_path)
    w = MainWindow(QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat), lib)
    f = tmp_path / "x.prumoenv"
    f.write_bytes(envelope.MAGIC + b"\0" * 300)
    assert exchange_ui.exchange_for(w) is None and exchange_ui.receive(w, [f]) == [] and f.exists()
    _close(w)


def test_disabling_the_vault_drops_the_connections(tmp_path, monkeypatch):
    w, gotit, folder, answers, opened, exchange_ui = _window(tmp_path, monkeypatch)
    ex = exchange_ui.exchange_for(w)
    ex.connect(gotit.my_card())
    store = w.lib.meta_dir / "troca.prumo"
    assert store.is_file()
    w.lib.migrate_from_vault(w.lib.vault)
    assert not store.exists()
    _close(w)


def test_version_and_file_types():
    import core
    assert core.APP_VERSION >= "1.23.0"
    manifest = (ROOT / "build" / "msix" / "AppxManifest.template.xml").read_text(encoding="utf-8")
    assert "<uap:FileType>.prumoenv</uap:FileType>" in manifest
    assert ".prumoenv" in (ROOT / "build" / "PrumoPDF.iss").read_text(encoding="utf-8")


def test_locking_forgets_the_exchange_keys(tmp_path, monkeypatch):
    """1.23.1 (auditoria de segurança): trancar tira da memória as chaves de troca decifradas, junto com a do cofre."""
    w, gotit, folder, answers, opened, exchange_ui = _window(tmp_path, monkeypatch)
    ex = exchange_ui.exchange_for(w)
    assert ex is not None and ex.identity is not None and w._exchange is ex
    w._close_vault()
    assert w._exchange is None and exchange_ui.exchange_for(w) is None
    _close(w)
