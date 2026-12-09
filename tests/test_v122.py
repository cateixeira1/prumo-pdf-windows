"""
Versão 1.22.0: importar movendo (o original é apagado de vez depois de a cópia ser conferida) e o cofre compatível
com o Prumo do iPhone 1.17.0.
"""
from __future__ import annotations

import hashlib
import os
import stat
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from fixtures import digital_pdf  # noqa: E402

app = QApplication.instance() or QApplication([])


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def test_import_copy_keeps_the_original(tmp_path):
    from test_v119 import _library
    _, lib = _library(tmp_path)
    src = digital_pdf(tmp_path / "fora" / "Recibo.pdf", 1)
    items = lib.import_files([src], "")
    assert [i.name for i in items] == ["Recibo"] and src.exists()
    assert lib.import_kept == []


def test_import_move_deletes_the_original_after_checking(tmp_path):
    from test_v119 import _library
    _, lib = _library(tmp_path)
    src = digital_pdf(tmp_path / "fora" / "Recibo.pdf", 2)
    digest = _sha(src)
    items = lib.import_files([src], "Pasta", move=True)
    assert len(items) == 1 and items[0].rel == "Pasta/Recibo.pdf"
    assert not src.exists(), "o original foi apagado"
    assert _sha(items[0].path) == digest and lib.import_kept == []
    # arquivo que já está na biblioteca: mover não apaga nem duplica
    inside = lib.item_by_path("Pasta/Laudo.pdf").path
    assert lib.import_files([inside], "", move=True) == [] and inside.exists()


def test_import_move_keeps_the_original_when_the_copy_does_not_match(tmp_path, monkeypatch):
    from test_v119 import _library
    _, lib = _library(tmp_path)
    src = digital_pdf(tmp_path / "fora" / "Recibo.pdf", 1)
    monkeypatch.setattr(lib, "content_sha256", lambda p: "outro")
    lib.import_files([src], "", move=True)
    assert src.exists() and lib.import_kept == ["Recibo.pdf"]


@pytest.mark.skipif(os.name == "nt" or (hasattr(os, "geteuid") and os.geteuid() == 0),
                    reason="pasta só de leitura não impede o administrador (root) de apagar")
def test_import_move_reports_an_original_that_cannot_be_deleted(tmp_path):
    from test_v119 import _library
    _, lib = _library(tmp_path)
    src = digital_pdf(tmp_path / "fora" / "Recibo.pdf", 1)
    src.parent.chmod(stat.S_IREAD | stat.S_IEXEC)
    try:
        items = lib.import_files([src], "", move=True)
    finally:
        src.parent.chmod(stat.S_IRWXU)
    assert items and src.exists() and lib.import_kept == ["Recibo.pdf"]


@pytest.mark.skipif(os.name != "nt", reason="atributo somente leitura do Windows")
def test_import_move_reports_a_read_only_original_on_windows(tmp_path):
    from test_v119 import _library
    _, lib = _library(tmp_path)
    src = digital_pdf(tmp_path / "fora" / "Recibo.pdf", 1)
    os.chmod(src, stat.S_IREAD)
    try:
        items = lib.import_files([src], "", move=True)
        assert items and src.exists() and lib.import_kept == ["Recibo.pdf"]
    finally:
        os.chmod(src, stat.S_IWRITE)


def test_import_move_into_the_vault(tmp_path):
    import vault
    from test_v119 import PW, _library
    _, lib = _library(tmp_path)
    v, _ = vault.Vault.create(lib.meta_dir, PW)
    vault.set_current(v)
    try:
        lib.migrate_to_vault(v)
        src = digital_pdf(tmp_path / "fora" / "Recibo.pdf", 1)
        digest = _sha(src)
        items = lib.import_files([src], "", move=True)
        assert len(items) == 1 and items[0].path.suffix == ".prumo" and vault.is_sealed(items[0].path)
        assert not src.exists()
        assert lib.content_sha256(items[0].path) == digest
        assert v.open(items[0].path.read_bytes(), want_meta=True)[1]["name"] == "Recibo.pdf"
    finally:
        vault.set_current(None)


def test_window_asks_once_and_remembers(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    import ios_kit
    from app_window import MainWindow
    from test_v119 import _library
    _, lib = _library(tmp_path)
    w = MainWindow(QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat), lib)
    w.settings.remove("import_mode")                 # tests/conftest.py deixa "copiar" para os outros testes
    asked = []

    def fake_alert(win, title, message="", buttons=(), **k):
        asked.append(title)
        return 2                                     # Mover
    monkeypatch.setattr(ios_kit, "alert", fake_alert)
    a = digital_pdf(tmp_path / "fora" / "A.pdf", 1)
    b = digital_pdf(tmp_path / "fora" / "B.pdf", 1)
    w.import_paths([a])
    w.import_paths([b])
    assert asked == ["Mover ou copiar para a biblioteca?"], "pergunta só na primeira vez"
    assert not a.exists() and not b.exists()
    assert {"A.pdf", "B.pdf"} <= {i.rel for i in w.lib.items}
    w.set_setting("import_mode", "copy")
    c = digital_pdf(tmp_path / "fora" / "C.pdf", 1)
    w.import_paths([c])
    assert c.exists() and "C.pdf" in {i.rel for i in w.lib.items}
    # a análise dos PDFs novos roda em segundo plano: espera terminar antes de fechar a janela
    import time
    deadline = time.time() + 60
    while time.time() < deadline and not all(i.page_count for i in w.lib.items):
        app.processEvents()
        time.sleep(0.05)
    w.hub.shutdown()
    w.close()
    app.processEvents()


def test_vault_texts_mention_the_iphone():
    import vault_ui
    assert "iPhone" in vault_ui.DISABLE_TEXT and "volta a abrir" not in vault_ui.DISABLE_TEXT
    src = (ROOT / "app" / "vault_ui.py").read_text(encoding="utf-8")
    assert "ainda não abre o cofre" not in src
