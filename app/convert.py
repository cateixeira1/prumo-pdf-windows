"""
Transformar outros arquivos em PDF, tudo neste computador (sem internet).

- Imagens (JPG, PNG, HEIC do iPhone, TIFF, BMP, GIF, WebP): cada imagem vira uma página A4,
  na orientação da foto, sem perder qualidade (JPEG entra sem recompressão). Várias imagens
  podem virar um PDF só ou um PDF para cada.
- Texto (TXT, CSV, MD) e páginas HTML: paginação A4 com margens de 2 cm.
- Word, Excel e PowerPoint (DOC/DOCX/RTF/ODT, XLS/XLSX/ODS, PPT/PPTX/ODP): pelo Microsoft
  Office instalado (a mesma conversão do "Salvar como PDF" do Office) ou, sem Office, pelo
  LibreOffice. Sem nenhum dos dois, um .docx ainda é convertido de forma simplificada
  (texto, títulos, listas, tabelas e imagens; o layout pode mudar).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from pdfops import UserError

from isolation import isolated
IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".bmp", ".gif", ".webp"}
TEXT_EXT = {".txt", ".csv", ".md", ".log"}
HTML_EXT = {".html", ".htm"}
WORD_EXT = {".doc", ".docx", ".rtf", ".odt"}
EXCEL_EXT = {".xls", ".xlsx", ".ods"}
POWERPOINT_EXT = {".ppt", ".pptx", ".odp"}
OFFICE_EXT = WORD_EXT | EXCEL_EXT | POWERPOINT_EXT
CONVERTIBLE = IMAGE_EXT | TEXT_EXT | HTML_EXT | OFFICE_EXT

A4_PT = (595.28, 841.89)


def kind(path: str | Path) -> str | None:
    ext = Path(path).suffix.lower()
    if ext == ".pdf":
        return "pdf"
    for name, group in (("image", IMAGE_EXT), ("text", TEXT_EXT), ("html", HTML_EXT), ("word", WORD_EXT),
                        ("excel", EXCEL_EXT), ("powerpoint", POWERPOINT_EXT)):
        if ext in group:
            return name
    return None


def is_convertible(path: str | Path) -> bool:
    return Path(path).suffix.lower() in CONVERTIBLE


def from_internet(path: str | Path) -> bool:
    """
    O Windows marcou o arquivo como vindo da internet (Zone.Identifier com ZoneId 3 ou 4)? Navegadores, o
    Outlook e o WhatsApp para Windows gravam essa marca nos arquivos baixados.
    """
    if os.name != "nt":
        return False
    try:
        with open(f"{Path(path)}:Zone.Identifier", encoding="utf-8", errors="ignore") as f:
            text = f.read(4096)
    except OSError:
        return False
    import re
    m = re.search(r"ZoneId\s*=\s*(\d+)", text)
    return bool(m) and int(m.group(1)) >= 3


def needs_office_app(path: str | Path) -> bool:
    """O arquivo seria aberto pelo Office ou pelo LibreOffice para virar PDF?"""
    if kind(path) not in ("word", "excel", "powerpoint"):
        return False
    return bool(office_app_for(Path(path)) or find_libreoffice())


def dialog_filter() -> str:
    """Filtro do diálogo de arquivos do Windows."""
    every = " ".join(f"*{e}" for e in sorted(CONVERTIBLE | {".pdf"}))
    imgs = " ".join(f"*{e}" for e in sorted(IMAGE_EXT))
    office = " ".join(f"*{e}" for e in sorted(OFFICE_EXT))
    texts = " ".join(f"*{e}" for e in sorted(TEXT_EXT | HTML_EXT))
    return (f"PDF e arquivos para converter ({every});;PDF (*.pdf);;Imagens ({imgs});;"
            f"Word, Excel e PowerPoint ({office});;Texto e HTML ({texts})")


@dataclass
class Result:
    created: list[Path] = field(default_factory=list)   # PDFs gerados (em pasta temporária)
    names: list[str] = field(default_factory=list)      # nome sugerido de cada um
    kinds: list[str] = field(default_factory=list)      # "images", "text", "html", "word"…
    from_images: bool = False                           # há páginas de imagem (podem precisar de OCR)
    simplified: list[str] = field(default_factory=list)  # convertidos sem Office/LibreOffice
    failed: list[tuple[str, str]] = field(default_factory=list)


# --- Imagens ------------------------------------------------------------------

def _register_heif():
    try:
        import pillow_heif
        pillow_heif.register_heif_opener()
        return True
    except Exception:
        return False


def _image_bytes(path: Path) -> bytes:
    """JPEG sem rotação pendente entra como está; o resto vira JPEG/PNG já na orientação certa."""
    import io

    from PIL import Image, ImageOps

    if path.suffix.lower() in (".heic", ".heif"):
        _register_heif()
    with Image.open(path) as im:
        orientation = im.getexif().get(0x0112, 1) if hasattr(im, "getexif") else 1
        frames = getattr(im, "n_frames", 1)
        if path.suffix.lower() in (".jpg", ".jpeg") and orientation in (1, None) and im.mode in ("RGB", "L"):
            return path.read_bytes()
        if frames > 1:
            im.seek(0)
        fixed = ImageOps.exif_transpose(im)
        transparent = fixed.mode in ("RGBA", "LA") or (fixed.mode == "P" and "transparency" in fixed.info)
        if transparent:   # fundo branco no lugar da transparência
            rgba = fixed.convert("RGBA")
            fixed = Image.new("RGB", rgba.size, "white")
            fixed.paste(rgba, mask=rgba.split()[-1])
        elif fixed.mode not in ("RGB", "L"):
            fixed = fixed.convert("RGB")
        buf = io.BytesIO()
        if path.suffix.lower() in (".png", ".gif", ".bmp") or transparent:
            fixed.save(buf, "PNG", optimize=True)    # desenhos e capturas de tela: sem perda
        else:
            fixed.save(buf, "JPEG", quality=92)      # fotos
        return buf.getvalue()


def _tiff_pages(path: Path) -> list[bytes]:
    """TIFF com várias páginas (comum em digitalizações): uma página do PDF para cada."""
    import io

    from PIL import Image, ImageSequence

    out = []
    with Image.open(path) as im:
        for frame in ImageSequence.Iterator(im):
            f = frame.convert("L" if frame.mode in ("1", "L") else "RGB")
            buf = io.BytesIO()
            f.save(buf, "PNG", optimize=True)
            out.append(buf.getvalue())
    return out


PHOTO_EXT = {".jpg", ".jpeg", ".heic", ".heif"}


def _dewarped_bytes(path: Path) -> bytes:
    """Foto de câmera com a página corrigida (curvatura de livro, papel ondulado)."""
    import io

    from PIL import Image

    import dewarp
    with Image.open(io.BytesIO(_image_bytes(path))) as im:
        out = dewarp.unwarp(im.convert("RGB"))
    buf = io.BytesIO()
    out.save(buf, "JPEG", quality=92)
    return buf.getvalue()


IMAGE_TOO_BIG = "A imagem é grande demais (mais de 100 milhões de pixels)."


@isolated(inputs=("paths",), outputs=("dest",), timeout=1800.0)
def images_to_pdf(paths: list[Path], dest: Path, dewarp_photos: bool = False) -> int:
    """Junta as imagens num PDF, uma por página A4 (retrato ou paisagem, conforme a imagem)."""
    from PIL import Image
    try:
        return _images_to_pdf(paths, dest, dewarp_photos)
    except (Image.DecompressionBombError, Image.DecompressionBombWarning):
        raise UserError(IMAGE_TOO_BIG) from None


def _images_to_pdf(paths: list[Path], dest: Path, dewarp_photos: bool = False) -> int:
    import img2pdf

    blobs = []
    use_dewarp = False
    if dewarp_photos:
        import dewarp
        use_dewarp = dewarp.available()
    for p in paths:
        if p.suffix.lower() in (".tif", ".tiff"):
            blobs.extend(_tiff_pages(p))
        elif use_dewarp and p.suffix.lower() in PHOTO_EXT:
            blobs.append(_dewarped_bytes(p))
        else:
            blobs.append(_image_bytes(p))
    if not blobs:
        raise UserError("Nenhuma imagem para converter.")
    a4 = (img2pdf.mm_to_pt(210), img2pdf.mm_to_pt(297))

    def layout(imgwidthpx, imgheightpx, ndpi):
        page = (a4[1], a4[0]) if imgwidthpx > imgheightpx else a4
        return img2pdf.get_layout_fun(page, fit=img2pdf.FitMode.into, auto_orient=False)(
            imgwidthpx, imgheightpx, ndpi)

    dest.write_bytes(img2pdf.convert(blobs, layout_fun=layout))
    return len(blobs)


# --- Texto e HTML (fpdf2) ----------------------------------------------------------
# O fpdf2 grava texto de verdade (selecionável e pesquisável), com a fonte embutida.
# (O QPdfWriter, no Windows, chegou a gravar as letras só como desenho, sem texto.)

_FONT_SETS = [
    # (regular, negrito, itálico, negrito itálico) — fontes do Windows e, fora dele, DejaVu
    ("C:/Windows/Fonts/segoeui.ttf", "C:/Windows/Fonts/segoeuib.ttf", "C:/Windows/Fonts/segoeuii.ttf",
     "C:/Windows/Fonts/segoeuiz.ttf"),
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/ariali.ttf",
     "C:/Windows/Fonts/arialbi.ttf"),
    ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf",
     "/usr/share/fonts/truetype/dejavu/DejaVuSans-BoldOblique.ttf"),
]
_MONO = ["C:/Windows/Fonts/consola.ttf", "C:/Windows/Fonts/cour.ttf",
         "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"]


def _new_pdf(title: str, monospaced: bool = False):
    """FPDF em A4, margens de 2 cm, com uma fonte Unicode do sistema (acentos e símbolos)."""
    from fpdf import FPDF

    pdf = FPDF(format="A4", unit="mm")
    pdf.set_margins(20, 20, 20)
    pdf.set_auto_page_break(True, margin=20)
    pdf.set_title(title)
    pdf.set_creator("Prumo PDF")
    family = None
    if monospaced:
        mono = next((f for f in _MONO if Path(f).exists()), None)
        if mono:
            pdf.add_font("Mono", "", mono)
            family = "Mono"
    if family is None:
        for regular, bold, italic, both in _FONT_SETS:
            if Path(regular).exists():
                pdf.add_font("Texto", "", regular)
                for style, f in (("B", bold), ("I", italic), ("BI", both)):
                    pdf.add_font("Texto", style, f if Path(f).exists() else regular)
                family = "Texto"
                break
    if family is None:
        family = "Courier" if monospaced else "Helvetica"   # fontes básicas do PDF (sem Unicode completo)
    pdf.set_font(family, size=10 if monospaced else 11)
    pdf.add_page()
    return pdf, family


def _latin1_safe(text: str, family: str) -> str:
    if family in ("Helvetica", "Courier"):
        return text.encode("cp1252", errors="replace").decode("cp1252")
    return text


def _read_text(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


@isolated(inputs=("path",), outputs=("dest",))
def text_to_pdf(path: Path, dest: Path) -> None:
    mono = path.suffix.lower() in (".csv", ".log")
    pdf, family = _new_pdf(path.stem, monospaced=mono)
    text = _read_text(path).replace("\r\n", "\n").replace("\t", "    ")
    pdf.multi_cell(0, 4.6 if mono else 5.4, _latin1_safe(text, family))
    pdf.output(str(dest))


def _strip_html(html: str) -> str:
    import html as h
    import re
    text = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</h[1-6]>|</li>|</tr>", "\n", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = h.unescape(text)
    return "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()).strip()


_HTML_IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff", ".webp"}


def _local_image(src: str, base: Path | None) -> Path | None:
    """A imagem de um HTML, só quando é um arquivo de imagem dentro da pasta do próprio HTML."""
    import re
    from urllib.parse import unquote

    if base is None or not src:
        return None
    # Com esquema (http:, https:, file:, ftp:) ou letra de unidade (C:), ou começando por / ou \ (inclusive
    # \\servidor\pasta e //servidor/pasta): fica de fora.
    if re.match(r"^[A-Za-z][A-Za-z0-9+.\-]*:", src) or src[0] in "/\\":
        return None
    rel = unquote(src.split("#", 1)[0].split("?", 1)[0])
    if not rel or rel[0] in "/\\" or re.match(r"^[A-Za-z]:", rel):
        return None
    try:
        root = Path(base).resolve()
        target = (root / rel).resolve()
        target.relative_to(root)                  # "..\..\outro lugar" cai aqui
    except (OSError, ValueError):
        return None
    if target.suffix.lower() not in _HTML_IMAGE_EXT or not target.is_file():
        return None
    return target


def _safe_images(content: str, base: Path | None) -> str:
    """
    Deixa no HTML só as imagens que não fazem o Prumo sair da pasta do arquivo: as embutidas (data:) e as
    que estão na pasta do próprio HTML. As outras são retiradas: uma imagem com endereço da internet seria
    baixada na conversão (quem mandou o arquivo saberia quando e de onde ele foi aberto), e um caminho de
    outra pasta ou de outro computador (pasta de rede) seria aberto.
    """
    import html as h
    import re

    src_re = re.compile(r"""(?is)\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")

    def fix(m):
        tag = m.group(0)
        found = src_re.search(tag)
        if not found:
            return ""
        src = h.unescape(next(g for g in found.groups() if g is not None)).strip()
        if re.match(r"(?i)^data:image/(png|jpe?g|gif|bmp|webp);base64,", src):
            return tag
        local = _local_image(src, base)
        if local is None:
            return ""
        return tag[:found.start()] + 'src="' + h.escape(local.as_posix(), quote=True) + '"' + tag[found.end():]

    return re.sub(r"(?is)<img\b[^>]*>", fix, content)


