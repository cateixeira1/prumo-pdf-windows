"""
Versão 1.18.0: leitor isolado (etapa 2 do projeto de segurança).

- PDFs e imagens recebidos são lidos num processo separado (sandbox_worker). No Windows ele roda num
  AppContainer sem capacidades, preso num Job Object: sem acesso aos arquivos do usuário, sem rede, sem
  criar processos, com memória limitada.
- O Prumo só recebe dados simples (JSON e pixels), conferidos campo a campo.
- Se o leitor cair ou passar do tempo, o arquivo fica marcado e a janela continua aberta.
"""

from __future__ import annotations

import io
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fixtures import digital_pdf, scanned_pdf  # noqa: E402

import sandbox  # noqa: E402
import sandbox_proto as proto  # noqa: E402

WINDOWS = os.name == "nt"


@pytest.fixture(scope="module")
def pdfs(tmp_path_factory):
    d = tmp_path_factory.mktemp("leitor")
    return {"digital": digital_pdf(d / "digital.pdf", pages=4, label="Indenização teste"),
            "scan": scanned_pdf(d / "scan.pdf", pages=1)}


# --- Protocolo ---------------------------------------------------------------------------

def test_protocol_roundtrip_and_rejects_garbage():
    buf = io.BytesIO()
    proto.send(buf, {"op": "x", "n": [1, 2]}, [b"abc", bytearray(b"de"), memoryview(b"fgh")])
    buf.seek(0)
    head, blobs = proto.recv(buf)
    assert head == {"op": "x", "n": [1, 2]} and [bytes(b) for b in blobs] == [b"abc", b"de", b"fgh"]
    with pytest.raises(proto.ProtocolError):
        proto.recv(io.BytesIO(b"XXXX" + b"\0" * 8))
    with pytest.raises(proto.ProtocolError):           # cabeçalho gigante: recusado antes de ler
        proto.recv(io.BytesIO(proto.MAGIC + struct.pack("<II", proto.MAX_HEADER + 1, 0)))
    with pytest.raises(proto.ProtocolError):           # blocos acima do limite total
        proto.recv(io.BytesIO(proto.MAGIC + struct.pack("<II", 2, 1) + struct.pack("<Q", 10 ** 12) + b"{}"),
                   max_total=1000)
    with pytest.raises(proto.ProtocolError):           # cabeçalho que não é um objeto JSON
        proto.recv(io.BytesIO(proto.MAGIC + struct.pack("<II", 2, 0) + b"[]"))
    with pytest.raises(EOFError):
        proto.recv(io.BytesIO(proto.MAGIC + struct.pack("<II", 10, 0) + b"{}"))


def test_protocol_has_no_pickle():
    for name in ("sandbox_proto.py", "sandbox.py", "sandbox_worker.py"):
        src = (ROOT / "app" / name).read_text(encoding="utf-8")
        import re
        assert not re.search(r"\bimport (pickle|marshal|shelve)\b|\b(pickle|marshal)\.loads?\(", src), name


# --- O leitor isolado faz o trabalho ---------------------------------------------------------

def test_reading_goes_through_the_isolated_reader(pdfs):
    import core
    import reader_text
    from library import Library
    w, h, stride, data = sandbox.render(pdfs["digital"], 0, 600)
    assert w == 600 and stride >= w * 4 and len(data) == stride * h
    assert len(sandbox.page_sizes(pdfs["digital"])) == 4
    info = core.analyze_pdf(pdfs["digital"], with_text=True)
    assert info.error is None and info.page_count == 4 and "EXCEL" in info.texts[0]
    assert core.page_count(pdfs["digital"]) == 4 and len(core.extract_text(pdfs["digital"])) == 4
    assert core.analyze_pdf(pdfs["scan"]).pages[0].needs_ocr
    hits, any_text = sandbox.search(pdfs["digital"], "indenizacao", 0, 4)
    assert any_text and hits and hits[0][0] == 0
    tl = reader_text.TextLayer(pdfs["digital"])
    assert tl.count == 4 and tl.has_text(0) and tl.text(0, 0, 5) == tl.page_text(0)[:5]
    assert tl.pdf_rects(0, 0, 5) and tl.word_at(0, *_center(tl, 0)) is not None
    r = Library.analyze(pdfs["digital"])
    assert r["page_count"] == 4 and r["status"] == "digital" and r["ocr_pages"] == []
    assert sandbox.worker("view").pid != os.getpid()


