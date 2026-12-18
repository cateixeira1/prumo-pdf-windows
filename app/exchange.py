"""
Conexão entre os cofres do Got It! e do Prumo PDF (Envelope Color v1): onde ficam as chaves de troca, os
cartões e os envios cifrados.

Este arquivo é o mesmo no Got It! para Windows e no Prumo PDF para Windows (app/exchange.py). Cada app só
diz como selar e abrir o registro das chaves com o próprio cofre (`seal`/`unseal`) e onde guardá-lo.

- Registro das chaves de troca: dentro do cofre do app (Prumo: .prumo/troca.prumo; Got It!: troca.gotit na
  pasta de dados), selado pelo próprio cofre. Sem o cofre destrancado, não há como mandar nem receber.
- Cópia local (A-6, dez/2026): quando o registro fica numa pasta que a nuvem sincroniza (a biblioteca do Prumo
  no OneDrive, por exemplo), o app guarda também uma cópia selada fora dela (`local_copy`). Ao abrir, as duas se
  juntam (envelope.Identity.merge): uma cópia antiga do registro reposta pela nuvem não traz de volta um parceiro
  desconectado neste computador.
- Pasta de troca: Documentos\\Color Software\\Envios cifrados. Fica fora das pastas dos apps porque o Prumo
  da Microsoft Store (MSIX) não enxerga a pasta de dados de outro app, e vice-versa. Nela ficam só coisas
  que podem ser vistas: os cartões (chaves públicas) e os envelopes (cifrados para um cofre só).
- O cartão publicado na pasta não é confiável por si: o pareamento só termina depois de o usuário conferir o
  código nas duas telas (envelope.pairing_code).
"""

from __future__ import annotations

import os
from pathlib import Path

import envelope

FOLDER_NAME = "Envios cifrados"
# 1 GiB de documento + cabeçalho, metadados e etiquetas dos blocos: acima disso, é recusado sem ler
MAX_ENVELOPE = envelope.MAX_CONTENT + envelope.HEAD_SIZE + envelope.MAX_META + 1024 * envelope.TAG + 1024


def documents_dir() -> Path:
    try:
        from PySide6.QtCore import QStandardPaths
        docs = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        if docs:
            return Path(docs)
    except ImportError:
        pass
    return Path.home() / "Documents"


def default_folder() -> Path:
    return documents_dir() / "Color Software" / FOLDER_NAME


def card_file(folder: Path, app: str) -> Path:
    return Path(folder) / f"cartao-{app}.json"


class Exchange:
    """As conexões de um cofre. `seal`/`unseal`: bytes → bytes com a chave do cofre do app (já destrancado)."""

    def __init__(self, app: str, vault_id: str, store: Path, seal, unseal, folder: Path | None = None,
                 local_copy: Path | None = None):
        if app not in envelope.APPS:
            raise ValueError(app)
        self.app = app
        self.vault_id = vault_id
        self.store = Path(store)
        self._seal, self._unseal = seal, unseal
        self.folder = Path(folder) if folder else default_folder()
        self.local_copy = Path(local_copy) if local_copy else None
        self._identity: envelope.Identity | None = None

    # --- registro das chaves ---
    def has_identity(self) -> bool:
        return self.store.is_file() or (self.local_copy is not None and self.local_copy.is_file())

    def _read(self, path: Path | None) -> envelope.Identity | None:
        if path is None or not path.is_file():
            return None
        return envelope.Identity.from_bytes(self._unseal(path.read_bytes()))

    @property
    def identity(self) -> envelope.Identity:
        if self._identity is None:
            main = self._read(self.store)
            try:
                local = self._read(self.local_copy)
            except Exception:  # noqa: BLE001  (cópia local danificada ou de outro cofre: vale o registro)
                local = None
            if main is None and local is None:
                self._identity = envelope.Identity.new()
                self.save()
            else:
                merged = envelope.Identity.merge(main or local, local if main is not None else None)
                self._identity = merged
                if main is None or local is None or merged.to_bytes() != main.to_bytes() \
                        or merged.to_bytes() != local.to_bytes():
                    self.save()           # o registro (e a cópia local) passam a ter a junção
        return self._identity

    @staticmethod
    def _write(path: Path, payload: bytes) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(payload)
        os.replace(tmp, path)

    def save(self) -> None:
        payload = self._seal(self.identity.to_bytes())
        self._write(self.store, payload)
        if self.local_copy is not None:
            try:
                self._write(self.local_copy, payload)
            except OSError:
                pass                          # sem a cópia local, vale o registro (como antes)

    def my_card(self) -> dict:
        return self.identity.card(self.app, self.vault_id)

    # --- pareamento ---
    def publish_card(self) -> Path:
        """Grava o cartão deste cofre na pasta de troca, para o outro app ler."""
        self.folder.mkdir(parents=True, exist_ok=True)
        dest = card_file(self.folder, self.app)
        tmp = dest.with_name(dest.name + ".part")
        tmp.write_bytes(envelope.card_to_bytes(self.my_card()))
        os.replace(tmp, dest)
        return dest

    def published_card(self, peer: str) -> dict | None:
        """Cartão que o outro app deixou na pasta de troca (ou None). Ainda não é confiável: confira o código."""
        f = card_file(self.folder, peer)
        try:
            if not f.is_file() or f.stat().st_size > 64 * 1024:
                return None
            card = envelope.card_from_bytes(f.read_bytes())
        except (OSError, envelope.EnvelopeError):
            return None
        return card if card["app"] == peer else None

    def code_with(self, card: dict) -> str:
        return envelope.pairing_code(self.my_card(), card)

    def connect(self, card: dict) -> dict:
        entry = self.identity.add_partner(card)
        self.save()
        return entry

    def disconnect(self, card: dict) -> None:
        self.identity.remove_partner(card["vault_id"], card["app"])
        self.save()

    def partner(self, peer: str) -> dict | None:
        """O parceiro do app `peer` conectado por último."""
        if self._identity is None and not self.has_identity():
            return None
        found = self.identity.partners_of(peer)
        return max(found, key=lambda p: p.get("paired", 0)) if found else None

    # --- envio e recebimento ---
    def send(self, data, name: str, peer_card: dict, meta: dict | None = None) -> Path:
        """Grava o envelope na pasta de troca, aos blocos (nunca por cima de outro), e devolve o caminho."""
        peer_card = envelope.check_card(peer_card)
        name = envelope.safe_name(name)
        m = {"name": name, "kind": "pdf", "from_app": self.app, **(meta or {})}
        self.folder.mkdir(parents=True, exist_ok=True)
        stem, ext = Path(name).stem or "Documento", envelope.EXT_FOR[peer_card["app"]]
        dest = self.folder / f"{stem}{ext}"
        n = 2
        while dest.exists():
            dest = self.folder / f"{stem} ({n}){ext}"
            n += 1
        tmp = dest.with_name(dest.name + ".part")
        try:
            with open(tmp, "wb") as f:
                envelope.seal_envelope_to(f, data, m, self.identity, self.my_card(), peer_card)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
        return dest

    def receive(self, path) -> envelope.Opened:
        """Abre o envelope lendo aos blocos: na memória fica só o documento decifrado (até 1 GiB)."""
        path = Path(path)
        if path.stat().st_size > MAX_ENVELOPE:
            raise envelope.EnvelopeError("O envio cifrado é grande demais (até 1 GB).")
        return envelope.open_envelope_file(path, self.identity, self.vault_id)


def is_envelope_path(path) -> bool:
    p = str(path).lower()
    return p.endswith(tuple(envelope.EXT_FOR.values())) and envelope.is_envelope(path)
