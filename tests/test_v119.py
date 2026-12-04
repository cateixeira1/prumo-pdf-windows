"""
Versão 1.19.0: cofre (etapa 3 do projeto de segurança).

- Formato "Cofre Prumo v1" (docs/cofre-prumo-v1.md): senha com Argon2id, chave de recuperação, arquivos
  .prumo em blocos AES-256-GCM, qualquer alteração recusada; vetores de teste para o iPhone.
- Biblioteca cifrada: PDFs, metadados, texto extraído, miniaturas e resumos; nada do conteúdo em texto
  claro no disco; o leitor isolado recebe o PDF decifrado só na memória.
- Trancar apaga a chave-mestra.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import digital_pdf  # noqa: E402

import vault  # noqa: E402

VECTORS = ROOT / "tests" / "data" / "cofre_v1"
SECRET = "Indenização sigilosa XQZ-7741"
PW = "frase longa do cofre 2026"


@pytest.fixture(autouse=True)
def _no_current_vault():
    yield
    vault.set_current(None)


@pytest.fixture(scope="module")
def made(tmp_path_factory):
    d = tmp_path_factory.mktemp("cofre")
    v, code = vault.Vault.create(d, PW)
    return d, v, code


# --- Formato ------------------------------------------------------------------------------------

def test_vectors_open_with_password_and_recovery_key():
    info = json.loads((VECTORS / "vetores.json").read_text(encoding="utf-8"))
    for how in ("password", "recovery"):
        v = vault.Vault.load(VECTORS / "cofre.prumo")
        assert (v.unlock_password(info["password"]) if how == "password" else v.unlock_recovery(info["recovery"]))
        data, meta = v.open((VECTORS / "exemplo.prumo").read_bytes(), want_meta=True)
        assert hashlib.sha256(data).hexdigest() == info["exemplo_sha256"] and meta["name"] == "exemplo.pdf"
        big = v.open((VECTORS / "grande.prumo").read_bytes())
        assert len(big) == info["grande_size"] and hashlib.sha256(big).hexdigest() == info["grande_sha256"]
        assert bytes(v._master) == bytes.fromhex(info["master_hex"])


def test_wrong_password_and_recovery_typos(made):
    d, v, code = made
    w = vault.Vault.load(d / vault.KEYFILE_NAME)
    assert not w.unlock_password("outra senha qualquer")
    assert not w.unlocked
    sloppy = code.lower().replace("-", " ").replace("o", "0")      # minúsculas, espaços, 0 no lugar de O
    assert w.unlock_recovery(sloppy)
    bad = code[:-1] + ("A" if code[-1] != "A" else "B")
    with pytest.raises(vault.VaultError):
        vault.parse_recovery(bad)                                   # grupo de conferência pega o erro
    with pytest.raises(vault.VaultError):
        vault.parse_recovery("ABCD-EFGH")


def test_any_change_is_refused(made):
    d, v, _ = made
    data = os.urandom(2 * vault.CHUNK + 777)
    blob = bytearray(v.seal(data, {"name": "x.pdf"}))
    assert v.open(bytes(blob)) == data
    meta_len = struct.unpack("<I", blob[104:108])[0]
    body = vault.HEAD_SIZE + meta_len
    for pos in (10, 30, 60, 110, vault.HEAD_SIZE + 3, body + 5, len(blob) - 1):    # cabeçalho, metadados, blocos
        b = bytearray(blob)
        b[pos] ^= 0x01
        with pytest.raises(vault.VaultError):
            v.open(bytes(b))
    step = vault.CHUNK + vault.TAG
    chunks = [blob[body + i * step: body + (i + 1) * step] for i in range(3)]
    swapped = bytes(blob[:body]) + bytes(chunks[1]) + bytes(chunks[0]) + bytes(chunks[2])
    with pytest.raises(vault.VaultDamaged):
        v.open(swapped)                                           # blocos fora de ordem
    with pytest.raises(vault.VaultDamaged):
        v.open(bytes(blob[:body + 2 * step]))                     # último bloco cortado
    other, _ = vault.Vault.create(d / "outro", "outra frase longa 99")
    with pytest.raises(vault.WrongVault):
        other.open(bytes(blob))


def test_every_write_uses_a_new_file_key(made):
    _, v, _ = made
    a, b = v.seal(b"mesmo conteudo"), v.seal(b"mesmo conteudo")
    assert a[24:104] != b[24:104] and a != b


def test_change_password_rewraps_only(made, tmp_path):
    d, v, code = made
    blob = v.seal(b"conteudo")
    keyfile = d / vault.KEYFILE_NAME
    v.change_password("senha nova bem comprida")
    w = vault.Vault.load(keyfile)
    assert not w.unlock_password(PW) and w.unlock_password("senha nova bem comprida")
    assert w.open(blob) == b"conteudo"
    new_code = v.new_recovery()
    w2 = vault.Vault.load(keyfile)
    assert not w2.unlock_recovery(code) and w2.unlock_recovery(new_code)
    v.change_password(PW)


def test_lock_zeroes_the_master_key(made):
    d, _, _ = made
    v = vault.Vault.load(d / vault.KEYFILE_NAME)
    assert v.unlock_password(PW)
    buf = v._master
    v.lock()
    assert v._master is None and bytes(buf) == bytes(len(buf)) and not v._subkeys
    with pytest.raises(vault.VaultLocked):
        v.seal(b"x")


def test_keyfile_parameters_are_checked(made, tmp_path):
    d, _, _ = made
    data = json.loads((d / vault.KEYFILE_NAME).read_text(encoding="utf-8"))
    data["password"]["memory_kib"] = 1                       # parâmetro absurdo (ataque de rebaixamento)
    f = tmp_path / vault.KEYFILE_NAME
    f.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(vault.VaultDamaged):
        vault.Vault.load(f).unlock_password(PW)
    data["version"] = 2
    f.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(vault.VaultError):
        vault.Vault.load(f)


# --- Biblioteca cifrada --------------------------------------------------------------------------

def _library(tmp_path):
    from library import Library
    root = tmp_path / "Prumo PDF"
    root.mkdir()
    digital_pdf(root / "Contestação.pdf", pages=3, label=SECRET)
    (root / "Pasta").mkdir()
    digital_pdf(root / "Pasta" / "Laudo.pdf", pages=2, label=SECRET)
    lib = Library(root, local_dir=tmp_path / "local")
    return root, lib


def _plaintext_files(base: Path) -> list[str]:
    """Arquivos com conteúdo em texto claro: um PDF (%PDF-), uma miniatura (PNG) ou o texto extraído."""
    needles = (b"%PDF-", b"\x89PNG", "sigilosa xqz-7741".encode("utf-8"), "sigilosa XQZ-7741".encode("utf-8"))
    hits = []
    for p in base.rglob("*"):
        if p.is_file():
            try:
                data = p.read_bytes()
            except OSError:
                continue
            if any(n in data for n in needles):
                hits.append(str(p))
    return hits


def test_library_inside_the_vault(tmp_path):
    import core
    import pdfops
    from library import Library
    root, lib = _library(tmp_path)
    laudo = next(i for i in lib.items if "Laudo" in i.rel)
    lib.set_favorite(laudo, True)
    assert _plaintext_files(root), "o PDF de teste tem o texto procurado"
    v, _ = vault.Vault.create(lib.meta_dir, PW)
    vault.set_current(v)
    assert lib.migrate_to_vault(v) == 2
    assert sorted(i.rel for i in lib.items) == ["Contestação.prumo", "Pasta/Laudo.prumo"]
    assert not list(root.rglob("*.pdf")) and not (lib.meta_dir / "library.json").exists()
    assert vault.is_sealed(lib.meta_dir / "biblioteca.prumo")
    laudo = next(i for i in lib.items if "Laudo" in i.rel)
    assert laudo.meta.favorite
    # análise e leitura pelo leitor isolado, com o PDF decifrado só na memória
    from library import Library as L
    r = L.analyze(laudo.path)
    assert r["page_count"] == 2 and SECRET.split()[0].lower() in r["text"].lower()
    lib.apply_analysis(laudo.id, "x", r)
    assert lib.search("sigilosa") == [lib.item(laudo.id)]
    # alteração no lugar continua cifrada
    lib.modify(laudo, lambda p: pdfops.remove(p, [2]))
    assert vault.is_sealed(lib.item(laudo.id).path) and core.page_count(lib.item(laudo.id).path) == 1
    # PDF solto na pasta é cifrado ao recarregar
    digital_pdf(root / "Pasta" / "Solto.pdf", pages=1, label=SECRET)
    lib.reload()
    assert lib.strays_sealed == 1 and not list(root.rglob("*.pdf"))
    assert _plaintext_files(tmp_path) == []           # biblioteca, cópias locais e temporários deste teste
    # reabrir: só com o cofre aberto
    v.lock()
    with pytest.raises(vault.VaultLocked):
        Library(root, local_dir=tmp_path / "local")
    w = vault.Vault.load(lib.meta_dir / vault.KEYFILE_NAME)
    assert w.unlock_password(PW)
    vault.set_current(w)
    lib2 = Library(root, local_dir=tmp_path / "local")
    assert {i.rel for i in lib2.items} == {"Contestação.prumo", "Pasta/Laudo.prumo", "Pasta/Solto.prumo"}
    assert next(i for i in lib2.items if "Laudo" in i.rel).meta.favorite


def test_locked_library_does_nothing(tmp_path):
    root, lib = _library(tmp_path)
    v, _ = vault.Vault.create(lib.meta_dir, PW)
    vault.set_current(v)
    lib.migrate_to_vault(v)
    before = [i.rel for i in lib.items]
    v.lock()
    assert lib.locked
    digital_pdf(root / "novo.pdf", pages=1)
    lib.reload()
    lib.save_meta()
    assert [i.rel for i in lib.items] == before and (root / "novo.pdf").exists()   # nada lido, nada cifrado


def test_imports_conversions_and_exports(tmp_path):
    import convert
    import summary
    import winsys
    from PIL import Image
    root, lib = _library(tmp_path)
    v, _ = vault.Vault.create(lib.meta_dir, PW)
    vault.set_current(v)
    lib.migrate_to_vault(v)
    outside = digital_pdf(tmp_path / "de fora.pdf", pages=1, label=SECRET)
    item = lib.import_files([outside])[0]
    assert item.rel == "de fora.prumo" and vault.is_sealed(item.path)
    meta = v.open(item.path.read_bytes(), want_meta=True)[1]
    assert meta["name"] == "de fora.pdf"
    img = tmp_path / "foto.png"
    Image.new("RGB", (60, 40), "blue").save(img)
    res = convert.convert([img], work_dir=lib.temp_path().with_suffix(""))
    new = lib.adopt(res.created[0], "foto", "")
    assert vault.is_sealed(new.path) and new.path.suffix == ".prumo"
    resumo = summary.add_excerpts(lib, item, [([1], SECRET)])
    assert vault.is_sealed(resumo.path)
    store = list(Path(lib.root, *summary.STORE_DIR).glob("*.json"))
    assert store and all(vault.is_sealed(p) for p in store)
    # a cópia exportada sai decifrada (é a saída explícita do cofre)
    out = tmp_path / "exportado.pdf"
    vault.write_doc(out, vault.read_doc(item.path))
    assert out.read_bytes().startswith(b"%PDF")
    assert _plaintext_files(lib.root) == [] and _plaintext_files(tmp_path / "local") == []
    _ = winsys


def test_thumbnail_cache_is_sealed(tmp_path):
    import os as _os
    _os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QEventLoop, QTimer
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from services import Thumbnails
    root, lib = _library(tmp_path)
    v, _ = vault.Vault.create(lib.meta_dir, PW)
    vault.set_current(v)
    lib.migrate_to_vault(v)
    item = lib.items[0]
    th = Thumbnails(lib.thumbs_dir)
    done = []
    th.ready.connect(done.append)
    th.get(item.path, item.version, 0, 200)
    loop = QEventLoop()
    for _ in range(300):
        if done:
            break
        QTimer.singleShot(50, loop.quit)
        loop.exec()
    th.pool.waitForDone(5000)
    files = list(lib.thumbs_dir.glob("*.png"))
    assert done and files and all(f.read_bytes().startswith(b"PRL1") for f in files)
    th2 = Thumbnails(lib.thumbs_dir)
    th2.get(item.path, item.version, 0, 200)           # lê do disco, decifrando
    th2.pool.waitForDone(5000)


def _wait(cond, timeout=20.0):
    from PySide6.QtCore import QEventLoop, QTimer
    import time as _t
    end = _t.monotonic() + timeout
    while not cond() and _t.monotonic() < end:
        loop = QEventLoop()
        QTimer.singleShot(50, loop.quit)
        loop.exec()
    return cond()


def test_window_enables_locks_and_unlocks_the_vault(tmp_path, monkeypatch):
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    import ios_kit
    import vault_ui
    from app_window import MainWindow
    root, lib = _library(tmp_path)
    w = MainWindow(QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat), lib)
    w.resize(1000, 760)
    w.show()
    shown = {}
    monkeypatch.setattr(vault_ui, "bitlocker_on", lambda: None)
    monkeypatch.setattr(vault_ui, "new_password_sheet", lambda *a, **k: PW)
    monkeypatch.setattr(vault_ui, "recovery_key_sheet", lambda win, code: shown.setdefault("code", code))
    monkeypatch.setattr(vault_ui, "alert", lambda *a, **k: 1, raising=False)
    monkeypatch.setattr(ios_kit, "alert", lambda *a, **k: 1)
    assert vault_ui.enable_vault(w)
    assert w.lib.vault is not None and vault.parse_recovery(shown["code"])
    assert {i.rel for i in w.lib.items} == {"Contestação.prumo", "Pasta/Laudo.prumo"}
    assert w.lock_enabled
    item = w.lib.items[0]
    w.read(item)
    assert _wait(lambda: w.stack.count() > 1)
    w.lock_now()
    assert w.is_locked and not w.lib.vault.unlocked and w.stack.count() == 1        # documentos fechados
    assert w.lib.locked
    assert w._try_unlock("senha errada") is False
    assert w._try_unlock(PW) is True and w.lib.vault.unlocked
    w.lock.hide()
    w._after_unlock()
    assert {i.rel for i in w.lib.items} == {"Contestação.prumo", "Pasta/Laudo.prumo"}
    w.hub.shutdown()
    w.close()


def test_version():
    import core
    assert core.APP_VERSION >= "1.19.0"


def test_container_temp_cleanup_spares_live_readers():
    """A limpeza da pasta do AppContainer não pode apagar a pasta de um leitor de outro processo do Prumo."""
    import sandbox
    assert sandbox._leitor_pid("prumo-leitor-1234-abcd") == 1234
    assert sandbox._leitor_pid("prumo-leitor-abcd") is None
    assert sandbox._leitor_pid("tmp123") is None
    if sys.platform != "win32":
        return
    import subprocess
    import winsandbox
    temp = Path(winsandbox.container().temp)
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    live = temp / f"prumo-leitor-{os.getpid()}-teste"
    gone = temp / f"prumo-leitor-{dead.pid}-teste"
    recent = temp / "prumo_job_teste_recente"
    for d in (live, gone, recent):
        d.mkdir(exist_ok=True)
        (d / "tmpx.pdf").write_bytes(b"x")
    old, sandbox._cleaned = sandbox._cleaned, False
    try:
        sandbox._clean_container_temp_once()
        assert live.exists() and recent.exists()
        assert not gone.exists() or sandbox._process_alive(dead.pid)   # PID reaproveitado: fica, por segurança
    finally:
        sandbox._cleaned = old
        import shutil
        for d in (live, gone, recent):
            shutil.rmtree(d, ignore_errors=True)