def _center(tl, page):
    box = next(b for b in tl._entry(page)[3] if b)
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def test_window_process_does_not_load_pdfium(pdfs, tmp_path):
    """A janela pede tudo ao leitor isolado: o PDFium nem chega a ser carregado no processo do Prumo."""
    code = (
        "import sys; sys.path[:0] = [%r, %r]\n"
        "import core, reader, reader_text, services\n"
        "from library import Library\n"
        "p = %r\n"
        "core.analyze_pdf(p, True); core.page_count(p); core.extract_text(p); Library.analyze(p)\n"
        "reader.page_sizes(p); reader_text.TextLayer(p).page_text(0); reader_text.page_texts(p)\n"
        "import sandbox; sandbox.render(p, 0, 300); sandbox.search(p, 'teste', 0, 2)\n"
        "import pdfops, annotations, forms, signing, shutil, tempfile, os\n"
        "q = os.path.join(tempfile.mkdtemp(), 'c.pdf'); shutil.copy(p, q)\n"
        "pdfops.page_count(q); pdfops.page_boxes(q); pdfops.remove(q, [1]); annotations.read_marks(q)\n"
        "forms.load(q); signing.signature_count(q); signing.describe_signatures(q); pdfops.is_encrypted(q)\n"
        "print('PDFIUM', 'pypdfium2' in sys.modules, 'pikepdf' in sys.modules or 'pyhanko' in sys.modules)\n"
    ) % (str(ROOT / "app"), str(ROOT / "tests"), str(pdfs["digital"]))
    env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180, env=env)
    assert "PDFIUM False False" in out.stdout, out.stdout + out.stderr


def test_bad_answers_are_refused(pdfs, monkeypatch):
    import core
    from library import Library
    with pytest.raises(ValueError):
        core.docinfo_from_dict("x.pdf", {"pages": [[1, 2, 0.5, True, "outra coisa"]]})
    with pytest.raises(ValueError):
        core.docinfo_from_dict("x.pdf", {"pages": [["1", 2, 0.5, True, "digital"]]})
    with pytest.raises(ValueError):
        Library.check_analysis({"page_count": "muitas", "ocr_pages": []})
    with pytest.raises(ValueError):
        Library.check_analysis({"ocr_pages": [True]})

    def fake_call(self, op, args=None, blobs=(), timeout=60.0, doc=None):
        return {"ok": True, "width": 10, "height": 10, "stride": 40}, [b"curto"]
    monkeypatch.setattr(sandbox.Worker, "call", fake_call)
    with pytest.raises(sandbox.SandboxError):
        sandbox.render(pdfs["digital"], 0, 10)


# --- Funções de arquivo no leitor isolado (@isolation.isolated) -------------------------------

