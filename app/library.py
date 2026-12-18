"""
Biblioteca de PDFs (equivalente ao Library do iPhone), sem interface.

Os PDFs ficam como arquivos e pastas comuns dentro da pasta da biblioteca
(por padrão, Documentos\\Prumo PDF). Assim o usuário pode abri-los com qualquer
programa, copiar para outro lugar ou colocar a pasta dentro do OneDrive,
Google Drive ou iCloud Drive para ter backup na nuvem que escolher.

Os metadados (favoritos, OCR pendente, ligação entre o original e a cópia com
OCR) ficam em <biblioteca>\\.prumo\\library.json, para acompanhar a pasta em
outro computador. Cache de texto, miniaturas e versões para "Desfazer" ficam
na pasta local do usuário (AppData), porque podem ser refeitos.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import time
import unicodedata
import uuid
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path

import winsys
from i18n import raw, tr, trf
from pdfops import UserError

META_DIR = ".prumo"
RECENT_DAYS = 7
# Campos que acompanham a biblioteca entre aparelhos (Windows e iPhone) pelo .prumo/library.json.
# As referências (cópia com OCR, original) vão como id no arquivo e são conferidas pelo caminho.
SHARED_FIELDS = ("favorite", "pending_ocr", "is_ocr_result", "ocr_copy_id", "source_id")
REF_FIELDS = ("ocr_copy_id", "source_id")


# --- Modelo -------------------------------------------------------------------

TEXT_DIGITAL = "digital"
TEXT_SCANNED = "scanned"
TEXT_MIXED = "mixed"
TEXT_EMPTY = "empty"

TEXT_LABELS = {TEXT_DIGITAL: "Texto digital", TEXT_SCANNED: "Escaneado",
               TEXT_MIXED: "Misto", TEXT_EMPTY: "Vazio"}


def needs_ocr_status(status: str | None) -> bool:
    return status in (TEXT_SCANNED, TEXT_MIXED)


@dataclass
class DocMeta:
    path: str                                  # relativo à biblioteca, com "/"
    id: str = field(default_factory=lambda: str(uuid.uuid4()).upper())
    favorite: bool = False
    pending_ocr: bool = False                  # o usuário escolheu "Mais tarde"
    is_ocr_result: bool = False                # arquivo criado pelo OCR do app
    ocr_copy_id: str | None = None             # cópia com OCR gerada a partir deste arquivo
    source_id: str | None = None               # arquivo de origem (para os arquivos com OCR)
    text_status: str | None = None
    page_count: int | None = None
    ocr_pages: list[int] | None = None
    signature: str | None = None               # tamanho + data; quando muda, reanalisa
    review_pages: list[int] | None = None      # páginas com baixa confiança no OCR
    ocr_confidence: float | None = None
    last_opened: float | None = None
    has_undo: bool = False
    added: float | None = field(default_factory=time.time)
    locked: bool = False                       # PDF protegido por senha (precisa da senha para abrir)
    signed: int = 0                            # quantas assinaturas digitais o PDF tem (0: nenhuma)
    stamp_spot: list | None = None             # [página, x, y] do carimbo da assinatura, padrão deste documento
    unsafe: bool = False                       # derrubou o leitor isolado ou passou do tempo (1.18.0)

    @classmethod
    def from_dict(cls, d: dict) -> "DocMeta | None":
        """Leitura tolerante: ignora campos desconhecidos e aceita campos ausentes."""
        if not isinstance(d, dict) or not d.get("path") or not valid_id(d.get("id")):
            return None
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in names})


@dataclass
class PDFItem:
    meta: DocMeta
    path: Path            # caminho completo
    size: int
    modified: float

    @property
    def id(self) -> str:
        return self.meta.id

    @property
    def rel(self) -> str:
        return self.meta.path

    @property
    def name(self) -> str:
        return raw(Path(self.rel).stem)          # nome do usuário: não passa pela tradução

    @property
    def folder(self) -> str:
        return self.rel.rsplit("/", 1)[0] if "/" in self.rel else ""

    @property
    def folder_name(self) -> str:
        return raw(self.folder.rsplit("/", 1)[-1]) if self.folder else "Sem pasta"

    @property
    def version(self) -> str:
        """Muda sempre que o arquivo muda (cache de miniaturas)."""
        return f"{self.size}-{int(self.modified * 1000)}"

    @property
    def page_count(self) -> int | None:
        return self.meta.page_count

    @property
    def last_activity(self) -> float:
        return max(self.meta.last_opened or 0, self.modified)


@dataclass
class FolderItem:
    path: str
    doc_count: int          # PDFs diretamente nesta pasta
    total_doc_count: int    # incluindo subpastas
    subfolder_count: int

    @property
    def name(self) -> str:
        return raw(self.path.rsplit("/", 1)[-1])

    @property
    def parent(self) -> str:
        return self.path.rsplit("/", 1)[0] if "/" in self.path else ""


LISTS = {
    "all": "Todos os PDFs",
    "recent": "Recentes",
    "pending": "Sem OCR",
    "ocr": "Com OCR",
    "favorites": "Favoritos",
}


# --- Utilidades ---------------------------------------------------------------

def fold(s: str) -> str:
    """Minúsculas, sem acentos e com espaços normalizados (para a busca)."""
    s = unicodedata.normalize("NFKD", s.casefold())
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return " ".join(s.split())


_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)),
             *(f"LPT{i}" for i in range(1, 10))}


def sanitize(name: str) -> str:
    """Nome válido no Windows (sem extensão)."""
    s = _BAD_CHARS.sub("-", name.replace("\n", " ")).strip()
    if s.lower().endswith(".pdf"):
        s = s[:-4]
    elif s.lower().endswith(".prumo"):
        s = s[:-6]
    s = s.strip(" .")
    if s.upper() in _RESERVED:
        s += "_"
    return (s or tr("Documento"))[:150]


_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def valid_id(value) -> bool:
    """Id de documento: letras, números, hífen e sublinhado (o Prumo cria UUIDs). Nada de barras ou pontos."""
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def signature(size: int, modified: float) -> str:
    return f"{size}-{int(modified)}"


def default_root() -> Path:
    docs = Path.home() / "Documents"
    if os.name == "nt":
        try:  # pasta Documentos real (pode estar no OneDrive)
            import ctypes
            from ctypes import wintypes

            buf = ctypes.create_unicode_buffer(wintypes.MAX_PATH)
            if ctypes.windll.shell32.SHGetFolderPathW(None, 5, None, 0, buf) == 0:
                docs = Path(buf.value)
        except Exception:
            pass
    return docs / "Prumo PDF"


def local_data_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "Prumo PDF"


def thumb_prefix(path: str | Path) -> str:
    """Início do nome das miniaturas de um arquivo no disco: dá para apagar todas as de um PDF de uma vez."""
    return hashlib.sha1(os.path.normcase(os.path.abspath(str(path))).encode("utf-8")).hexdigest()[:16]


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


# --- Biblioteca ---------------------------------------------------------------

class Library:
    def __init__(self, root: str | Path, local_dir: str | Path | None = None):
        self.root = Path(root)
        key = hashlib.sha1(str(self.root.resolve()).lower().encode()).hexdigest()[:12]
        local = Path(local_dir) if local_dir else local_data_dir() / key
        self.meta_dir = self.root / META_DIR
        # Cofre (1.19.0): com o arquivo de chaves na pasta, os PDFs ficam cifrados (.prumo) e os metadados
        # vão para biblioteca.prumo. O cofre tem de estar aberto (vault.current) antes de criar a biblioteca.
        import vault as _vault
        self.vault = None
        if _vault.Vault.exists(self.meta_dir):
            v = _vault.require()
            if v.keyfile.resolve() != (self.meta_dir / _vault.KEYFILE_NAME).resolve():
                raise _vault.WrongVault("O cofre aberto não é o desta biblioteca.")
            self.vault = v
        self.ext = _vault.EXT if self.vault is not None else ".pdf"
        self.meta_file = self.meta_dir / ("biblioteca.prumo" if self.vault is not None else "library.json")
        self.strays_sealed = 0
        self.versions_dir = local / "Versions"
        self.text_dir = local / "Text"
        self.thumbs_dir = local / "Thumbs"
        self.temp_dir = local / "tmp"
        for d in (self.root, self.meta_dir, self.versions_dir, self.text_dir, self.thumbs_dir, self.temp_dir):
            d.mkdir(parents=True, exist_ok=True)
        _hide(self.meta_dir)
        self.items: list[PDFItem] = []
        self.folders: list[FolderItem] = []
        self._metas: dict[str, DocMeta] = {}
        self._texts: dict[str, str] = {}
        self._listeners = []
        # Sincronização com outros aparelhos pelo arquivo compartilhado (ver _sync_disk).
        self._disk_stamp = None                       # (mtime_ns, tamanho) do library.json lido ou gravado
        self._disk_entries: dict[str, dict] = {}      # caminho em minúsculas -> entrada do arquivo
        self._snap: dict[str, dict] = {}              # valores compartilhados na última sincronização
        self._known: set[str] = set()                 # caminhos que já existiram neste aparelho
        self._tree = None
        self._load_meta()
        self.reload()

    # --- avisos de mudança ---
    def add_listener(self, fn) -> None:
        self._listeners.append(fn)

    def _changed(self) -> None:
        for fn in list(self._listeners):
            fn()

    # --- leitura ---
    @property
    def locked(self) -> bool:
        """Biblioteca com cofre trancado: nada é lido nem gravado até destrancar."""
        return self.vault is not None and not self.vault.unlocked

    def reload(self) -> None:
        if self.locked:
            return
        if self.vault is not None:
            self._seal_strays()
        self._sync_disk()
        files, dirs = [], []
        tree = hashlib.sha1()        # a mesma conta de _scan_tree, feita na mesma passada pela pasta
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d != META_DIR)
            tree.update(dirpath.encode("utf-8", "surrogatepass"))
            rel_dir = os.path.relpath(dirpath, self.root).replace(os.sep, "/")
            rel_dir = "" if rel_dir == "." else rel_dir
            for d in dirnames:
                dirs.append(f"{rel_dir}/{d}" if rel_dir else d)
            for f in sorted(filenames):
                if f.startswith(".") or f.lower().endswith(".part"):
                    continue
                if not f.lower().endswith(self.ext):
                    continue
                full = Path(dirpath) / f
                try:
                    st = full.stat()
                except OSError:
                    continue
                tree.update(f"{f}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", "surrogatepass"))
                rel = f"{rel_dir}/{f}" if rel_dir else f
                files.append((full, rel, st.st_size, st.st_mtime))

        old_paths = {k: m.path for k, m in self._metas.items()}
        by_path = {m.path.lower(): m for m in self._metas.values()}
        new_metas: dict[str, DocMeta] = {}
        items = []
        used_ids = {m.id for m in self._metas.values()}
        for full, rel, size, mtime in files:
            meta = by_path.get(rel.lower()) or self._new_meta(rel, used_ids)
            meta.path = rel
            new_metas[meta.id] = meta
            items.append(PDFItem(meta, full, size, mtime))
        for gone in set(self._metas) - set(new_metas):
            # Saiu da biblioteca (Lixeira, apagado, movido para fora): nada dele fica na pasta do Prumo.
            self.purge_local(gone, self.root / self._metas[gone].path)
        changed = set(new_metas) != set(self._metas) or any(
            m.path != old_paths.get(k) for k, m in new_metas.items())
        self._metas = new_metas
        self.items = sorted(items, key=lambda i: i.modified, reverse=True)

        dirs.sort(key=lambda s: s.casefold())
        self.folders = []
        for d in dirs:
            prefix = d + "/"
            self.folders.append(FolderItem(
                path=d,
                doc_count=sum(1 for i in items if i.folder == d),
                total_doc_count=sum(1 for i in items if i.rel.startswith(prefix)),
                subfolder_count=sum(1 for x in dirs if x.rsplit("/", 1)[0] == d and "/" in x)))
        self._known |= {m.path.lower() for m in new_metas.values()}
        self._tree = tree.hexdigest()
        if changed:
            self.save_meta()
        self._changed()

    def reload_if_changed(self) -> bool:
        """Para a sincronização: só recarrega se algo mudou na pasta (ou no library.json)."""
        if self.locked:
            return False
        if self._scan_tree() == self._tree and self._stamp() == self._disk_stamp:
            return False
        self.reload()
        return True

    def _scan_tree(self) -> str:
        h = hashlib.sha1()
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith("."))
            h.update(dirpath.encode("utf-8", "surrogatepass"))
            for f in sorted(filenames):
                if f.lower().endswith((".pdf", self.ext)) and not f.startswith("."):
                    try:
                        st = os.stat(os.path.join(dirpath, f))
                    except OSError:
                        continue
                    h.update(f"{f}|{st.st_size}|{st.st_mtime_ns}".encode("utf-8", "surrogatepass"))
        return h.hexdigest()

    def item(self, id: str) -> PDFItem | None:
        return next((i for i in self.items if i.id == id), None)

    def item_by_path(self, rel: str) -> PDFItem | None:
        return next((i for i in self.items if i.rel.lower() == rel.lower()), None)

    def folder(self, path: str) -> FolderItem | None:
        return next((f for f in self.folders if f.path == path), None)

    def items_in_folder(self, path: str) -> list[PDFItem]:
        return sorted((i for i in self.items if i.folder == path), key=lambda i: i.name.casefold())

    def subfolders(self, path: str) -> list[FolderItem]:
        return [f for f in self.folders if f.parent == path]

    @property
    def top_folders(self) -> list[FolderItem]:
        return self.subfolders("")

    def ocr_copy(self, item: PDFItem) -> PDFItem | None:
        return self.item(item.meta.ocr_copy_id) if item.meta.ocr_copy_id else None

    def has_ocr_text(self, item: PDFItem) -> bool:
        return item.meta.is_ocr_result or self.ocr_copy(item) is not None

    def needs_ocr_attention(self, item: PDFItem) -> bool:
        m = item.meta
        if m.locked or m.is_ocr_result or (m.ocr_copy_id and m.ocr_copy_id in self._metas):
            return False
        return m.pending_ocr or needs_ocr_status(m.text_status)

    def items_for(self, list_id: str) -> list[PDFItem]:
        if list_id == "recent":
            limit = time.time() - RECENT_DAYS * 86400
            return sorted((i for i in self.items if i.last_activity >= limit),
                          key=lambda i: i.last_activity, reverse=True)
        if list_id == "pending":
            return [i for i in self.items if self.needs_ocr_attention(i)]
        if list_id == "ocr":
            return [i for i in self.items if i.meta.is_ocr_result]
        if list_id == "favorites":
            return [i for i in self.items if i.meta.favorite]
        return list(self.items)

    def count(self, list_id: str) -> int:
        return len(self.items_for(list_id))

    # --- busca ---
    def search(self, query: str, pool: list[PDFItem] | None = None) -> list[PDFItem]:
        q = fold(query)
        if not q:
            return []
        source = self.items if pool is None else pool
        by_name = [i for i in source if q in fold(i.name)]
        ids = {i.id for i in by_name}
        by_text = [i for i in source if i.id not in ids and q in self.text(i.id)]
        return by_name + by_text

    def text(self, id: str) -> str:
        if id not in self._texts:
            try:
                raw = (self.text_dir / f"{id}.txt").read_bytes()
                if self.vault is not None:
                    raw = self.vault.open_local(raw, "texto")
                self._texts[id] = raw.decode("utf-8")
            except (OSError, ValueError):
                self._texts[id] = ""
            except Exception:  # noqa: BLE001 - cofre trancado: sem texto por enquanto (não guarda)
                return ""
        return self._texts[id]

    # --- análise em segundo plano ---
    def pending_analysis(self) -> list[tuple[str, Path, str]]:
        """(id, caminho, assinatura) dos arquivos que ainda não foram analisados."""
        return [(i.id, i.path, signature(i.size, i.modified)) for i in self.items
                if i.meta.signature != signature(i.size, i.modified)]

    @staticmethod
    def analyze(path: Path) -> dict:
        """Roda fora da tela principal, no leitor isolado. Não altera o arquivo."""
        import isolation
        if not isolation.remote():
            return Library.analyze_local(path)
        import sandbox
        try:
            head, _ = sandbox.worker("batch").call("library_analyze", timeout=600.0, doc=sandbox.Doc(path))
        except (sandbox.SandboxCrashed, sandbox.SandboxTimeout):
            return {"error": sandbox.UNSAFE_MESSAGE, "unsafe": True, "page_count": None, "status": None,
                    "ocr_pages": [], "text": ""}
        return Library.check_analysis(head.get("result"))

    @staticmethod
    def check_analysis(r) -> dict:
        """Confere a resposta do leitor isolado campo a campo (ela não é confiável)."""
        def bad():
            raise ValueError("resposta inválida do leitor isolado")
        if not isinstance(r, dict):
            bad()
        out = {}
        for k, types in (("locked", (bool,)), ("unsafe", (bool,)), ("page_count", (int, type(None))),
                         ("status", (str, type(None))),
                         ("text", (str,)), ("signed", (int,)), ("error", (str,))):
            if k in r:
                if not isinstance(r[k], types) or (types[0] is int and isinstance(r[k], bool)):
                    bad()
                out[k] = r[k]
        pages = r.get("ocr_pages", [])
        if not isinstance(pages, list) or not all(isinstance(n, int) and not isinstance(n, bool) for n in pages):
            bad()
        out["ocr_pages"] = pages
        out.setdefault("text", "")
        out.setdefault("status", None)
        out.setdefault("page_count", None)
        return out

    @staticmethod
    def analyze_local(path: Path) -> dict:
        import core

        import pdfops
        if pdfops.is_encrypted(path):
            return {"locked": True, "page_count": pdfops.page_count_locked(path), "status": None,
                    "ocr_pages": [], "text": ""}
        info = core.analyze_pdf(path, with_text=True)    # uma passada só: classifica e guarda o texto
        if info.error:
            return {"error": info.error, "page_count": None, "status": None, "ocr_pages": [], "text": ""}
        kinds = [p.kind for p in info.pages]
        need = info.ocr_pages
        if not kinds:
            status = TEXT_EMPTY
        elif not need:
            status = TEXT_DIGITAL
        elif len(need) == len(kinds):
            status = TEXT_SCANNED
        else:
            status = TEXT_MIXED
        text = "\n".join(info.texts or [])
        try:
            import signing
            signed = signing.signature_count(path)
        except Exception:  # noqa: BLE001
            signed = 0
        return {"page_count": info.page_count, "status": status, "ocr_pages": need, "text": text, "signed": signed}

    def apply_analysis(self, id: str, sig: str, result: dict) -> None:
        meta = self._metas.get(id)
        if meta is None or self.locked:
            return
        folded = fold(result.get("text") or "")
        try:
            raw = folded.encode("utf-8")
            if self.vault is not None:
                raw = self.vault.seal_local(raw, "texto")      # o texto extraído também fica cifrado
            (self.text_dir / f"{id}.txt").write_bytes(raw)
        except OSError:
            pass
        self._texts[id] = folded
        meta.signature = sig
        meta.locked = bool(result.get("locked"))
        meta.unsafe = bool(result.get("unsafe"))
        meta.signed = int(result.get("signed") or 0)
        meta.page_count = result.get("page_count")
        meta.text_status = result.get("status")
        meta.ocr_pages = result.get("ocr_pages") or []

    def finish_analysis(self) -> None:
        self.save_meta()
        self._changed()

    # --- metadados ---
    # O .prumo/library.json fica dentro da biblioteca. Quando a biblioteca está numa nuvem, o mesmo
    # arquivo é lido e gravado pelo Prumo de outros aparelhos (outro computador, o iPhone). Para não
    # perder o que o outro aparelho mudou, antes de gravar o arquivo é relido e os campos
    # compartilhados que não mudaram aqui desde a última leitura são trazidos de lá.
    def _stamp(self):
        try:
            st = self.meta_file.stat()
            return (st.st_mtime_ns, st.st_size)
        except OSError:
            return None

    def _read_disk(self) -> list[dict]:
        try:
            raw = self.meta_file.read_bytes()
            if self.vault is not None:
                raw = self.vault.open(raw)
            data = json.loads(raw.decode("utf-8"))
        except (OSError, ValueError):
            return []
        if not isinstance(data, list):
            return []
        out = []
        for d in data:
            # O arquivo pode vir de outro aparelho ou de uma pasta compartilhada: o id vira nome de arquivo
            # nas pastas do Prumo (texto extraído, versão para desfazer), então só entra se tiver formato de id.
            if not isinstance(d, dict) or not isinstance(d.get("path"), str) or not d["path"] \
                    or not valid_id(d.get("id")):
                continue
            for f in REF_FIELDS:
                if d.get(f) is not None and not valid_id(d.get(f)):
                    d = dict(d, **{f: None})
            out.append(d)
        return out

    def _load_meta(self) -> None:
        self._disk_stamp = self._stamp()
        entries = self._read_disk()
        for d in entries:
            m = DocMeta.from_dict(d)
            if m:
                self._metas.setdefault(m.id, m)
        self._set_disk(entries)
        self._snap = self._shared_values()

    def _set_disk(self, entries: list[dict]) -> None:
        self._disk_entries = {}
        for d in entries:
            self._disk_entries.setdefault(str(d["path"]).replace("\\", "/").lower(), d)

    def _shared_values(self) -> dict[str, dict]:
        """Valores compartilhados de cada arquivo deste aparelho, com as referências como caminho."""
        id_path = {m.id: m.path.lower() for m in self._metas.values()}
        out = {}
        for m in self._metas.values():
            vals = {f: getattr(m, f) for f in SHARED_FIELDS}
            for f in REF_FIELDS:
                if vals[f]:
                    vals[f] = id_path.get(vals[f], "id:" + vals[f])
            out[m.path.lower()] = vals
        return out

    def _disk_values(self, entry: dict, disk_id_path: dict[str, str]) -> dict:
        vals = {}
        for f in SHARED_FIELDS:
            v = entry.get(f)
            if f in REF_FIELDS:
                vals[f] = (disk_id_path.get(v, "id:" + str(v))) if v else None
            else:
                vals[f] = bool(v)
        return vals

    def _resolve_ref(self, value, by_path: dict[str, DocMeta]):
        if not value:
            return None
        if value.startswith("id:"):
            return value[3:] if valid_id(value[3:]) else None
        m = by_path.get(value)
        if m:
            return m.id
        entry = self._disk_entries.get(value)
        mid = entry.get("id") if entry else None
        return mid if valid_id(mid) else None

    def _sync_disk(self) -> None:
        """Traz do library.json o que outro aparelho mudou (só quando o arquivo mudou)."""
        stamp = self._stamp()
        if stamp == self._disk_stamp:
            return
        self._disk_stamp = stamp
        entries = self._read_disk()
        self._set_disk(entries)
        if not entries:
            return
        disk_id_path = {d["id"]: str(d["path"]).replace("\\", "/").lower() for d in entries}
        local = self._shared_values()
        by_path = {m.path.lower(): m for m in self._metas.values()}
        for p, entry in self._disk_entries.items():
            m = by_path.get(p)
            if m is None:
                continue
            disk = self._disk_values(entry, disk_id_path)
            snap = self._snap.get(p)
            for f in SHARED_FIELDS:
                if snap is not None and local[p][f] != snap[f]:
                    continue            # mudou aqui depois da última sincronização: vale o daqui
                if disk[f] != local[p][f]:
                    setattr(m, f, self._resolve_ref(disk[f], by_path) if f in REF_FIELDS else disk[f])
        self._snap = self._shared_values()

    def _new_meta(self, rel: str, used_ids: set[str]) -> DocMeta:
        """Arquivo novo na pasta. Se ele veio de outro aparelho, usa o id e os favoritos de lá."""
        entry = self._disk_entries.get(rel.lower())
        if not entry:
            return DocMeta(path=rel)
        kwargs = {f: entry.get(f) for f in SHARED_FIELDS if entry.get(f) is not None}
        mid = entry.get("id")
        if valid_id(mid) and mid not in used_ids:
            kwargs["id"] = mid
            used_ids.add(mid)
        try:
            return DocMeta(path=rel, **kwargs)
        except TypeError:
            return DocMeta(path=rel)

    def save_meta(self) -> None:
        if self.locked:
            return
        self._sync_disk()
        local = {m.path.lower() for m in self._metas.values()}
        rows = [asdict(m) for m in sorted(self._metas.values(), key=lambda m: m.path)]
        # Arquivos que outro aparelho registrou e que ainda não chegaram aqui pela nuvem: ficam no arquivo.
        rows += [e for p, e in self._disk_entries.items() if p not in local and p not in self._known]
        data = json.dumps(rows, ensure_ascii=False, indent=1).encode("utf-8")
        if self.vault is not None:
            data = self.vault.seal(data, {"kind": "biblioteca"})
        tmp = self.meta_file.with_name(self.meta_file.name + ".part")
        try:
            self.meta_dir.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            os.replace(tmp, self.meta_file)
        except OSError:
            return
        self._disk_stamp = self._stamp()
        self._set_disk(rows)
        self._known |= local
        self._snap = self._shared_values()

    def update(self, id: str, **changes) -> None:
        meta = self._metas.get(id)
        if meta is None:
            return
        for k, v in changes.items():
            setattr(meta, k, v)
        self.save_meta()
        self._changed()

    def set_favorite(self, item: PDFItem, value: bool) -> None:
        self.update(item.id, favorite=value)

    def set_pending_ocr(self, item: PDFItem, value: bool) -> None:
        self.update(item.id, pending_ocr=value)

    def mark_opened(self, item: PDFItem) -> None:
        self.update(item.id, last_opened=time.time())

    # --- caminhos ---
    def folder_path(self, rel: str) -> Path:
        return self.root / rel if rel else self.root

    def rel_of(self, full: Path) -> str:
        return os.path.relpath(full, self.root).replace(os.sep, "/")

    def unique_path(self, folder: str, base: str) -> Path:
        d = self.folder_path(folder)
        clean = sanitize(base)
        cand = d / f"{clean}{self.ext}"
        n = 2
        while cand.exists():
            cand = d / f"{clean} ({n}){self.ext}"
            n += 1
        return cand

    def temp_path(self, name: str | None = None) -> Path:
        return self.temp_dir / f"{name or uuid.uuid4().hex}{self.ext}"

    # --- pastas ---
    def create_folder(self, name: str, parent: str = "") -> str:
        clean = sanitize(name)
        path = f"{parent}/{clean}" if parent else clean
        full = self.folder_path(path)
        if full.exists():
            raise UserError(trf("Já existe uma pasta chamada “{}”.", clean))
        full.mkdir(parents=True)
        self.reload()
        return path

    def rename_folder(self, path: str, new_name: str) -> str:
        clean = sanitize(new_name)
        parent = path.rsplit("/", 1)[0] if "/" in path else ""
        new_path = f"{parent}/{clean}" if parent else clean
        if new_path == path:
            return path
        if self.folder_path(new_path).exists() and new_path.lower() != path.lower():
            raise UserError(trf("Já existe uma pasta chamada “{}”.", clean))
        os.rename(self.folder_path(path), self.folder_path(new_path))
        prefix = path + "/"
        for m in self._metas.values():
            if m.path.startswith(prefix):
                m.path = new_path + "/" + m.path[len(prefix):]
        self.save_meta()
        self.reload()
        return new_path

    def delete_folder(self, path: str) -> None:
        if not path:
            return
        _remove_to_trash(self.folder_path(path))
        self.reload()

    # --- arquivos ---
    def rename(self, item: PDFItem, new_name: str) -> None:
        clean = sanitize(new_name)
        dest = item.path.with_name(f"{clean}{self.ext}")
        if dest == item.path:
            return
        if dest.exists() and str(dest).lower() != str(item.path).lower():
            raise UserError(trf("Já existe um PDF chamado “{}” nesta pasta.", clean))
        os.rename(item.path, dest)
        item.meta.path = self.rel_of(dest)
        self.save_meta()
        self.reload()

    def move(self, items: list[PDFItem], folder: str) -> None:
        for it in items:
            if it.folder == folder:
                continue
            dest = self.unique_path(folder, it.name)
            shutil.move(str(it.path), str(dest))
            it.meta.path = self.rel_of(dest)
        self.save_meta()
        self.reload()

    def delete(self, items: list[PDFItem], permanent: bool = False) -> None:
        """Manda para a Lixeira; com `permanent`, apaga de vez (não vai para a Lixeira)."""
        for it in items:
            if permanent:
                it.path.unlink(missing_ok=True)
            else:
                _remove_to_trash(it.path)
        self.reload()

    def purge_local(self, id: str, path: str | Path | None = None) -> None:
        """
        Apaga o que o Prumo guarda deste PDF fora da biblioteca: versão para desfazer, texto extraído e
        miniaturas das páginas. Usado quando o PDF sai da biblioteca (inclusive ao proteger com senha).
        """
        for p in (self.versions_dir / f"{id}.pdf", self.text_dir / f"{id}.txt"):
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass
        self._texts.pop(id, None)
        if path is not None:
            for f in self.thumbs_dir.glob(thumb_prefix(path) + "-*.png"):
                try:
                    f.unlink()
                except OSError:
                    pass

    def duplicate(self, item: PDFItem) -> PDFItem | None:
        dest = self.unique_path(item.folder, trf("{} (cópia)", item.name))
        shutil.copy2(item.path, dest)
        return self.register(dest, origin=item.path)

    def copy_into(self, items: list[PDFItem], folder: str) -> list[PDFItem]:
        """Copia PDFs da biblioteca para outra pasta (o original continua onde estava)."""
        rels = []
        for it in items:
            dest = self.unique_path(folder, it.name)
            shutil.copy2(it.path, dest)
            winsys.carry_zone(it.path, dest)
            meta = DocMeta(path=self.rel_of(dest), favorite=False, text_status=it.meta.text_status,
                           page_count=it.meta.page_count, ocr_pages=it.meta.ocr_pages,
                           is_ocr_result=it.meta.is_ocr_result)
            self._metas[meta.id] = meta
            rels.append(meta.path)
        self.save_meta()
        self.reload()
        return [i for i in (self.item_by_path(r) for r in rels) if i]

    def import_files(self, paths: list[str | Path], folder: str = "", move: bool = False) -> list[PDFItem]:
        """
        Traz PDFs de fora para a biblioteca. Com `move` (1.22.0), o original é apagado de vez (não vai para a
        Lixeira) depois de o conteúdo da cópia na biblioteca ser conferido (SHA-256, decifrado se for do cofre).
        Original que não pôde ser apagado (somente leitura, aberto em outro programa) ou cópia que não bateu:
        o original fica onde estava e o nome vai para `import_kept`.
        """
        rels = []
        self.import_kept: list[str] = []
        for p in paths:
            p = Path(p)
            if p.suffix.lower() != ".pdf" or not p.is_file():
                continue
            if move and self.contains(p):          # já está na biblioteca: mover seria só apagar
                continue
            before = _sha256_file(p) if move else None
            dest = self.unique_path(folder, p.stem)
            self.store_copy(p, dest)
            rels.append(self.rel_of(dest))
            if not move:
                continue
            try:
                same = self.content_sha256(dest) == before
            except Exception:  # noqa: BLE001 - qualquer falha na conferência: o original fica
                same = False
            if not same:
                self.import_kept.append(p.name)
                continue
            try:
                os.remove(p)
            except OSError:
                self.import_kept.append(p.name)
        self.reload()
        return [i for i in (self.item_by_path(r) for r in rels) if i]

    def import_bytes(self, data: bytes, name: str, folder: str = "", meta: dict | None = None,
                     zone: str | None = None) -> PDFItem | None:
        """
        Um PDF que chegou na memória (1.23.0: envio cifrado do Got It!) entra na biblioteca sem passar pelo disco
        em texto claro quando o cofre está ligado. `name` já vem limpo (envelope.safe_name).
        """
        import vault as _vault
        dest = self.unique_path(folder, Path(name).stem or "Documento")
        if self.vault is not None and dest.suffix.lower() == _vault.EXT:
            now = int(time.time())
            m = {"name": name, "modified": now, "added": now, **(meta or {})}
            if zone:
                m["zone"] = zone
            payload = self.vault.seal(data, m)
        else:
            payload = bytes(data)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(payload)
        os.replace(tmp, dest)
        winsys.write_zone(dest, zone)
        self.reload()
        return self.item_by_path(self.rel_of(dest))

    def contains(self, path: Path) -> bool:
        """O arquivo está dentro da pasta da biblioteca?"""
        try:
            return self.root.resolve() in Path(path).resolve().parents
        except OSError:
            return False

    def content_sha256(self, path: Path) -> str:
        """SHA-256 do conteúdo de um arquivo da biblioteca (decifrado, se for do cofre)."""
        data = Path(path).read_bytes()
        if self.vault is not None and data[:8] == __import__("vault").MAGIC:
            data = self.vault.open(data)
        return hashlib.sha256(data).hexdigest()

    def store_copy(self, src: Path, dest: Path) -> None:
        """
        Copia um arquivo de fora para dentro da biblioteca. No cofre, o conteúdo entra cifrado (com o nome e a
        marca de "baixado da internet" nos metadados cifrados); fora dele, é uma cópia comum.
        """
        import vault as _vault
        src, dest = Path(src), Path(dest)
        zone = winsys.read_zone(src)
        if self.vault is not None and dest.suffix.lower() == _vault.EXT:
            data = _vault.read_doc(src)
            meta = {"name": src.name, "modified": int(src.stat().st_mtime), "added": int(time.time())}
            if zone:
                meta["zone"] = zone
            payload = self.vault.seal(data, meta)
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(payload)
            os.replace(tmp, dest)
        else:
            shutil.copy2(src, dest)
        winsys.write_zone(dest, zone)

    def migrate_to_vault(self, v, progress=None) -> int:
        """
        Liga o cofre nesta biblioteca: cada PDF vira .prumo (conferido antes de o original ser apagado), os
        metadados vão para biblioteca.prumo, o texto extraído e os resumos passam a ser cifrados, e as cópias
        locais em texto claro (miniaturas, versões para desfazer) são apagadas. Devolve quantos PDFs cifrou.
        """
        listeners, self._listeners = self._listeners, []     # ver migrate_from_vault
        try:
            return self._seal_all(v, progress)
        finally:
            self._listeners = listeners

    def _seal_all(self, v, progress=None) -> int:
        import hashlib as _h

        import vault as _vault
        self.reload()
        old_meta = self.meta_file
        self.vault, self.ext = v, _vault.EXT
        self.meta_file = self.meta_dir / "biblioteca.prumo"
        items = list(self.items)
        done = 0
        for k, it in enumerate(items, 1):
            if progress:
                progress(k, len(items), it.name)
            src = it.path
            dest = self.unique_path(it.folder, it.name)
            original = src.read_bytes()
            self.store_copy(src, dest)
            if _h.sha256(v.open(dest.read_bytes())).digest() != _h.sha256(original).digest():
                dest.unlink(missing_ok=True)
                raise UserError(trf("Não foi possível conferir a cópia cifrada de “{}”. Nada foi apagado.", it.name))
            it.meta.path = self.rel_of(dest)
            it.meta.has_undo = False
            src.unlink()
            done += 1
        self._seal_strays()
        # texto extraído: cifrado; miniaturas e versões para desfazer: apagadas (refeitas quando precisar)
        for f in self.text_dir.glob("*.txt"):
            try:
                raw = f.read_bytes()
                if not raw.startswith(b"PRL1"):
                    f.write_bytes(v.seal_local(raw, "texto"))
            except OSError:
                pass
        for d in (self.thumbs_dir, self.versions_dir):
            for f in d.glob("*"):
                try:
                    f.unlink()
                except OSError:
                    pass
        import summary as _summary
        store = Path(self.root, *_summary.STORE_DIR)
        for f in store.glob("*.json") if store.is_dir() else []:
            try:
                raw = f.read_bytes()
                if not _vault.is_sealed(raw):
                    tmp = f.with_suffix(".tmp")
                    tmp.write_bytes(v.seal(raw, {"kind": "resumo"}))
                    os.replace(tmp, f)
            except OSError:
                pass
        self._texts.clear()
        self._disk_stamp = None
        self._disk_entries = {}
        self.save_meta()
        if old_meta != self.meta_file:
            old_meta.unlink(missing_ok=True)
        self.reload()
        return done

    def migrate_from_vault(self, v, progress=None) -> int:
        """
        Desliga o cofre nesta biblioteca (o caminho inverso de migrate_to_vault): cada .prumo volta a ser .pdf, com
        o nome, a data e a marca de "baixado da internet" guardados nos metadados cifrados; o PDF decifrado é
        conferido (SHA-256) antes de o .prumo ser apagado. Os metadados voltam para library.json, o texto extraído
        e os resumos voltam a texto comum, as miniaturas e versões cifradas são apagadas (refeitas quando
        precisar) e, no fim, o arquivo de chaves é apagado. Se algo falhar no meio, o cofre continua ligado e os
        PDFs já decifrados voltam a ser cifrados na próxima leitura da pasta (_seal_strays); dá para tentar de
        novo. Devolve quantos PDFs decifrou.
        """
        import vault as _vault
        if self.vault is None:
            return 0
        if not v.unlocked:
            raise _vault.VaultLocked()
        self._unsealing = True
        # roda numa linha separada (run_with_progress): quem escuta a biblioteca mexe na tela, e isso só pode
        # acontecer na linha da tela. Quem chamou avisa a tela no fim (app._library_changed).
        listeners, self._listeners = self._listeners, []
        try:
            self.reload()
            return self._unseal_all(v, progress)
        finally:
            self._unsealing = False
            self._listeners = listeners

    def _unseal_all(self, v, progress) -> int:
        import hashlib as _h

        import summary as _summary
        import vault as _vault
        targets: list[tuple[Path, str, object]] = [(it.path, it.folder, it) for it in self.items]
        known = {t[0].resolve() for t in targets}
        for dirpath, dirnames, filenames in os.walk(self.root):       # .prumo que ainda não estão na lista
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != META_DIR]
            for f in filenames:
                full = Path(dirpath) / f
                if f.lower().endswith(_vault.EXT) and full.resolve() not in known and _sealed(full):
                    rel_dir = os.path.relpath(dirpath, self.root).replace(os.sep, "/")
                    targets.append((full, "" if rel_dir == "." else rel_dir, None))
        done = 0
        for k, (src, folder, it) in enumerate(targets, 1):
            if progress:
                progress(k, len(targets), src.stem)
            data, meta = v.open(src.read_bytes(), want_meta=True)
            meta = meta if isinstance(meta, dict) else {}
            dest = core_unique(self.folder_path(folder), src.stem, ".pdf")
            tmp = dest.with_name(dest.name + ".part")
            tmp.write_bytes(data)
            if _h.sha256(tmp.read_bytes()).digest() != _h.sha256(data).digest():
                tmp.unlink(missing_ok=True)
                raise UserError(trf("Não foi possível conferir a cópia decifrada de “{}”. Nada foi apagado.",
                                    src.stem))
            os.replace(tmp, dest)
            try:
                modified = meta.get("modified")
                if isinstance(modified, int) and modified > 0:
                    os.utime(dest, (modified, modified))
            except OSError:
                pass
            zone = meta.get("zone")
            winsys.write_zone(dest, zone if isinstance(zone, str) else None)
            if it is not None:
                it.meta.path = self.rel_of(dest)
                it.meta.has_undo = False
            src.unlink()
            done += 1
        # texto extraído e resumos: de volta a texto comum; miniaturas e versões para desfazer: apagadas
        for f in self.text_dir.glob("*.txt"):
            try:
                raw = f.read_bytes()
                if raw.startswith(b"PRL1"):
                    f.write_bytes(v.open_local(raw, "texto"))
            except (OSError, _vault.VaultError):
                f.unlink(missing_ok=True)
        for d in (self.thumbs_dir, self.versions_dir):
            for f in d.glob("*"):
                try:
                    f.unlink()
                except OSError:
                    pass
        store = Path(self.root, *_summary.STORE_DIR)
        for f in store.glob("*.json") if store.is_dir() else []:
            try:
                raw = f.read_bytes()
                if _vault.is_sealed(raw):
                    tmp = f.with_suffix(".tmp")
                    tmp.write_bytes(v.open(raw))
                    os.replace(tmp, f)
            except (OSError, _vault.VaultError):
                pass
        old_meta = self.meta_file
        self.vault, self.ext = None, ".pdf"
        self.meta_file = self.meta_dir / "library.json"
        self._texts.clear()
        self._disk_stamp = None
        self._disk_entries = {}
        self.save_meta()
        if old_meta != self.meta_file:
            old_meta.unlink(missing_ok=True)
        v.keyfile.unlink(missing_ok=True)
        # 1.23.0: as conexões com o Got It! (chaves de troca) só valem com o cofre
        (self.meta_dir / "troca.prumo").unlink(missing_ok=True)
        (local_data_dir() / "troca" / f"{v.vault_id}.prumo").unlink(missing_ok=True)   # 1.25.1: a cópia local
        self.reload()
        return done

    def _seal_strays(self) -> None:
        """PDF solto na pasta do cofre (copiado pelo Explorador ou por outro aparelho): é cifrado e o original some."""
        if getattr(self, "_unsealing", False):     # desligando o cofre: os PDFs decifrados não podem voltar ao cofre
            return
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d != META_DIR]
            for f in filenames:
                if f.startswith(".") or not f.lower().endswith(".pdf"):
                    continue
                src = Path(dirpath) / f
                if _sealed(src):
                    continue
                rel_dir = os.path.relpath(dirpath, self.root).replace(os.sep, "/")
                folder = "" if rel_dir == "." else rel_dir
                try:
                    self.store_copy(src, self.unique_path(folder, src.stem))
                    src.unlink()
                    self.strays_sealed += 1
                except (OSError, UserError, ValueError):
                    continue

    def register(self, full: Path, origin=None, **meta_fields) -> PDFItem | None:
        """
        Registra um arquivo recém-gravado dentro da biblioteca. `origin`: o arquivo (ou os arquivos) de onde
        ele foi gerado; a marca de "baixado da internet" da origem passa para ele.
        """
        if origin is not None:
            winsys.carry_zone(origin, full)
        if self.vault is not None and not _sealed(full):
            raise UserError("O arquivo foi gravado fora do cofre. Nada foi incluído na biblioteca.")
        meta = DocMeta(path=self.rel_of(full), **meta_fields)
        self._metas[meta.id] = meta
        self.save_meta()
        self.reload()
        return self.item(meta.id)

    def adopt(self, tmp: Path, name: str, folder: str, origin=None, **meta_fields) -> PDFItem:
        """Move um arquivo pronto (ex.: resultado do OCR) para a biblioteca. `origin`: ver register."""
        dest = self.unique_path(folder, name)
        zone = winsys.read_zone(tmp)
        if self.vault is not None and not _sealed(tmp):
            self.store_copy(Path(tmp), dest)             # arquivo pronto em texto claro: entra cifrado
            Path(tmp).unlink(missing_ok=True)
        else:
            shutil.move(str(tmp), str(dest))
        winsys.write_zone(dest, zone)
        item = self.register(dest, origin=origin, **meta_fields)
        if item is None:
            raise UserError("O arquivo foi salvo, mas não apareceu na biblioteca.")
        return item

    def update_after_ocr(self, original: PDFItem, result: PDFItem,
                         review_pages: list[int], confidence: float | None) -> None:
        o, r = self._metas.get(original.id), self._metas.get(result.id)
        if o:
            o.pending_ocr = False
            o.ocr_copy_id = result.id
        if r:
            r.is_ocr_result = True
            r.source_id = original.id
            r.review_pages = review_pages
            r.ocr_confidence = confidence
        self.save_meta()
        self._changed()

    # --- alterar o próprio arquivo (com "Desfazer") ---
    def modify(self, item: PDFItem, change, keep_review: bool = False):
        """
        `change(caminho)` altera o arquivo. Antes, guarda a versão atual para o Desfazer.
        Devolve o que `change` devolver. `keep_review`: a mudança não mexe no texto das páginas
        (destaques, por exemplo), então o aviso de revisão do OCR continua valendo.
        """
        backup = self.versions_dir / f"{item.id}.pdf"
        work = self.temp_path()
        zone = winsys.read_zone(item.path)
        shutil.copy2(item.path, work)
        try:
            result = change(work)
            shutil.copy2(item.path, backup)
            _replace(work, item.path)
            winsys.write_zone(item.path, zone)     # a versão nova continua marcada como vinda da internet
        finally:
            work.unlink(missing_ok=True)
        meta = self._metas.get(item.id)
        if meta:
            meta.has_undo = True
            meta.signature = None
            if not keep_review:
                meta.review_pages = None   # depois de mudar as páginas, o relatório do OCR deixa de valer
        self.save_meta()
        self.reload()
        return result

    def can_undo(self, item: PDFItem) -> bool:
        return item.meta.has_undo and (self.versions_dir / f"{item.id}.pdf").exists()

    def undo(self, item: PDFItem) -> None:
        backup = self.versions_dir / f"{item.id}.pdf"
        if not backup.exists():
            raise UserError("Não há alteração para desfazer.")
        zone = winsys.read_zone(item.path)
        os.replace(backup, item.path)
        winsys.write_zone(item.path, zone)
        os.utime(item.path, None)
        self.update(item.id, has_undo=False, signature=None)
        self.reload()


def _replace(src: Path, dest: Path, tries: int = 12) -> None:
    """os.replace com novas tentativas: no Windows, o arquivo pode estar aberto por um instante
    (miniatura sendo gerada, antivírus, sincronização da nuvem)."""
    for k in range(tries):
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if k == tries - 1:
                raise
            time.sleep(0.1)


def _hide(path: Path) -> None:
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.SetFileAttributesW(str(path), 0x02)  # FILE_ATTRIBUTE_HIDDEN
        except Exception:
            pass


def core_unique(folder: Path, stem: str, ext: str) -> Path:
    """Caminho livre na pasta: "Nome.pdf", "Nome (2).pdf"..."""
    cand = Path(folder) / f"{stem}{ext}"
    n = 2
    while cand.exists():
        cand = Path(folder) / f"{stem} ({n}){ext}"
        n += 1
    return cand


def _sealed(path) -> bool:
    import vault as _vault
    return _vault.is_sealed(path)


def _remove_to_trash(path: Path) -> None:
    """No Windows, manda para a Lixeira (dá para recuperar). Em outros sistemas, apaga."""
    if os.name == "nt":
        try:
            _recycle_windows(path)
        except Exception:
            # Nunca apaga de vez sem avisar: a tela promete que dá para recuperar na Lixeira.
            raise UserError(trf("Não foi possível mandar “{}” para a Lixeira do Windows. "
                                "Feche o arquivo em outros programas e tente de novo.", path.name)) from None
        return
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _recycle_windows(path: Path) -> None:
    import ctypes
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                    ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                    ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                    ("hNameMappings", ctypes.c_void_p), ("lpszProgressTitle", wintypes.LPCWSTR)]

    FO_DELETE, FOF_ALLOWUNDO, FOF_NOCONFIRMATION, FOF_SILENT, FOF_NOERRORUI = 3, 0x40, 0x10, 0x4, 0x400
    op = SHFILEOPSTRUCTW(None, FO_DELETE, str(path.resolve()) + "\0", None,
                         FOF_ALLOWUNDO | FOF_NOCONFIRMATION | FOF_SILENT | FOF_NOERRORUI, False, None, None)
    if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) != 0 or path.exists():
        raise OSError("Falha ao mandar para a Lixeira")
