"""
Resumo de um PDF: os trechos escolhidos no leitor ("Adicionar ao resumo deste PDF") vão para um
PDF à parte, "Nome - resumo.pdf", na mesma pasta do original. Embaixo de cada trecho, em letra
menor, vai de onde ele saiu: "Trecho extraído da página 10" ou "das páginas 10-11".

Os trechos ficam anotados em <biblioteca>/.prumo/resumos/<código>.json (o mesmo formato no iPhone),
para o resumo ser refeito inteiro a cada trecho novo, sem repetir o cabeçalho. Se o resumo foi
mudado em outro programa (ou num aparelho sem essa anotação), as páginas que ele já tem ficam como
estão e os trechos novos entram depois delas: nada do que já estava lá se perde.
"""

from __future__ import annotations

import hashlib
import json
import time
import unicodedata
from pathlib import Path

from isolation import isolated

SUFFIX = " - resumo"           # em português; o nome novo usa o idioma do app ("Nome - summary" em inglês)
NAME_TEMPLATE = "{} - resumo"
STORE_DIR = ("." + "prumo", "resumos")


def summary_name(item) -> str:
    import i18n
    return i18n.trf(NAME_TEMPLATE, item.name)


def _rel(item, name: str) -> str:
    ext = Path(item.rel).suffix or ".pdf"          # .prumo no cofre
    return f"{item.folder}/{name}{ext}" if item.folder else f"{name}{ext}"


def summary_rel(item, lib=None) -> str:
    """Caminho do resumo: o que já existe (em qualquer idioma) ou o nome novo no idioma do app."""
    found = find_summary(lib, item) if lib is not None else None
    return found.rel if found is not None else _rel(item, summary_name(item))


def find_summary(lib, item):
    """O resumo deste PDF, se já existir na mesma pasta (com o nome em qualquer idioma do app)."""
    import i18n
    for name in i18n.suffixed_names(item.name, NAME_TEMPLATE):
        found = lib.item_by_path(_rel(item, name))
        if found is not None:
            return found
    return None


def pages_label(pages: list[int], lang: str | None = None) -> str:
    """[10] → "Trecho extraído da página 10"; [10, 11] → "Trecho extraído das páginas 10-11"."""
    import i18n
    lang = lang or i18n.doc_language()
    pages = sorted(set(int(p) for p in pages))
    if not pages:
        return i18n.tr_in(lang, "Trecho extraído")
    if pages[0] == pages[-1]:
        return i18n.trf_in(lang, "Trecho extraído da página {}", pages[0])
    return i18n.trf_in(lang, "Trecho extraído das páginas {}-{}", pages[0], pages[-1])


def file_signature(path) -> str:
    """Tamanho + SHA-1 do conteúdo: o mesmo valor no Windows e no iPhone para o mesmo arquivo."""
    data = Path(path).read_bytes()
    return f"{len(data)}-{hashlib.sha1(data).hexdigest()}"


def _store_path(lib, rel: str) -> Path:
    # NFC + minúsculas: o iPhone calcula o mesmo código para o mesmo caminho
    key = hashlib.sha1(unicodedata.normalize("NFC", rel).lower().encode("utf-8")).hexdigest()[:20]
    return Path(lib.root, *STORE_DIR) / f"{key}.json"


def load_store(lib, rel: str) -> dict | None:
    p = _store_path(lib, rel)
    try:
        raw = p.read_bytes()
        if getattr(lib, "vault", None) is not None:
            raw = lib.vault.open(raw)              # no cofre, os trechos guardados também ficam cifrados
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) and isinstance(data.get("excerpts"), list) else None
    except (OSError, ValueError):
        return None


def save_store(lib, rel: str, data: dict) -> None:
    p = _store_path(lib, rel)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(".tmp")
    raw = json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")
    if getattr(lib, "vault", None) is not None:
        raw = lib.vault.seal(raw, {"kind": "resumo"})
    tmp.write_bytes(raw)
    tmp.replace(p)