def test_file_operations_run_in_the_isolated_reader(pdfs, tmp_path):
    import shutil

    import annotations
    import compress
    import convert
    import core
    import pdfops
    w = sandbox.worker("batch")
    w.ensure_started()
    calls_before = w.starts
    work = tmp_path / "ops.pdf"
    shutil.copy(pdfs["digital"], work)
    assert pdfops.page_count(work) == 4
    assert pdfops.remove(work, [4]) == 3 and pdfops.page_count(work) == 3       # alterado no lugar
    out = tmp_path / "extraido.pdf"
    assert pdfops.extract(work, out, [1, 2]) == 2 and pdfops.page_count(out) == 2
    parts = pdfops.split(work, 3, lambda n: tmp_path / f"parte{n}.pdf")
    assert [pdfops.page_count(p) for p in parts] == [1, 1, 1]
    merged = tmp_path / "junto.pdf"
    assert core.merge_pdfs([out, parts[0]], merged) == 3
    assert pdfops.number_pages(work) == 3 and pdfops.LAST_NUMBERING.numbered == 3
    made = annotations.add_to_file(work, [(0, [(50.0, 700.0, 200.0, 720.0)], "green", "trecho")])
    marks = annotations.read_marks(work)
    assert made and marks[0][0].ref == made[0][1] and isinstance(marks[0][0], annotations.Mark)
    seen = []
    res = compress.compress(pdfs["scan"], tmp_path / "menor.pdf", "high", progress=lambda i, t: seen.append((i, t)))
    assert isinstance(res, compress.Result) and (tmp_path / "menor.pdf").exists() and seen
    page = tmp_path / "pagina.html"
    img = tmp_path / "foto.png"
    from PIL import Image
    Image.new("RGB", (40, 30), "red").save(img)
    page.write_text('<html><body><h1>Título</h1><img src="foto.png"><img src="https://exemplo.com/x.png"></body></html>',
                    encoding="utf-8")
    res = convert.convert([page], work_dir=tmp_path / "conv")
    assert res.failed == [] and core.analyze_pdf(res.created[0], True).texts[0].strip().startswith("Título")
    with pytest.raises(pdfops.UserError):
        pdfops.remove(work, [99])
    assert w.starts == calls_before        # tudo no mesmo leitor, sem cair


def test_only_marked_functions_can_be_called(pdfs):
    w = sandbox.worker("batch")
    for fn in ("os.system", "pdfops._open", "subprocess.run", "pdfops.UserError", "library.Library.analyze"):
        with pytest.raises(sandbox.SandboxError) as e:
            w.call("call", {"fn": fn, "args": {}})
        assert e.value.kind == "PermissionError", (fn, e.value.kind)


def test_typed_json_refuses_what_was_not_asked():
    import annotations
    import typed_json
    mark = annotations.Mark(0, "r", (1.0, 0.0, 0.0), [(1.0, 2.0, 3.0, 4.0)], "x")
    data = typed_json.dump({0: [mark]})
    assert typed_json.load(data, dict[int, list[annotations.Mark]]) == {0: [mark]}
    bad = typed_json.dump({0: [mark]})
    bad["__map__"][0][1][0]["__dc__"] = "Outra"
    with pytest.raises(typed_json.TypeMismatch):
        typed_json.load(bad, dict[int, list[annotations.Mark]])
    extra = typed_json.dump(mark)
    extra["codigo"] = "import os"
    with pytest.raises(typed_json.TypeMismatch):
        typed_json.load(extra, annotations.Mark)
    with pytest.raises(typed_json.TypeMismatch):
        typed_json.load(True, int)
    with pytest.raises(typed_json.TypeMismatch):
        typed_json.load({"__dc__": "Mark", "page": "0", "ref": "r", "color": [1, 0, 0]}, annotations.Mark)


# --- P11: limites ----------------------------------------------------------------------------

def test_image_bomb_is_refused_in_the_reader(tmp_path):
    import convert
    from PIL import Image
    bomb = tmp_path / "bomba.png"
    Image.new("1", (20000, 20000)).save(bomb, optimize=True)       # 400 milhões de pixels, arquivo pequeno
    assert bomb.stat().st_size < 2_000_000
    res = convert.convert([bomb], work_dir=tmp_path / "w")
    assert res.created == [] and res.failed == [("bomba.png", convert.IMAGE_TOO_BIG)], res.failed
    assert sandbox.worker("batch").call("ping")[0]["ok"]


def test_unsafe_analysis_marks_the_item(tmp_path):
    from library import Library
    root = tmp_path / "Prumo PDF"
    root.mkdir()
    digital_pdf(root / "a.pdf", pages=1)
    lib = Library(root, local_dir=tmp_path / "local")
    item = lib.items[0]
    lib.apply_analysis(item.id, "sig", {"error": sandbox.UNSAFE_MESSAGE, "unsafe": True, "page_count": None,
                                       "status": None, "ocr_pages": [], "text": ""})
    assert lib.item(item.id).meta.unsafe is True