def _no_network(pdf) -> None:
    """Segunda trava: o fpdf2 fica proibido de buscar qualquer coisa na internet."""
    try:
        from fpdf.enums import ResourceAccessPolicy
        pdf.resource_access_policy = ResourceAccessPolicy.LOCAL_FILES
    except Exception:  # noqa: BLE001 - versão do fpdf2 sem essa opção: vale a limpeza das imagens
        pass


_DATA_MIME = {".png": "png", ".jpg": "jpeg", ".jpeg": "jpeg", ".gif": "gif", ".bmp": "bmp", ".webp": "webp"}
MAX_INLINE_IMAGE = 25 * 1024 * 1024


def _inline_local_images(content: str, base: Path | None) -> str:
    """
    As imagens da pasta do próprio HTML entram no HTML como dados (data:), para o leitor isolado, que não
    abre arquivos do usuário, desenhar o PDF. Aqui só se leem os bytes: quem interpreta a imagem é o leitor.
    """
    import base64
    import html as h
    import re

    src_re = re.compile(r"""(?is)\bsrc\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""")

    def fix(m):
        tag = m.group(0)
        found = src_re.search(tag)
        if not found:
            return ""
        src = h.unescape(next(g for g in found.groups() if g is not None)).strip()
        if re.match(r"(?i)^data:image/(png|jpe?g|gif|bmp|webp);base64,", src):
            return tag
        local = _local_image(src, base)
        mime = _DATA_MIME.get(local.suffix.lower()) if local is not None else None
        if mime is None:
            return ""
        try:
            if local.stat().st_size > MAX_INLINE_IMAGE:
                return ""
            data = base64.b64encode(local.read_bytes()).decode("ascii")
        except OSError:
            return ""
        return tag[:found.start()] + f'src="data:image/{mime};base64,{data}"' + tag[found.end():]

    return re.sub(r"(?is)<img\b[^>]*>", fix, content)