def build_pdf(dest, source_name: str, excerpts: list[dict], header: bool = True) -> int:
    """Grava os trechos num PDF A4 com texto selecionável. Devolve o número de páginas."""
    from convert import _latin1_safe, _new_pdf

    from fpdf.enums import XPos, YPos

    import i18n
    lang = i18n.doc_language()
    pdf, family = _new_pdf(i18n.trf_in(lang, "Resumo de {}", source_name))
    safe = lambda t: _latin1_safe(t, family)   # noqa: E731

    def write(height, text):
        # cada bloco começa na margem esquerda (sem isso, o fpdf2 continua à direita do anterior)
        pdf.multi_cell(0, height, safe(text), new_x=XPos.LMARGIN, new_y=YPos.NEXT)

    if header:
        pdf.set_font(family, "B" if family == "Texto" else "", 16)
        pdf.set_text_color(40, 40, 40)
        write(8, i18n.trf_in(lang, "Resumo de “{}”", source_name))
        pdf.set_font(family, "", 9.5)
        pdf.set_text_color(120, 120, 120)
        write(5, i18n.tr_in(lang, "Trechos selecionados no Prumo PDF, na ordem em que foram adicionados."))
        pdf.ln(4)
        y = pdf.get_y()
        pdf.set_draw_color(200, 200, 200)
        pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
        pdf.ln(6)
    for ex in excerpts:
        text = str(ex.get("text", "")).strip()
        if not text:
            continue
        pdf.set_font(family, "", 11.5)
        pdf.set_text_color(30, 30, 30)
        paras = [p.strip() for p in text.split("\n\n") if p.strip()]
        for k, para in enumerate(paras):
            write(6, " ".join(para.split()))
            if k < len(paras) - 1:
                pdf.ln(2)
        if pdf.get_y() + 6 > pdf.h - pdf.b_margin:
            pdf.add_page()
        pdf.ln(1)
        pdf.set_font(family, "I" if family == "Texto" else "", 9)
        pdf.set_text_color(115, 115, 115)
        write(5, pages_label(ex.get("pages", []), lang))
        pdf.ln(7)
    import vault
    vault.write_doc(dest, bytes(pdf.output()))      # no cofre (.prumo), cifrado antes de tocar o disco
    return pdf.page_no()


def _write(dest: Path, base_file: Path | None, base_pages: int, source_name: str, excerpts: list[dict]) -> None:
    """Monta o resumo: as primeiras `base_pages` páginas de `base_file` e, depois, os trechos."""
    tmp = dest.with_name(dest.name + ".resumo" + dest.suffix)      # .prumo no cofre: cifrado já ao gravar
    try:
        build_pdf(tmp, source_name, excerpts, header=base_pages == 0)
        if base_pages and base_file is not None:
            _append_after(base_file, base_pages, tmp, dest)
        else:
            tmp.replace(dest)
    finally:
        tmp.unlink(missing_ok=True)


@isolated(inputs=("base_file", "extra"), outputs=("dest",))
def _append_after(base_file: Path, base_pages: int, extra: Path, dest: Path) -> None:
    """As primeiras `base_pages` páginas de `base_file` seguidas das páginas de `extra` (no leitor isolado)."""
    import pikepdf

    dest = Path(dest)
    with pikepdf.open(str(base_file)) as base, pikepdf.open(str(extra)) as new:
        while len(base.pages) > base_pages:
            del base.pages[-1]
        base.pages.extend(new.pages)
        out = dest.with_name(dest.name + ".part")
        base.save(str(out), object_stream_mode=pikepdf.ObjectStreamMode.generate)
    out.replace(dest)


def add_excerpts(lib, item, new: list) -> object:
    """
    Acrescenta trechos ao resumo de `item` (criando o resumo, se preciso). `new`: [(páginas, texto)].
    Devolve o item do resumo.
    """
    from pdfops import UserError, page_count

    new = [{"pages": [int(p) for p in pages], "text": text.strip(), "added": time.strftime("%Y-%m-%dT%H:%M:%S")}
           for pages, text in new if text and text.strip()]
    if not new:
        raise UserError("Selecione um trecho com texto para adicionar ao resumo.")
    rel = summary_rel(item, lib)
    current = lib.item_by_path(rel)
    store = load_store(lib, rel) if current is not None else None
    if current is not None and store is not None and store.get("signature") == file_signature(current.path):
        base_pages = int(store.get("base_pages", 0) or 0)
        excerpts = list(store["excerpts"])
    elif current is not None:
        # resumo sem anotação (ou mudado fora do Prumo): as páginas atuais ficam, os trechos vêm depois
        base_pages = page_count(current.path)
        excerpts = []
    else:
        base_pages, excerpts = 0, []
    excerpts += new
    if current is None:
        dest = lib.unique_path(item.folder, summary_name(item))
        _write(dest, None, 0, item.name, excerpts)
        result = lib.register(dest, origin=item.path)
        if result is None:
            raise UserError("O resumo foi salvo, mas não apareceu na biblioteca.")
        rel = result.rel
    else:
        base = lib.temp_path()
        import shutil
        shutil.copy2(current.path, base)
        try:
            lib.modify(current, lambda path: _write(Path(path), base, base_pages, item.name, excerpts))
        finally:
            base.unlink(missing_ok=True)
        result = lib.item(current.id) or current
    save_store(lib, rel, {"version": 1, "source": item.rel, "title": item.name, "base_pages": base_pages,
                          "signature": file_signature(result.path), "excerpts": excerpts})
    return result