# --- P12: marca de "baixado da internet" -----------------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="Zone.Identifier só existe no NTFS do Windows")
def test_internet_mark_follows_copies_and_derived_files(tmp_path, pdfs):
    import shutil

    import convert
    import pdfops
    import winsys
    from library import Library
    mark = "[ZoneTransfer]\r\nZoneId=3\r\nHostUrl=https://exemplo.com/a.pdf\r\n"
    src = tmp_path / "baixado.pdf"
    shutil.copy(pdfs["digital"], src)
    assert winsys.write_zone(src, mark) and convert.from_internet(src)
    root = tmp_path / "Prumo PDF"
    root.mkdir()
    lib = Library(root, local_dir=tmp_path / "local")
    item = lib.import_files([src])[0]
    assert winsys.zone_id(winsys.read_zone(item.path)) == 3               # cópia na biblioteca
    lib.modify(item, lambda p: pdfops.remove(p, [1]))
    assert winsys.zone_id(winsys.read_zone(item.path)) == 3               # alterada no lugar
    dup = lib.duplicate(lib.item(item.id))
    assert winsys.zone_id(winsys.read_zone(dup.path)) == 3
    img = tmp_path / "foto.png"
    from PIL import Image
    Image.new("RGB", (60, 40), "blue").save(img)
    winsys.write_zone(img, mark)
    res = convert.convert([img], work_dir=tmp_path / "conv")
    assert winsys.zone_id(winsys.read_zone(res.created[0])) == 3          # PDF convertido
    new = lib.adopt(res.created[0], "convertido", "")
    assert winsys.zone_id(winsys.read_zone(new.path)) == 3


# --- Falha controlada ----------------------------------------------------------------------

def test_crash_is_contained_and_the_file_is_remembered(pdfs, tmp_path):
    w = sandbox.Worker("teste-queda")
    try:
        w.ensure_started()
        first = w.pid
        victim = digital_pdf(tmp_path / "vitima.pdf", pages=1)
        with pytest.raises(sandbox.SandboxCrashed):
            w.call("crash", doc=sandbox.Doc(victim))
        assert sandbox.is_unsafe(victim)
        with pytest.raises(sandbox.SandboxCrashed):          # não volta a tentar o mesmo arquivo
            w.call("page_count", doc=sandbox.Doc(victim))
        head, _ = w.call("page_count", doc=sandbox.Doc(pdfs["digital"]))   # o próximo pedido abre outro leitor
        assert head["count"] == 4 and w.pid != first and w.crashes == 1
    finally:
        w.stop()


def test_timeout_kills_the_reader(tmp_path):
    w = sandbox.Worker("teste-tempo")
    try:
        w.ensure_started()
        with pytest.raises(sandbox.SandboxTimeout):
            w.call("crash", {"hang": True}, timeout=3, doc=sandbox.Doc(b"%PDF-1.4 tempo"))
        assert w.call("ping")[0]["ok"]
    finally:
        w.stop()


def test_analysis_of_a_crashing_file_is_marked(pdfs, monkeypatch):
    import core
    from library import Library

    def boom(self, op, args=None, blobs=(), timeout=60.0, doc=None):
        raise sandbox.SandboxCrashed()
    monkeypatch.setattr(sandbox.Worker, "call", boom)
    r = Library.analyze(pdfs["digital"])
    assert r["error"] == sandbox.UNSAFE_MESSAGE and r["unsafe"] and r["page_count"] is None
    assert core.analyze_pdf(pdfs["digital"]).error == sandbox.UNSAFE_MESSAGE


def test_render_failure_returns_none(pdfs, monkeypatch):
    import services

    def boom(self, op, args=None, blobs=(), timeout=60.0, doc=None):
        raise sandbox.SandboxTimeout()
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setattr(sandbox.Worker, "call", boom)
    assert services.render_page(pdfs["digital"], 0, 300) is None


# --- Isolamento de verdade (Windows) -------------------------------------------------------