def html_to_pdf(html: str, dest: Path, base: Path | None = None) -> None:
    """HTML simples (títulos, negrito, listas, tabelas, imagens). Se o HTML for complexo demais, fica o texto."""
    import isolation
    if isolation.remote() and base is not None:
        html, base = _inline_local_images(html, base), None
    _html_to_pdf(html, dest, base)


@isolated(outputs=("dest",))
def _html_to_pdf(html: str, dest: Path, base: Path | None = None) -> None:
    import re

    body = re.search(r"(?is)<body[^>]*>(.*)</body>", html)
    content = body.group(1) if body else html
    content = re.sub(r"(?is)<(script|style|head|meta|link)[^>]*>.*?</\1>|<(meta|link)[^>]*>", "", content)
    content = _safe_images(content, base)
    pdf, family = _new_pdf(dest.stem)
    _no_network(pdf)
    try:
        from fpdf.fonts import FontFace
        black = {f"h{n}": FontFace(color=(0, 0, 0), emphasis="BOLD", size_pt=size)
                 for n, size in zip(range(1, 7), (18, 15, 13, 12, 11, 11))}
        pdf.write_html(content, font_family=family, tag_styles=black)
        pdf.output(str(dest))
    except Exception:
        pdf, family = _new_pdf(dest.stem)
        pdf.multi_cell(0, 5.4, _latin1_safe(_strip_html(html), family))
        pdf.output(str(dest))


