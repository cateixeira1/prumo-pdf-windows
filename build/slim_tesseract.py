"""
Enxuga o motor de OCR que vai dentro do Prumo (dist\\PrumoPDF\\tesseract), sem mudar o que ele faz (1.24.0).

1. Fica só o que o tesseract.exe carrega: o fecho das importações (PE) a partir dele. As outras DLLs do
   instalador da UB Mannheim (ICU, GLib, Pango, Cairo, HarfBuzz...) são das ferramentas de treinamento.
   Medido no 5.4.0.20240606: 46 MB em 25 DLLs que o tesseract.exe nunca abre (não há LoadLibrary nelas).
2. Tira a informação de depuração (DWARF) das que a têm: a libtesseract-5.dll tem 97 MB de depuração em
   101 MB. O código, os dados e as funções exportadas ficam byte a byte iguais (conferido abaixo).
3. Tira as páginas de manual (.html).

Uso: slim_tesseract.py PASTA   (pefile vem com o PyInstaller)
A montagem roda depois o tesseract.exe e o OCR do pacote; se algo faltar, ela para.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pefile

_IMPORT_DIRS = ("IMAGE_DIRECTORY_ENTRY_IMPORT", "IMAGE_DIRECTORY_ENTRY_DELAY_IMPORT")


def imports(path: Path) -> list[str]:
    pe = pefile.PE(str(path), fast_load=True)
    try:
        pe.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY[d] for d in _IMPORT_DIRS])
        out = []
        for attr in ("DIRECTORY_ENTRY_IMPORT", "DIRECTORY_ENTRY_DELAY_IMPORT"):
            out += [e.dll.decode("ascii", "replace").lower() for e in getattr(pe, attr, [])]
        return out
    finally:
        pe.close()


def needed(folder: Path, start: str = "tesseract.exe") -> set[str]:
    """Nomes (minúsculos) das DLLs da pasta que o `start` carrega, direta ou indiretamente."""
    local = {p.name.lower(): p for p in folder.glob("*.dll")}
    need: set[str] = set()
    todo = [folder / start]
    while todo:
        for dll in imports(todo.pop()):
            if dll in local and dll not in need:
                need.add(dll)
                todo.append(local[dll])
    return need


def _align(n: int, a: int) -> int:
    return (n + a - 1) // a * a if a else n


def _is_debug(section) -> bool:
    name = section.Name.rstrip(b"\0")
    return name.startswith(b"/") or name.startswith(b".debug")     # "/4", "/19": nomes longos do DWARF


def strip_debug(data: bytes) -> bytes | None:
    """
    O mesmo arquivo sem as seções de depuração do fim e sem a tabela de símbolos COFF. None se não houver o que
    tirar ou se o arquivo não tiver o formato esperado (aí ele fica como está).
    """
    pe = pefile.PE(data=data)
    try:
        secs = pe.sections
        dbg = [i for i, s in enumerate(secs) if _is_debug(s)]
        if not dbg:
            return None
        first = dbg[0]
        if dbg != list(range(first, len(secs))) or first == 0:
            return None                                   # depuração no meio do arquivo: não mexe
        keep, gone = secs[:first], secs[first:]
        end_keep = max(s.PointerToRawData + s.SizeOfRawData for s in keep)
        if any(s.SizeOfRawData and s.PointerToRawData < end_keep for s in gone):
            return None
        sym = pe.FILE_HEADER.PointerToSymbolTable
        if sym and sym < end_keep:
            return None
        oh = pe.OPTIONAL_HEADER
        sec_dir = oh.DATA_DIRECTORY[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_SECURITY"]]
        if sec_dir.Size and sec_dir.VirtualAddress < end_keep:
            return None                                   # assinatura em lugar inesperado: não mexe
        # A assinatura digital (Authenticode) da UB Mannheim fica no fim do arquivo e deixaria de valer com
        # qualquer mudança (o `strip` do binutils também a tira). O Prumo não a confere; o pacote da Microsoft
        # Store é assinado inteiro pela loja, e a montagem confere a soma SHA-256 do instalador do Tesseract.
        sec_dir.VirtualAddress = 0
        sec_dir.Size = 0
        for dd in oh.DATA_DIRECTORY:                      # nada do que fica pode apontar para o que sai
            if dd.VirtualAddress and dd.Size:
                sec = pe.get_section_by_rva(dd.VirtualAddress)
                if sec is not None and sec in gone:
                    return None
        last = keep[-1]
        pe.FILE_HEADER.NumberOfSections = first
        pe.FILE_HEADER.PointerToSymbolTable = 0
        pe.FILE_HEADER.NumberOfSymbols = 0
        oh.SizeOfImage = _align(last.VirtualAddress + max(last.Misc_VirtualSize, last.SizeOfRawData),
                                oh.SectionAlignment)
        out = bytearray(pe.write())
        for s in gone:                                    # entradas da tabela de seções que saíram
            off = s.get_file_offset()
            out[off:off + 40] = bytes(40)
        out = out[:_align(end_keep, oh.FileAlignment)]
    finally:
        pe.close()
    pe2 = pefile.PE(data=bytes(out))
    try:
        pe2.OPTIONAL_HEADER.CheckSum = pe2.generate_checksum()
        result = pe2.write()
    finally:
        pe2.close()
    _check_same_code(data, result)
    return result


def _check_same_code(before: bytes, after: bytes) -> None:
    """As seções que ficam (código, dados, importações, exportações) são idênticas."""
    a, b = pefile.PE(data=before), pefile.PE(data=after)
    try:
        kept = [s for s in a.sections if not _is_debug(s)]
        if len(b.sections) != len(kept):
            raise RuntimeError("número de seções diferente")
        for sa, sb in zip(kept, b.sections):
            if (sa.Name, sa.VirtualAddress, sa.Misc_VirtualSize, sa.Characteristics) != \
                    (sb.Name, sb.VirtualAddress, sb.Misc_VirtualSize, sb.Characteristics) or \
                    sa.get_data() != sb.get_data():
                raise RuntimeError(f"seção {sa.Name!r} mudou")
        ea = [(e.name, e.ordinal, e.address) for e in getattr(a, "DIRECTORY_ENTRY_EXPORT", None).symbols] \
            if hasattr(a, "DIRECTORY_ENTRY_EXPORT") else []
        eb = [(e.name, e.ordinal, e.address) for e in getattr(b, "DIRECTORY_ENTRY_EXPORT", None).symbols] \
            if hasattr(b, "DIRECTORY_ENTRY_EXPORT") else []
        if ea != eb:
            raise RuntimeError("funções exportadas mudaram")
    finally:
        a.close()
        b.close()


def main(folder: Path) -> int:
    mb = 1024 * 1024
    before = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    need = needed(folder)
    removed = []
    for p in sorted(folder.glob("*.dll")):
        if p.name.lower() not in need:
            removed.append(p.name)
            p.unlink()
    for p in folder.glob("*.html"):
        p.unlink()
    print(f"DLLs que o tesseract.exe não carrega (tiradas): {len(removed)}")
    for n in removed:
        print(f"  - {n}")
    for p in sorted([folder / "tesseract.exe", *folder.glob("*.dll")]):
        data = p.read_bytes()
        try:
            new = strip_debug(data)
        except Exception as exc:  # noqa: BLE001 - na dúvida, o arquivo fica como veio
            print(f"  {p.name}: sem mudança ({exc})")
            continue
        if new is not None:
            p.write_bytes(new)
            print(f"  {p.name}: {len(data) / mb:.1f} MB -> {len(new) / mb:.1f} MB (sem depuração)")
    missing = needed(folder) - {p.name.lower() for p in folder.glob("*.dll")}
    if missing:
        print("Faltam DLLs: " + ", ".join(sorted(missing)))
        return 1
    after = sum(p.stat().st_size for p in folder.rglob("*") if p.is_file())
    print(f"Motor de OCR: {before / mb:.1f} MB -> {after / mb:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1])))
