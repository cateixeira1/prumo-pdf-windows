"""
Versão 1.23.3: PDF com senha escolhido no computador pede a senha na hora.

Problema relatado (15/12/2026): um PDF com senha (AES-256, exportado pelo Got It!) escolhido em Downloads pelo
“Ler” da tela inicial abria o leitor sem pedir a senha, que só mostrava o erro. Pelo “Todos os PDFs” › Ler,
pedia. Causa: o pedido de senha olhava a marca `locked`, que só a análise em segundo plano preenche, e o PDF
recém-importado ainda não tinha sido analisado. O mesmo valia para “Abrir com o Prumo”.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtCore import QEventLoop, QSettings, QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fixtures import digital_pdf  # noqa: E402

app = QApplication.instance() or QApplication([])

PW = "Senha-de-teste-2026"


def wait(cond, timeout=60.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        loop = QEventLoop()
        QTimer.singleShot(40, loop.quit)
        loop.exec()
    return False


class FreshLockedPdf(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import ios_theme
        import pdfops
        from app_window import MainWindow
        from library import Library
        ios_theme.T.setup("light")
        cls.tmp = Path(tempfile.mkdtemp(prefix="prumo_1233_"))
        outside = cls.tmp / "Downloads"
        src = digital_pdf(outside / "Nota.pdf", 3)
        cls.locked_src = outside / "Nota (com senha).pdf"
        pdfops.protect(src, cls.locked_src, PW)
        cls.plain_src = digital_pdf(outside / "Aberto.pdf", 2)
        lib_root = cls.tmp / "Biblioteca"
        lib_root.mkdir()
        cls.win = MainWindow(QSettings(str(cls.tmp / "s.ini"), QSettings.IniFormat),
                             Library(lib_root, local_dir=cls.tmp / "local"))
        cls.win.resize(1000, 760)
        cls.win.show()

    @classmethod
    def tearDownClass(cls):
        wait(lambda: all(i.meta.page_count for i in cls.win.lib.items))   # a análise termina antes de fechar
        cls.win.hub.shutdown()
        cls.win.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def _fresh(self, src):
        """Importa como o “Do computador…” e deixa o item como logo depois da importação: sem análise."""
        it = self.win.lib.import_files([src], "", False)[0]
        it.meta.signature = ""
        it.meta.locked = False
        return it

    def _read(self, item, answers):
        import app_window
        asked = []
        orig = app_window.alert

        def fake(*a, **k):
            asked.append(a[1] if len(a) > 1 else "")
            return answers.pop(0)
        app_window.alert = fake
        try:
            self.win.home()
            self.win.read(item)
        finally:
            app_window.alert = orig
        return asked

    def test_fresh_locked_pdf_asks_for_password(self):
        from reader import ReaderScreen
        it = self._fresh(self.locked_src)
        asked = self._read(it, [(1, PW)])
        self.assertEqual(len(asked), 1, "pediu a senha antes de abrir o leitor")
        r = self.win.current()
        self.assertIsInstance(r, ReaderScreen)
        self.assertEqual(r.password, PW)
        self.assertIsNotNone(r.view, "as páginas abriram com a senha")
        self.assertEqual(len(r.view.sizes), 3)
        self.assertTrue(self.win.lib.item(it.id).meta.locked, "o cartão já mostra “Com senha”")
        self.win.back()

    def test_fresh_locked_pdf_cancel_does_not_open(self):
        from reader import ReaderScreen
        it = self._fresh(self.locked_src)
        asked = self._read(it, [(0, "")])
        self.assertEqual(len(asked), 1)
        self.assertNotIsInstance(self.win.current(), ReaderScreen)

    def test_fresh_plain_pdf_opens_without_asking(self):
        from reader import ReaderScreen
        it = self._fresh(self.plain_src)
        asked = self._read(it, [])
        self.assertEqual(asked, [], "PDF sem senha não pede senha")
        r = self.win.current()
        self.assertIsInstance(r, ReaderScreen)
        self.assertIsNotNone(r.view)
        self.assertFalse(self.win.lib.item(it.id).meta.locked)
        self.win.back()


class OptionsMenu(unittest.TestCase):
    """
    Menu ⋮ › Compartilhar com o cofre ligado (relato de 15/12/2026: o app parava de responder e fechava). A opção
    “Enviar ao Got It! (cifrado)” pedia o ícone "send", que não existe: o desenho do ícone quebrava com o pixmap
    ainda aberto e o Qt derrubava o app. E “Organizar páginas” aparecia no menu de PDF com senha e soltava um erro.
    """

    @classmethod
    def setUpClass(cls):
        import ios_theme
        import pdfops
        from app_window import MainWindow
        from library import Library
        ios_theme.T.setup("light")
        cls.tmp = Path(tempfile.mkdtemp(prefix="prumo_1233m_"))
        lib_root = cls.tmp / "Biblioteca"
        digital_pdf(lib_root / "Peticao.pdf", 2)
        pdfops.protect(digital_pdf(cls.tmp / "x.pdf", 2), lib_root / "Contrato com senha.pdf", PW)
        cls.win = MainWindow(QSettings(str(cls.tmp / "s.ini"), QSettings.IniFormat),
                             Library(lib_root, local_dir=cls.tmp / "local"))
        cls.win.resize(1000, 760)
        cls.win.show()
        assert wait(lambda: all(i.meta.signature for i in cls.win.lib.items))

    @classmethod
    def tearDownClass(cls):
        cls.win.hub.shutdown()
        cls.win.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def item(self, name):
        return next(i for i in self.win.lib.items if i.name == name)

    def test_every_literal_glyph_exists(self):
        """Todo ícone pedido pelo nome no código existe (o "send" do Compartilhar não existia)."""
        import re
        import ios_theme
        pats = [r'glyph_icon\(\s*"([a-z_0-9]+)"',
                r'menu_action\(\s*\w+\s*,\s*(?:"[^"]*"|[^,]+?)\s*,\s*"([a-z_0-9]+)"',
                r'\(\s*(?:"[^"]*"|tr[nf]?\([^)]*\))\s*,\s*"(?:default|cancel|destructive)"\s*,\s*"([a-z_0-9]+)"\s*\)',
                r'\btile\(\s*"[^"]*"\s*,\s*"([a-z_0-9]+)"', r'\bTile\(\s*[^,]+,\s*"([a-z_0-9]+)"',
                r'WideTile\(\s*"[^"]*"\s*,\s*"([a-z_0-9]+)"', r'EmptyState\(\s*"([a-z_0-9]+)"',
                r'CircleButton\(\s*"([a-z_0-9]+)"']
        missing = []
        for f in sorted((ROOT / "app").glob("*.py")):
            s = f.read_text(encoding="utf-8")
            for p in pats:
                for m in re.finditer(p, s):
                    if m.group(1) not in ios_theme.GLYPHS:
                        missing.append(f"{f.name}:{s[:m.start()].count(chr(10)) + 1} {m.group(1)}")
        self.assertEqual(missing, [])

    def test_unknown_glyph_does_not_break(self):
        import ios_theme
        icon = ios_theme.glyph_icon("nao_existe")
        self.assertFalse(icon.isNull())

    def test_share_sheet_with_vault(self):
        """A folha do Compartilhar abre com a opção do Got It! e fecha no Cancelar."""
        from ios_kit import _Overlay
        from PySide6.QtWidgets import QPushButton
        w = self.win
        seen = []

        def cancel():
            ovs = [o for o in w.findChildren(_Overlay) if o.isVisible()]
            if not ovs:
                QTimer.singleShot(50, cancel)
                return
            btns = ovs[-1].findChildren(QPushButton)
            seen.extend(b.text() for b in btns)
            next(b for b in btns if b.text() == "Cancelar").click()
        orig = w.lib.vault
        w.lib.vault = object()          # só a presença do cofre muda a lista
        try:
            QTimer.singleShot(50, cancel)
            w.actions.share([self.item("Peticao")])
        finally:
            w.lib.vault = orig
        self.assertIn("Enviar ao Got It! (cifrado)", seen)

    def test_locked_pdf_menu_has_no_organize(self):
        from PySide6.QtWidgets import QMenu
        import screens
        it = self.item("Contrato com senha")
        tile = screens.make_doc_tile(self.win, it)
        labels = []

        def grab():
            ms = [m for m in tile.findChildren(QMenu) if m.isVisible()]
            if not ms:
                QTimer.singleShot(50, grab)
                return
            labels.extend(a.text() for a in ms[-1].actions() if a.text())
            ms[-1].close()
        QTimer.singleShot(50, grab)
        self.win.actions.context_menu(tile, it, tile.rect().center())
        self.assertIn("Ler", labels)
        self.assertNotIn("Organizar páginas", labels)
        tile.deleteLater()

    def test_organize_locked_pdf_warns(self):
        from organize import OrganizeScreen
        toasts = []
        orig = self.win.toast
        self.win.toast = lambda msg, *a, **k: toasts.append(msg)
        try:
            self.win.home()
            self.win.organize(self.item("Contrato com senha"))
        finally:
            self.win.toast = orig
        self.assertNotIsInstance(self.win.current(), OrganizeScreen)
        self.assertTrue(toasts and "senha" in toasts[0])


if __name__ == "__main__":
    unittest.main()