@isolated(inputs=("path",), outputs=("dest",))
def docx_simplified(path: Path, dest: Path) -> None:
    """Sem Office nem LibreOffice: .docx → HTML (mammoth) → PDF. Mantém texto, títulos, listas e tabelas."""
    import mammoth

    tmp = Path(tempfile.mkdtemp(prefix="prumo_docx_"))
    counter = {"n": 0}

    def save_image(image):
        counter["n"] += 1
        ext = (image.content_type or "image/png").split("/")[-1].replace("jpeg", "jpg")
        f = tmp / f"img{counter['n']}.{ext}"
        with image.open() as src:
            f.write_bytes(src.read())
        return {"src": f.name}

    try:
        with open(path, "rb") as fh:
            res = mammoth.convert_to_html(fh, convert_image=mammoth.images.img_element(save_image))
        html = f"<html><body>{res.value}</body></html>"
        html_to_pdf(html, dest, base=tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# --- Office e LibreOffice -------------------------------------------------------------

def _has_progid(progid: str) -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, progid + r"\CLSID"):
            return True
    except OSError:
        return False


def office_app_for(path: Path) -> str | None:
    """Programa do Office que converte este tipo, se estiver instalado."""
    ext = path.suffix.lower()
    progid = ("Word.Application" if ext in WORD_EXT else "Excel.Application" if ext in EXCEL_EXT
              else "PowerPoint.Application" if ext in POWERPOINT_EXT else None)
    return progid if progid and _has_progid(progid) else None


