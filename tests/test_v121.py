"""
Versão 1.21.0: carimbo da assinatura com o número de série do certificado e, com certificado ICP-Brasil,
"Verificável em: validar.iti.gov.br"; página e posição do carimbo escolhidas arrastando, antes de assinar;
posição padrão por documento.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtWidgets import QApplication  # noqa: E402

from fixtures import digital_pdf  # noqa: E402

app = QApplication.instance() or QApplication([])

SERIAL = 0x1A2B3C4D5E6F708192A3B4C5D6E7F801


def make_pfx(path: Path, name: str, icp: bool, serial: int = SERIAL, password: str = "senha123") -> Path:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.hazmat.primitives.serialization import pkcs12
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COUNTRY_NAME, "BR"),
                         x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ICP-Brasil" if icp else "Teste"),
                         x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject).public_key(key.public_key())
            .serial_number(serial).not_valid_before(now - dt.timedelta(days=1))
            .not_valid_after(now + dt.timedelta(days=30)).sign(key, hashes.SHA256()))
    path.write_bytes(pkcs12.serialize_key_and_certificates(b"t", key, cert, None,
                                                           serialization.BestAvailableEncryption(password.encode())))
    return path


@pytest.fixture()
def tmp(monkeypatch):
    d = Path(tempfile.mkdtemp(prefix="prumo_v121_"))
    monkeypatch.setenv("PRUMO_CERT_DIR", str(d / "certs"))
    monkeypatch.setenv("PRUMO_A1_STORE", "file")
    yield d
    shutil.rmtree(d, ignore_errors=True)


def cert(tmp: Path, name="MARIA DE TESTE:12345678909", icp=True, serial=SERIAL):
    import signing
    pfx = make_pfx(tmp / f"{abs(hash((name, icp, serial)))}.pfx", name, icp, serial)
    info = signing.import_a1(pfx, "senha123")
    return info, signing.file_signer(info, "senha123")


def widget_text(path: Path) -> list[tuple[str, tuple[float, ...], bytes]]:
    """(campo, /Rect, conteúdo da aparência) de cada assinatura com carimbo."""
    import pikepdf
    out = []
    with pikepdf.open(path) as pdf:
        for page in pdf.pages:
            for a in page.obj.get("/Annots", []) or []:
                if str(a.get("/FT")) != "/Sig":
                    continue
                rect = tuple(float(v) for v in a["/Rect"])
                data = b""
                ap = a.get("/AP")
                if ap is not None and "/N" in ap:
                    stack = [ap["/N"]]
                    while stack:
                        x = stack.pop()
                        try:
                            data += x.read_bytes()
                        except Exception:  # noqa: BLE001
                            pass
                        res = x.get("/Resources") or {}
                        for v in (res.get("/XObject") or {}).values():
                            stack.append(v)
                out.append((str(a.get("/T")), rect, _unescape(data)))
    return out


def _unescape(data: bytes) -> bytes:
    """Tira os escapes octais das strings do PDF ((validar\\056iti) → (validar.iti))."""
    import re
    return re.sub(rb"\\([0-7]{3})", lambda m: bytes([int(m.group(1), 8)]), data)


def test_serial_hex_and_icp_detection(tmp):
    import signing
    assert signing.serial_hex(0xABC) == "0ABC"
    assert signing.serial_hex(SERIAL) == "1A2B3C4D5E6F708192A3B4C5D6E7F801"
    icp, _ = cert(tmp, icp=True)
    other, _ = cert(tmp, "JOAO DA SILVA", icp=False, serial=255)
    assert signing.cert_stamp_facts(icp.der) == ("1A2B3C4D5E6F708192A3B4C5D6E7F801", True)
    assert signing.cert_stamp_facts(other.der) == ("FF", False)


@pytest.mark.parametrize("name", ["ANA", "JOSÉ DA CONCEIÇÃO ANTÔNIO",
                                  "MARIA APARECIDA DE FÁTIMA SOUZA DOS SANTOS OLIVEIRA LIMA",
                                  "MARIA APARECIDA DE FÁTIMA SOUZA DOS SANTOS OLIVEIRA LIMA PEREIRA DA COSTA E SILVA"])
@pytest.mark.parametrize("serial", ["0ABC", "1A2B3C4D5E6F708192A3B4C5D6E7F801", "7F" * 20])
def test_layout_fits_and_never_cuts_serial(name, serial):
    import signing
    inner_w = signing.STAMP_W - 2 * signing.STAMP_PAD_X
    size, lead, lines = signing.stamp_layout(name, serial, True)
    assert len(lines) * lead <= signing.STAMP_H - 2 * signing.STAMP_PAD_Y
    for ln in lines:
        assert signing._text_width(ln, size) <= inner_w, ln
    assert serial in "".join(lines).replace(" ", ""), "o número de série aparece inteiro"
    assert lines[-1] == "Verificável em: validar.iti.gov.br"
    assert signing._date_sample() in lines
    _, _, plain = signing.stamp_layout(name, serial, False)
    assert not any("validar.iti.gov.br" in x for x in plain), "sem ICP-Brasil, sem a linha do VALIDAR"


def test_stamp_has_serial_and_verify_line_and_is_valid(tmp):
    import signing
    from test_v110 import validate
    info, signer = cert(tmp)
    src = digital_pdf(tmp / "a.pdf", 2)
    out = tmp / "b.pdf"
    placed = signing.sign_file(src, out, signer, info.name, signing.SignOptions(page=0, spot=(0.25, 0.5)))
    assert placed["page"] == 0
    assert placed["spot"] == pytest.approx((0.25, 0.5), abs=1e-6)
    st = validate(out, info.der)
    assert st[0].intact and st[0].valid, st[0].pretty_print_details()
    (_field, rect, ap), = widget_text(out)
    assert b"validar.iti.gov.br" in ap
    assert b"1A2B3C4D5E6F708192A3B4C5D6E7F801" in ap
    pg = signing.stamp_page(out, 0)
    x, y, w, h = pg.others[0]
    assert x == pytest.approx(0.25 * pg.width, abs=1)
    assert y == pytest.approx(0.5 * pg.height, abs=1)
    assert (w, h) == pytest.approx((signing.STAMP_W, signing.STAMP_H), abs=1)


def test_non_icp_certificate_has_no_verify_line(tmp):
    import signing
    info, signer = cert(tmp, "JOAO DA SILVA", icp=False, serial=0xBEEF)
    src = digital_pdf(tmp / "a.pdf", 1)
    out = tmp / "b.pdf"
    signing.sign_file(src, out, signer, info.name, signing.SignOptions())
    (_f, _r, ap), = widget_text(out)
    assert b"BEEF" in ap
    assert b"validar.iti.gov.br" not in ap


@pytest.mark.parametrize("rotate", [0, 90, 180, 270])
def test_spot_on_rotated_page_lands_where_chosen(tmp, rotate):
    import pikepdf

    import signing
    src = digital_pdf(tmp / f"r{rotate}.pdf", 1)
    with pikepdf.open(src, allow_overwriting_input=True) as pdf:
        pdf.pages[0].obj["/Rotate"] = rotate
        pdf.save(src)
    info, signer = cert(tmp)
    out = tmp / f"r{rotate}-ass.pdf"
    signing.sign_file(src, out, signer, info.name, signing.SignOptions(page=0, spot=(0.1, 0.2)))
    pg = signing.stamp_page(out, 0)
    x, y, w, h = pg.others[0]
    assert (x / pg.width, y / pg.height) == pytest.approx((0.1, 0.2), abs=0.01)
    if rotate in (0, 180):
        assert (w, h) == pytest.approx((signing.STAMP_W, signing.STAMP_H), abs=1)


def test_suggest_spot_avoids_existing_stamps_and_clamps(tmp):
    import signing
    from test_v110 import validate
    info, signer = cert(tmp)
    info2, signer2 = cert(tmp, "JOAO DA SILVA:12345678909", serial=77)
    src = digital_pdf(tmp / "a.pdf", 1)
    one = tmp / "one.pdf"
    signing.sign_file(src, one, signer, info.name, signing.SignOptions(page=0, spot=(0.5, 0.8)))
    pg = signing.stamp_page(one, 0)
    assert signing.spot_overlaps(pg, (0.5, 0.8))
    sx, sy = signing.suggest_spot(pg, (0.5, 0.8))
    assert sx == pytest.approx(0.5)
    assert sy < 0.8, "metade de baixo: o próximo sobe"
    assert not signing.spot_overlaps(pg, (sx, sy))
    # sem posição escolhida (canto padrão), dois seguidos também não se sobrepõem
    two = tmp / "two.pdf"
    signing.sign_file(one, two, signer2, info2.name, signing.SignOptions(page=0, spot=(sx, sy)))
    pg2 = signing.stamp_page(two, 0)
    a, b = pg2.others
    assert not signing._overlaps(a, b)
    sts = validate(two, info.der)
    assert sts[0].intact and sts[0].valid and sts[0].docmdp_ok
    # fora da página volta para dentro
    assert signing.clamp_spot(pg, -50, 99999) == (0.0, pg.height - signing.STAMP_H)


def test_default_spot_per_document_follows_signed_copy(tmp):
    import signing
    from library import Library
    lib = Library(tmp / "Biblioteca", local_dir=tmp / "local")
    digital_pdf(lib.root / "Contrato.pdf", 3)
    lib.reload()
    item = lib.items[0]
    assert signing.document_spot(item) is None
    info, signer = cert(tmp)
    signed = signing.sign_item(lib, item, signer, info.name,
                               signing.SignOptions(page=1, spot=(0.6, 0.1), remember=True))
    assert signing.document_spot(lib.item(signed.id)) == (1, pytest.approx((0.6, 0.1)))
    assert signing.document_spot(lib.item(item.id)) == (1, pytest.approx((0.6, 0.1)))
    # guardado no library.json (continua depois de reabrir a biblioteca)
    lib2 = Library(tmp / "Biblioteca", local_dir=tmp / "local")
    assert signing.document_spot(lib2.item(signed.id)) == (1, pytest.approx((0.6, 0.1)))
    # a próxima assinatura, sem marcar a caixa, tira o padrão
    info2, signer2 = cert(tmp, "JOAO DA SILVA:12345678909", serial=99)
    signing.sign_item(lib, lib.item(signed.id), signer2, info2.name, signing.SignOptions(page=2, spot=(0.1, 0.1)))
    assert signing.document_spot(lib.item(signed.id)) is None


def test_placer_drag_moves_stamp_and_shows_serial(tmp):
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    import i18n
    import sign_ui
    import signing
    from library import Library
    i18n.set_language("pt")
    lib = Library(tmp / "Biblioteca", local_dir=tmp / "local")
    digital_pdf(lib.root / "Doc.pdf", 2)
    lib.reload()
    item = lib.items[0]
    info, _ = cert(tmp)

    class FakeApp:
        def setting(self, _k, default=None):
            return default

    place = sign_ui._StampPlacer(FakeApp(), item)
    assert place.ok
    assert place.page.index == 1, "sem padrão: última página"
    place.box.resize(480, 600)
    place.box.show()
    QTest.qWait(50)
    place.set_cert(info)
    assert any("1A2B3C4D5E6F708192A3B4C5D6E7F801" in x.replace(" ", "") or "1A2B3C4D" in x
               for x in place.preview.lines)
    assert place.preview.lines[-1] == "Verificável em: validar.iti.gov.br"
    before = place.spot()
    st = place.preview.stamp_rect()
    start = st.center().toPoint()
    QTest.mousePress(place.preview, Qt.LeftButton, Qt.NoModifier, start)
    QTest.mouseMove(place.preview, start - QPoint(40, 60))
    QTest.mouseRelease(place.preview, Qt.LeftButton, Qt.NoModifier, start - QPoint(40, 60))
    after = place.spot()
    assert after[0] < before[0] and after[1] < before[1]
    place.preview.setFocus()
    QTest.keyClick(place.preview, Qt.Key_Right)
    assert place.spot()[0] == pytest.approx(after[0] + 0.01, abs=1e-6)
    # trocar de página mantém a posição
    place.spin.setValue(1)
    assert place.page.index == 0
    assert place.spot()[0] == pytest.approx(after[0] + 0.01, abs=1e-6)
    assert not place.overlaps()
    assert signing.STAMP_H > 0
    place.box.close()


def test_stamp_page_is_read_in_the_isolated_reader_and_checked(tmp):
    """1.18: o PDF é lido no leitor isolado; a resposta dele é conferida (não é confiável)."""
    import signing
    from pdfops import UserError
    spec = signing._stamp_page_raw.isolated_spec
    assert spec.worker == "view" and "path" in spec.inputs
    ok = signing.StampPage(0, 1, 595.0, 842.0, [(1.0, 2.0, 230.0, 72.0)])
    assert signing._checked_page(ok) == ok
    for bad in (signing.StampPage(0, 1, float("nan"), 842.0, []),
                signing.StampPage(0, 1, 595.0, 1e12, []),
                signing.StampPage(3, 1, 595.0, 842.0, []),
                signing.StampPage(0, 1, 595.0, 842.0, [(1.0, 2.0, float("inf"), 3.0)])):
        with pytest.raises(UserError):
            signing._checked_page(bad)
    many = signing.StampPage(0, 1, 595.0, 842.0, [(1.0, 2.0, 3.0, 4.0)] * 5000)
    assert len(signing._checked_page(many).others) == signing.MAX_STAMPS_ON_PAGE


def test_long_alert_shows_every_line(monkeypatch):
    """O aviso do cofre (texto longo) aparecia cortado em cima e embaixo: a altura vinha da largura errada."""
    from PySide6.QtWidgets import QLabel, QWidget

    import ios_kit
    seen = {}

    def run(self):
        self._place()
        self.show()
        QApplication.processEvents()
        labels = [x for x in self.panel.findChildren(QLabel) if x.wordWrap()]
        seen["labels"] = [(x.height(), x.heightForWidth(x.width())) for x in labels]
        seen["panel"] = self.panel.geometry()
        seen["window"] = self.rect()
        seen["scroll"] = getattr(self, "scroll_text", None) is not None
        self.hide()
        return None

    monkeypatch.setattr(ios_kit._Overlay, "run", run)
    long_text = "\n".join(["• Uma linha longa de aviso, com bastante texto para quebrar em mais de uma linha."] * 8)
    for size, scroll_expected in (((1100, 800), False), ((900, 360), True)):
        w = QWidget()
        w.resize(*size)
        w.show()
        ios_kit.alert(w, "Título", long_text, [("Agora não", "cancel"), ("Continuar", "default")])
        assert seen["window"].contains(seen["panel"]), "o painel cabe na janela"
        for h, need in seen["labels"]:
            assert h >= need, f"texto cortado: {h} < {need}"
        assert seen["scroll"], "texto longo vai numa área que rola"
        if scroll_expected:
            assert seen["panel"].height() <= seen["window"].height() - 2 * ios_kit._Overlay.MARGIN
        w.close()
    # alerta curto continua estreito e sem rolagem
    w = QWidget()
    w.resize(1100, 800)
    w.show()
    ios_kit.alert(w, "Remover?", "O arquivo vai para a Lixeira.")
    assert seen["panel"].width() == 300 and not seen["scroll"]
    for h, need in seen["labels"]:
        assert h >= need
    w.close()


# --- Desligar o cofre ------------------------------------------------------------------------------------

def test_library_leaves_the_vault(tmp_path):
    import hashlib

    import summary
    import vault
    from library import Library
    from test_v119 import PW, SECRET, _library
    root, lib = _library(tmp_path)
    before = {i.rel: hashlib.sha256(i.path.read_bytes()).hexdigest() for i in lib.items}
    laudo = next(i for i in lib.items if "Laudo" in i.rel)
    lib.set_favorite(laudo, True)
    v, _ = vault.Vault.create(lib.meta_dir, PW)
    vault.set_current(v)
    lib.migrate_to_vault(v)
    item = next(i for i in lib.items if "Laudo" in i.rel)
    lib.apply_analysis(item.id, "x", Library.analyze(item.path))
    summary.add_excerpts(lib, item, [([1], SECRET)])
    solto = root / "Pasta" / "Solto.prumo"                          # .prumo que ainda não está na lista
    solto.write_bytes(v.seal(digital_pdf(tmp_path / "s.pdf", 1).read_bytes(), {"name": "Solto.pdf"}))
    assert lib.migrate_from_vault(v) >= 3
    assert lib.vault is None and not vault.Vault.exists(lib.meta_dir)
    assert not [p for p in root.rglob("*.prumo") if p.is_file()] and (lib.meta_dir / "library.json").exists()
    assert not (lib.meta_dir / "biblioteca.prumo").exists()
    after = {i.rel: hashlib.sha256(i.path.read_bytes()).hexdigest() for i in lib.items}
    for rel, digest in before.items():
        assert after[rel] == digest, f"{rel}: o PDF voltou igual"
    assert "Pasta/Solto.pdf" in after
    assert lib.item_by_path("Pasta/Laudo.pdf").meta.favorite
    store = list(Path(lib.root, *summary.STORE_DIR).glob("*.json"))
    assert store and not any(vault.is_sealed(p) for p in store)
    assert all(not f.read_bytes().startswith(b"PRL1") for f in lib.text_dir.glob("*.txt"))
    # reabrir sem cofre: biblioteca comum
    vault.set_current(None)
    lib2 = Library(root, local_dir=tmp_path / "local")
    assert lib2.vault is None and {i.rel for i in lib2.items} == set(after)


def test_window_disables_the_vault_only_with_the_password(tmp_path, monkeypatch):
    from PySide6.QtCore import QSettings

    import ios_kit
    import vault
    import vault_ui
    from app_window import MainWindow
    from test_v119 import PW, _library
    root, lib = _library(tmp_path)
    w = MainWindow(QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat), lib)
    w.resize(1000, 760)
    w.show()
    monkeypatch.setattr(vault_ui, "bitlocker_on", lambda: None)
    monkeypatch.setattr(vault_ui, "new_password_sheet", lambda *a, **k: PW)
    monkeypatch.setattr(vault_ui, "recovery_key_sheet", lambda win, code: None)
    answers = []

    def fake_alert(win, title, message="", buttons=(), text=None, **k):
        if text is not None:
            return (1, answers.pop(0)) if answers else (0, "")
        return 1
    monkeypatch.setattr(ios_kit, "alert", fake_alert)
    assert vault_ui.enable_vault(w) and w.lib.vault is not None
    answers[:] = ["senha errada"]                    # senha errada e depois cancela: nada muda
    assert vault_ui.disable_vault(w) is False
    assert w.lib.vault is not None and [p for p in root.rglob("*.prumo") if p.is_file()]
    w.settings.setValue("app_lock_failures", 0)
    answers[:] = [PW]
    assert vault_ui.disable_vault(w) is True
    assert w.lib.vault is None and vault.current() is None
    assert not [p for p in root.rglob("*.prumo") if p.is_file()] and {i.rel for i in w.lib.items} == {"Contestação.pdf", "Pasta/Laudo.pdf"}
    assert not w.lock_enabled, "sem cofre e sem senha do app, não há trava"
    w.hub.shutdown()
    w.close()