@pytest.mark.skipif(not WINDOWS, reason="AppContainer só existe no Windows")
def test_appcontainer_blocks_files_network_and_processes(tmp_path):
    secret = Path(tempfile.mkdtemp(prefix="prumo-teste-")) / "segredo.txt"
    secret.write_text("não pode ser lido", encoding="utf-8")
    docs = Path.home() / "Documents"
    docs.mkdir(exist_ok=True)
    other = docs / "prumo-teste-segredo.txt"
    other.write_text("também não", encoding="utf-8")
    w = sandbox.worker("probe")
    try:
        level = w.ensure_started()
        assert level == "appcontainer", w.start_errors
        r = sandbox.probe([str(secret), str(other), str(tmp_path)], str(Path.home()))
        assert r["appcontainer"] is True and r["integrity"] == 0x1000, r    # baixa integridade
        assert all(v != "ok" for v in r["read"].values()), r
        assert r["write"] != "ok" and r["list"] != "ok", r
        assert r["network"] != "ok", r
        assert r["process"] != "ok", r
        assert r["temp_write"] == "ok", r                  # a pasta temporária do próprio leitor funciona
    finally:
        other.unlink()


@pytest.mark.skipif(not WINDOWS, reason="AppContainer só existe no Windows")
def test_ocr_runs_inside_the_appcontainer(tmp_path):
    import core
    import ocr_runner
    import winsandbox
    tess = core.find_tesseract()
    if tess is None:
        pytest.skip("sem Tesseract neste computador")
    winsandbox.grant_read(str(Path(tess).parent))      # no CI, o Tesseract dos testes fica fora de Arquivos de Programas
    src = scanned_pdf(tmp_path / "scan.pdf", pages=1)
    out = tmp_path / "ocr.pdf"
    job = {"input": str(src), "output": str(out), "language": "por", "max_precision": False, "jobs": 2,
           "deskew": True, "allow_signed": False, "save_txt": True}
    code, events = ocr_runner.run_sandboxed_ocr(job, timeout=280)
    errors = [e for e in events if e.get("type") == "error"]
    assert code == 0 and not errors, (code, errors, events[-3:])
    assert out.exists() and out.with_suffix(".txt").exists()
    assert core.analyze_pdf(out).pages[0].chars > 0
    done = [e for e in events if e.get("type") == "done"][-1]
    assert done["output"] == str(out)                    # o caminho de verdade, não o da pasta do contêiner


@pytest.mark.skipif(not WINDOWS, reason="Job Object só existe no Windows")
def test_memory_limit(tmp_path):
    w = sandbox.Worker("teste-memoria", memory=300 * 1024 * 1024)
    try:
        w.ensure_started()
        assert w.call("alloc", {"mb": 50})[0]["size"] == 50 * 1024 * 1024
        with pytest.raises(sandbox.SandboxError) as e:
            w.call("alloc", {"mb": 600})
        assert e.value.kind in ("memory", "crashed"), e.value.kind
        assert w.call("ping")[0]["ok"]
    finally:
        w.stop()


@pytest.mark.skipif(not WINDOWS, reason="Windows")
def test_low_integrity_fallback_cannot_write_user_files(tmp_path):
    """Plano B: sem AppContainer, o leitor roda com baixa integridade e não grava nos arquivos do usuário."""
    w = sandbox.Worker("teste-planob")
    w._levels = ["low_integrity"]
    try:
        try:
            level = w.ensure_started()
        except sandbox.SandboxError as exc:
            pytest.fail(f"plano B não abriu: {getattr(exc, 'detail', '')} | {w.start_errors}")
        assert level == "low_integrity", w.start_errors
        head, _ = w.call("probe", {"read": [], "write_dir": str(tmp_path), "host": "127.0.0.1", "port": 9})
        assert head["integrity"] == 0x1000 and head["appcontainer"] is False, head
        assert head["write"] != "ok" and head["process"] != "ok", head
    finally:
        w.stop()


def test_worker_module_does_not_import_qt():
    code = ("import sys; sys.path.insert(0, %r); import sandbox_worker, sandbox_proto, isolation, core, reader_text;"
            "print('QT', any(m.startswith('PySide6') for m in sys.modules))") % str(ROOT / "app")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert "QT False" in out.stdout, out.stdout + out.stderr


def test_version():
    import core
    assert core.APP_VERSION == "1.18.0"
    assert '#define AppVersion "1.18.0"' in (ROOT / "build" / "PrumoPDF.iss").read_text(encoding="utf-8")
