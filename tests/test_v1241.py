"""
Versão 1.24.1: correções da auditoria de segurança de 16/12/2026.

1. Assinar: o PDF (decifrado do cofre) era aberto pelo pikepdf (qpdf, em C++) no processo principal, que tem a
   chave do cofre e o acesso ao certificado, para listar os campos e achar a página do carimbo. Agora as duas
   leituras são do leitor isolado, e a resposta é conferida.
2. Área de transferência: texto e arquivos copiados de PDFs iam para o histórico do Windows (Win+V) e, com a
   sincronização entre aparelhos ligada, para a nuvem da Microsoft. Agora vão marcados para ficar fora dos dois
   (como as senhas já iam).
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtCore import QMimeData  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from fixtures import digital_pdf  # noqa: E402
from test_v121 import cert, tmp  # noqa: E402,F401  (fixture do certificado de teste)

app = QApplication.instance() or QApplication([])

PRIVATE = {f'application/x-qt-windows-mime;value="{f}"' for f in
           ("ExcludeClipboardContentFromMonitorProcessing", "CanIncludeInClipboardHistory", "CanUploadToCloudClipboard")}


def test_signing_does_not_parse_the_pdf_in_the_main_process(tmp, monkeypatch):   # noqa: F811
    import isolation
    import pikepdf
    import signing
    from test_v110 import validate
    if not isolation.remote():
        pytest.skip("só faz sentido com o leitor isolado")
    info, signer = cert(tmp)
    src = digital_pdf(tmp / "a.pdf", 2)
    first = tmp / "b.pdf"
    signing.sign_file(src, first, signer, info.name, signing.SignOptions(page=1, spot=(0.2, 0.3)))
    opened = []
    real = pikepdf.open

    def spy(*a, **k):
        opened.append(a[0] if a else None)
        return real(*a, **k)
    monkeypatch.setattr(pikepdf, "open", spy)
    second = tmp / "c.pdf"
    placed = signing.sign_file(first, second, signer, info.name, signing.SignOptions(page=1, spot=(0.5, 0.7)))
    monkeypatch.setattr(pikepdf, "open", real)
    assert opened == [], "o processo principal não abre o PDF com o pikepdf"
    assert placed["page"] == 1 and placed["spot"] == pytest.approx((0.5, 0.7), abs=1e-6)
    st = validate(second, info.der)
    assert len(st) == 2 and all(s.intact and s.valid for s in st)
    assert set(signing.field_names(second)) == {"Assinatura1", "Assinatura2"}


def test_stamp_page_geometry_is_checked():
    import signing
    from pdfops import UserError
    ok = signing._checked_page(signing.StampPage(0, 1, 595.0, 842.0, [], (0.0, 0.0, 595.0, 842.0), 90))
    assert ok.crop == (0.0, 0.0, 595.0, 842.0) and ok.rot == 90
    for bad in (signing.StampPage(0, 1, 595.0, 842.0, [], (0.0, 0.0, float("nan"), 842.0), 0),
                signing.StampPage(0, 1, 595.0, 842.0, [], (10.0, 0.0, 5.0, 842.0), 0),
                signing.StampPage(0, 1, 595.0, 842.0, [], (0.0, 0.0, 595.0, 842.0), 45)):
        with pytest.raises(UserError):
            signing._checked_page(bad)


def test_private_clipboard_formats():
    import passwords
    m = passwords.mark_private(QMimeData())
    assert PRIVATE <= set(m.formats())


def test_reader_copies_are_private(monkeypatch):
    import passwords
    from reader import ReadingBrowser

    class _Screen:
        pass
    b = ReadingBrowser(_Screen())
    b.setPlainText("Prontuário da paciente")
    b.selectAll()
    assert PRIVATE <= set(b.createMimeDataFromSelection().formats())
    calls = []
    monkeypatch.setattr(passwords, "copy_private", lambda text: calls.append(text))
    src = (ROOT / "app" / "reader.py").read_text(encoding="utf-8")
    assert "clipboard().setText(" not in src, "texto de PDF não vai à área de transferência sem a marca"