def find_libreoffice() -> Path | None:
    """
    O soffice.exe do LibreOffice. Na versão instalada, só onde apenas administradores gravam: o registro do
    computador (HKLM) e Arquivos de Programas obtido do Windows. O PATH e a variável ProgramFiles podem ser
    mudados por qualquer programa da conta, e um soffice.exe falso seria executado pelo Prumo.
    """
    import hardening
    import winsys
    if not hardening.is_release():
        found = winsys.which("soffice") or winsys.which("libreoffice")
        if found:
            return Path(found)
    cands: list[Path] = [Path(v) for v in winsys.hklm_values(
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\soffice.exe")]
    cands += [Path(v) / "soffice.exe" for v in winsys.hklm_values(r"SOFTWARE\LibreOffice\UNO\InstallPath")]
    cands += [base / "LibreOffice" / "program" / "soffice.exe" for base in winsys.program_files_dirs()]
    for c in cands:
        if c.name.lower() == "soffice.exe" and c.is_absolute() and c.is_file():
            return c
    return None


# Quando o Office é aberto por automação, as macros começam LIGADAS (AutomationSecurity "Low", documentação
# da Microsoft). Um .doc ou .xls com macro, convertido aqui, executaria código. Por isso cada script desliga
# todas as macros (msoAutomationSecurityForceDisable = 3) antes de abrir o arquivo, e o Excel também desliga
# os eventos. Se o Office não aceitar a trava, o script para sem abrir o arquivo.
MACROS_OFF = 3

# Os caminhos do arquivo e do PDF chegam ao script por variáveis de ambiente (PRUMO_SRC e PRUMO_DST), nunca
# escritos dentro dele: um nome de arquivo com aspas (o PowerShell aceita também ‘ ’ ‚ ‛ como aspas simples)
# fecharia o texto e o resto do nome seria executado como comando.
_PS = {
    "Word.Application": r"""
$app = New-Object -ComObject Word.Application
try {
  $app.AutomationSecurity = 3
  if ($app.AutomationSecurity -ne 3) { throw 'macro-lock' }
  $app.Visible = $false; $app.DisplayAlerts = 0
  $links = $app.Options.UpdateLinksAtOpen
  $app.Options.UpdateLinksAtOpen = $false
  try {
    $d = $app.Documents.Open($env:PRUMO_SRC, $false, $true, $false)
    $d.ExportAsFixedFormat($env:PRUMO_DST, 17)
    $d.Close([ref]0)
  } finally { $app.Options.UpdateLinksAtOpen = $links }
} finally { $app.Quit() }
""",
    "Excel.Application": r"""
$app = New-Object -ComObject Excel.Application
try {
  $app.AutomationSecurity = 3
  if ($app.AutomationSecurity -ne 3) { throw 'macro-lock' }
  $app.EnableEvents = $false
  $app.Visible = $false; $app.DisplayAlerts = $false
  $ask = $app.AskToUpdateLinks
  $app.AskToUpdateLinks = $false
  try {
    $b = $app.Workbooks.Open($env:PRUMO_SRC, 0, $true)
    $b.ExportAsFixedFormat(0, $env:PRUMO_DST)
    $b.Close($false)
  } finally { $app.AskToUpdateLinks = $ask }
} finally { $app.Quit() }
""",
    "PowerPoint.Application": r"""
$app = New-Object -ComObject PowerPoint.Application
try {
  $app.AutomationSecurity = 3
  if ($app.AutomationSecurity -ne 3) { throw 'macro-lock' }
  $p = $app.Presentations.Open($env:PRUMO_SRC, -1, 0, 0)
  $p.SaveAs($env:PRUMO_DST, 32)
  $p.Close()
} finally { $app.Quit() }
""",
}


def office_to_pdf(progid: str, src: Path, dest: Path, timeout=180) -> None:
    """Usa o Office instalado (a mesma conversão do "Salvar como PDF"), sem abrir janelas."""
    flags = 0x08000000 if sys.platform == "win32" else 0   # sem janela de console
    import winsys
    env = dict(os.environ, PRUMO_SRC=str(src.resolve()), PRUMO_DST=str(dest.resolve()))
    proc = subprocess.run([winsys.powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-Command", _PS[progid]], capture_output=True, text=True, timeout=timeout,
                          creationflags=flags, env=env)
    if proc.returncode != 0 or not dest.exists():
        msg = (proc.stderr or proc.stdout or "").strip().splitlines()
        from i18n import tr, trf
        if "macro-lock" in (proc.stderr or "") + (proc.stdout or ""):
            raise UserError(tr("O Office não deixou desligar as macros, então o arquivo não foi aberto. "
                               "Converta pelo LibreOffice ou salve como PDF no próprio Office."))
        raise UserError(trf("O Office não conseguiu converter o arquivo: {}", msg[-1]) if msg
                        else tr("O Office não conseguiu converter o arquivo."))


# Perfil novo do LibreOffice a cada conversão, com as macros desligadas: segurança "Muito alta" (só macros
# de locais confiáveis, e o perfil não tem nenhum) e execução de macros desativada.
LO_NO_MACROS = """<?xml version="1.0" encoding="UTF-8"?>
<oor:items xmlns:oor="http://openoffice.org/2001/registry" xmlns:xs="http://www.w3.org/2001/XMLSchema" \
xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="MacroSecurityLevel" \
oor:op="fuse"><value>3</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="DisableMacrosExecution" \
oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="SecureURL" \
oor:op="fuse"><value/></prop></item>
<item oor:path="/org.openoffice.Office.Common/Security/Scripting"><prop oor:name="BlockUntrustedRefererLinks" \
oor:op="fuse"><value>true</value></prop></item>
<item oor:path="/org.openoffice.Office.Writer/Content/Update"><prop oor:name="Link" \
oor:op="fuse"><value>2</value></prop></item>
<item oor:path="/org.openoffice.Office.Calc/Content/Update"><prop oor:name="Link" \
oor:op="fuse"><value>1</value></prop></item>
</oor:items>
"""
# "Atualizar vínculos ao carregar: nunca" no Writer (valor 2) e no Calc (valor 1; no Calc o 2 é "perguntar"),
# conforme officecfg/registry/schema do LibreOffice: o arquivo não busca nada fora dele ao abrir.


def libreoffice_profile() -> Path:
    """Perfil temporário do LibreOffice já com as macros desligadas."""
    profile = Path(tempfile.mkdtemp(prefix="prumo_lo_profile_"))
    user = profile / "user"
    user.mkdir(parents=True, exist_ok=True)
    (user / "registrymodifications.xcu").write_text(LO_NO_MACROS, encoding="utf-8")
    return profile


def libreoffice_to_pdf(soffice: Path, src: Path, dest: Path, timeout=240) -> None:
    out = Path(tempfile.mkdtemp(prefix="prumo_lo_"))
    profile = libreoffice_profile()
    try:
        flags = 0x08000000 if sys.platform == "win32" else 0
        import winsys
        winsys.run_in_job([str(soffice), f"-env:UserInstallation={profile.as_uri()}", "--headless",
                           "--convert-to", "pdf", "--outdir", str(out), str(src)],
                          timeout, capture_output=True, creationflags=flags)
        made = out / (src.stem + ".pdf")
        if not made.exists():
            raise UserError("O LibreOffice não conseguiu converter o arquivo.")
        shutil.move(str(made), str(dest))
    finally:
        shutil.rmtree(out, ignore_errors=True)
        shutil.rmtree(profile, ignore_errors=True)


def office_document_to_pdf(src: Path, dest: Path, safe_only: bool = False) -> bool:
    """
    Converte um arquivo do Office. Devolve True se foi a conversão simplificada (sem Office). Com `safe_only`
    (arquivo vindo da internet, por escolha do usuário), nunca abre o Office nem o LibreOffice.
    """
    if safe_only:
        if src.suffix.lower() == ".docx":
            docx_simplified(src, dest)
            return True
        from i18n import tr
        raise UserError(tr("A conversão segura, sem o Office, só existe para arquivos .docx."))
    progid = office_app_for(src)
    if progid:
        office_to_pdf(progid, src, dest)
        return False
    soffice = find_libreoffice()
    if soffice:
        libreoffice_to_pdf(soffice, src, dest)
        return False
    if src.suffix.lower() == ".docx":
        docx_simplified(src, dest)
        return True
    from i18n import tr, trf
    app = {"word": "o Word", "excel": "o Excel", "powerpoint": "o PowerPoint"}.get(kind(src), "o Office")
    raise UserError(trf("Para converter “{}” é preciso ter {} ou o LibreOffice (gratuito) instalado "
                        "neste computador. Arquivos .docx, imagens e textos convertem sem eles.", src.name, tr(app)))


# --- Conversão de uma lista -------------------------------------------------------------

def convert(paths: list[str | Path], combine_images: bool = False, combined_name: str | None = None,
            work_dir: Path | None = None, progress=None, dewarp_photos: bool = False,
            safe_only: set[str] | None = None, ext: str = ".pdf") -> Result:
    """
    Converte os arquivos para PDFs numa pasta temporária (quem chama move para a biblioteca).
    PDFs na lista são ignorados aqui. `progress(i, total, nome)` é chamado antes de cada arquivo.
    `safe_only`: caminhos que não podem ser abertos pelo Office nem pelo LibreOffice.
    """
    safe_only = {str(Path(p)) for p in (safe_only or ())}
    work = Path(work_dir or tempfile.mkdtemp(prefix="prumo_conv_"))
    work.mkdir(parents=True, exist_ok=True)
    res = Result()
    files = [Path(p) for p in paths if kind(p) not in (None, "pdf")]
    images = [p for p in files if kind(p) == "image"]
    others = [p for p in files if kind(p) != "image"]
    jobs: list[tuple[str, list[Path]]] = []
    if images and combine_images and len(images) > 1:
        jobs.append(("images", images))
    else:
        jobs.extend(("images", [p]) for p in images)
    jobs.extend((kind(p), [p]) for p in others)
    for n, (k, group) in enumerate(jobs, 1):
        first = group[0]
        name = (combined_name or first.stem) if len(group) > 1 else first.stem
        if progress:
            progress(n, len(jobs), first.name if len(group) == 1 else __import__("i18n").trf("{} imagens", len(group)))
        # Com cofre (ext .prumo), o que o Prumo mesmo converte já é gravado cifrado. Office e LibreOffice são
        # programas de fora e gravam um PDF comum, que a biblioteca cifra ao receber.
        dest = work / f"{n:03d}{ext if k in ('images', 'text', 'html') else '.pdf'}"
        try:
            if k == "images":
                images_to_pdf(group, dest, dewarp_photos=dewarp_photos)
                res.from_images = True
            elif k == "text":
                text_to_pdf(first, dest)
            elif k == "html":
                html_to_pdf(_read_text(first), dest, base=first.parent)
            else:
                if office_document_to_pdf(first, dest, safe_only=str(first) in safe_only):
                    res.simplified.append(first.name)
            __import__("winsys").carry_zone(group, dest)   # P12: o PDF gerado leva a marca da internet da origem
            res.created.append(dest)
            res.names.append(name)
            res.kinds.append(k)
        except UserError as exc:
            res.failed.append((first.name, str(exc)))
        except subprocess.TimeoutExpired:
            res.failed.append((first.name, "A conversão demorou demais e foi interrompida."))
        except Exception as exc:  # noqa: BLE001 - um arquivo com problema não impede os outros
            res.failed.append((first.name, f"{type(exc).__name__}: {exc}"))
    return res
