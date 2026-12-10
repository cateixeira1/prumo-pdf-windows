"""
Envelope Color v1: um documento mandado de um cofre da Color Software para outro (Got It! ↔ Prumo PDF).

Este arquivo é o mesmo no Got It! para Windows (app/envelope.py) e no Prumo PDF para Windows
(app/envelope.py). Mudou num, copie para o outro: os testes dos dois conferem os mesmos vetores
(tests/data/envelope_v1). Especificação: docs/envelope-color-v1.md.

Resumo:
- Cada cofre tem uma identidade de troca: um par X25519 (para receber) e um par Ed25519 (para assinar).
  As chaves privadas e a lista de parceiros ficam guardadas dentro do próprio cofre (quem chama este módulo
  é que sela e abre esse registro com a chave do cofre; aqui só há o formato).
- Pareamento: cada app mostra o seu cartão (app, id do cofre e as duas chaves públicas). Os dois apps
  calculam o mesmo código de conferência a partir dos dois cartões; o usuário confirma que é igual nas duas
  telas. Se alguém trocar um cartão no caminho, os códigos ficam diferentes.
- Envelope: chave de arquivo aleatória; o conteúdo vai em blocos de 1 MiB com AES-256-GCM, exatamente como
  nos cofres; a chave de arquivo vai embrulhada por HPKE (RFC 9180, modo base, DHKEM(X25519, HKDF-SHA256),
  HKDF-SHA256, AES-256-GCM) para a chave pública do destinatário; o cabeçalho é assinado (Ed25519) pelo
  remetente. O destinatário só abre envelope de um parceiro pareado.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import time
import uuid
from dataclasses import dataclass, field

MAGIC = b"COLRENV\x01"                # 8 bytes; o último é a versão do formato
CHUNK = 1024 * 1024
TAG = 16
MAX_META = 1024 * 1024
HPKE_INFO = b"envelope-color v1"
PAIRING_LABEL = b"pareamento-color v1"
CARD_FORMAT = "cartao-color"
IDENTITY_FORMAT = "troca-color"
VERSION = 1
APPS = {"prumo": "Prumo PDF", "gotit": "Got It!"}
# Extensão pelo destino: o Windows (e o iPhone) sabem que app abre o envelope.
EXT_FOR = {"prumo": ".prumoenv", "gotit": ".gotitenv"}
MAX_PARTNERS = 64

# magia, cofre remetente, cofre destinatário, id do arquivo, tamanho do bloco, HPKE (enc 32 + chave cifrada 48),
# assinatura, tamanho dos metadados cifrados, nonce dos metadados
_HEAD = struct.Struct("<8s16s16s16sI80s64sI12s")
HEAD_SIZE = _HEAD.size                 # 220
_SIGNED = 140                          # bytes 0–139 são assinados
_HPKE_BOUND = 60                       # bytes 0–59 entram no info do HPKE


class EnvelopeError(Exception):
    """Erro com mensagem pronta para o usuário (em português; a tela traduz)."""


class NotEnvelope(EnvelopeError):
    def __init__(self, message: str = "Este arquivo não é um envio cifrado da Color Software."):
        super().__init__(message)


class EnvelopeDamaged(EnvelopeError):
    def __init__(self, message: str = "O envio cifrado está danificado ou foi alterado."):
        super().__init__(message)


class NotForThisVault(EnvelopeError):
    def __init__(self, message: str = "Este envio cifrado foi feito para outro cofre."):
        super().__init__(message)


class UnknownSender(EnvelopeError):
    def __init__(self, message: str = "Este envio cifrado veio de um cofre que não está conectado a este."):
        super().__init__(message)


def _b64(b: bytes) -> str:
    return base64.b64encode(bytes(b)).decode("ascii")


def _unb64(s, size: int | None = None) -> bytes:
    if not isinstance(s, str):
        raise ValueError("base64")
    raw = base64.b64decode(s, validate=True)
    if size is not None and len(raw) != size:
        raise ValueError("tamanho")
    return raw


def _canon(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def _suite():
    from cryptography.hazmat.primitives import hpke
    return hpke.Suite(hpke.KEM.X25519, hpke.KDF.HKDF_SHA256, hpke.AEAD.AES_256_GCM)


def _aesgcm(key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(bytes(key))


def _chunk_nonce(index: int, last: bool) -> bytes:
    return struct.pack(">Q", index) + b"\0\0\0" + (b"\x01" if last else b"\x00")


def _vault_bytes(vault_id: str) -> bytes:
    return uuid.UUID(hex=str(vault_id)).bytes


# --- Cartões -------------------------------------------------------------------------------------------

def check_card(card) -> dict:
    """Confere um cartão recebido (de arquivo ou de outro app) e devolve só os campos conhecidos."""
    try:
        if not isinstance(card, dict) or card.get("format") != CARD_FORMAT:
            raise ValueError
        if card.get("version") != VERSION:
            raise EnvelopeError("Este cartão é de uma versão mais nova do app. Atualize este app.")
        app = card.get("app")
        if app not in APPS:
            raise ValueError
        vid = uuid.UUID(hex=str(card.get("vault_id"))).hex
        if vid != card.get("vault_id"):
            raise ValueError
        kx = _unb64(card.get("kx"), 32)
        sig = _unb64(card.get("sig"), 32)
    except (ValueError, TypeError):
        raise EnvelopeError("O cartão de conexão está danificado.") from None
    return {"format": CARD_FORMAT, "version": VERSION, "app": app, "vault_id": vid,
            "kx": _b64(kx), "sig": _b64(sig)}


def card_from_bytes(raw: bytes) -> dict:
    if len(raw) > 64 * 1024:
        raise EnvelopeError("O cartão de conexão está danificado.")
    try:
        return check_card(json.loads(bytes(raw).decode("utf-8")))
    except (UnicodeDecodeError, ValueError):
        raise EnvelopeError("O cartão de conexão está danificado.") from None


def card_to_bytes(card: dict) -> bytes:
    return _canon(check_card(card))


def pairing_code(card_a: dict, card_b: dict) -> str:
    """Código de conferência dos dois cartões, igual nos dois apps: 24 algarismos em 6 grupos de 4."""
    parts = sorted([card_to_bytes(card_a), card_to_bytes(card_b)])
    digest = hashlib.sha256(PAIRING_LABEL + b"\n" + parts[0] + b"\n" + parts[1]).digest()
    digits = str(int.from_bytes(digest[:16], "big") % 10 ** 24).zfill(24)
    return " ".join(digits[i:i + 4] for i in range(0, 24, 4))


# --- Identidade de troca -------------------------------------------------------------------------------

@dataclass
class Identity:
    """As chaves de troca de um cofre e os parceiros conectados. Guardada cifrada pelo próprio cofre."""
    kx_private: bytes
    sig_private: bytes
    partners: list[dict] = field(default_factory=list)

    @classmethod
    def new(cls) -> "Identity":
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
        raw = (Encoding.Raw, PrivateFormat.Raw, NoEncryption())
        return cls(X25519PrivateKey.generate().private_bytes(*raw), Ed25519PrivateKey.generate().private_bytes(*raw))

    def _kx(self):
        from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
        return X25519PrivateKey.from_private_bytes(self.kx_private)

    def _sig(self):
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        return Ed25519PrivateKey.from_private_bytes(self.sig_private)

    def card(self, app: str, vault_id: str) -> dict:
        from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
        raw = (Encoding.Raw, PublicFormat.Raw)
        return check_card({"format": CARD_FORMAT, "version": VERSION, "app": app, "vault_id": vault_id,
                           "kx": _b64(self._kx().public_key().public_bytes(*raw)),
                           "sig": _b64(self._sig().public_key().public_bytes(*raw))})

    # --- parceiros ---
    def partner(self, vault_id: str, app: str | None = None) -> dict | None:
        for p in self.partners:
            if p["vault_id"] == vault_id and (app is None or p["app"] == app):
                return p
        return None

    def partners_of(self, app: str) -> list[dict]:
        return [p for p in self.partners if p["app"] == app]

    def add_partner(self, card: dict) -> dict:
        """Guarda o cartão de um parceiro (o mesmo cofre substitui o anterior)."""
        card = check_card(card)
        entry = {**card, "paired": int(time.time())}
        self.partners = [p for p in self.partners if not (p["vault_id"] == card["vault_id"] and p["app"] == card["app"])]
        if len(self.partners) >= MAX_PARTNERS:
            raise EnvelopeError("Há cofres conectados demais. Desconecte algum antes.")
        self.partners.append(entry)
        return entry

    def remove_partner(self, vault_id: str, app: str) -> None:
        self.partners = [p for p in self.partners if not (p["vault_id"] == vault_id and p["app"] == app)]

    # --- gravação (quem chama sela estes bytes com o cofre) ---
    def to_bytes(self) -> bytes:
        return _canon({"format": IDENTITY_FORMAT, "version": VERSION, "kx": _b64(self.kx_private),
                       "sig": _b64(self.sig_private),
                       "partners": [{**check_card(p), "paired": int(p.get("paired", 0))} for p in self.partners]})

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Identity":
        try:
            d = json.loads(bytes(raw).decode("utf-8"))
            if not isinstance(d, dict) or d.get("format") != IDENTITY_FORMAT or d.get("version") != VERSION:
                raise ValueError
            partners = []
            for p in d.get("partners") or []:
                partners.append({**check_card(p), "paired": int(p.get("paired", 0))})
            return cls(_unb64(d.get("kx"), 32), _unb64(d.get("sig"), 32), partners[:MAX_PARTNERS])
        except (UnicodeDecodeError, ValueError, TypeError, AttributeError, EnvelopeError):
            raise EnvelopeError("O registro das conexões do cofre está danificado.") from None


# --- Envelope ------------------------------------------------------------------------------------------

@dataclass
class Opened:
    data: bytes
    meta: dict
    sender: dict          # o cartão do parceiro que mandou


def seal_envelope(data, meta: dict, sender: Identity, sender_card: dict, recipient_card: dict,
         *, _file_key: bytes | None = None, _file_id: bytes | None = None, _meta_nonce: bytes | None = None,
         _hpke=None) -> bytes:
    """Conteúdo → envelope inteiro (bytes), para o cofre do cartão `recipient_card`."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    sender_card, recipient_card = check_card(sender_card), check_card(recipient_card)
    meta = dict(meta)
    meta.setdefault("sha256", hashlib.sha256(bytes(data)).hexdigest())
    meta.setdefault("sent", int(time.time()))
    file_key = _file_key or os.urandom(32)
    file_id = _file_id or os.urandom(16)
    prefix = MAGIC + _vault_bytes(sender_card["vault_id"]) + _vault_bytes(recipient_card["vault_id"]) + file_id \
        + struct.pack("<I", CHUNK)
    assert len(prefix) == _HPKE_BOUND
    recipient_key = X25519PublicKey.from_public_bytes(_unb64(recipient_card["kx"], 32))
    wrapped = (_hpke or _suite().encrypt)(file_key, recipient_key, info=HPKE_INFO + prefix)
    if len(wrapped) != 80:
        raise EnvelopeError("Falha ao cifrar o envio.")
    signature = sender._sig().sign(prefix + wrapped)
    meta_json = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(meta_json) + TAG > MAX_META:
        raise EnvelopeError("Os dados do envio são grandes demais.")
    meta_nonce = _meta_nonce or os.urandom(12)
    head = prefix + wrapped + signature + struct.pack("<I", len(meta_json) + TAG) + meta_nonce
    assert len(head) == HEAD_SIZE
    aes = _aesgcm(file_key)
    out = [head, aes.encrypt(meta_nonce, meta_json, head)]
    view = memoryview(bytes(data))
    n = max(1, -(-len(view) // CHUNK))
    for i in range(n):
        out.append(aes.encrypt(_chunk_nonce(i, i == n - 1), bytes(view[i * CHUNK:(i + 1) * CHUNK]), file_id))
    return b"".join(out)


def is_envelope(data_or_path) -> bool:
    if isinstance(data_or_path, (bytes, bytearray, memoryview)):
        return bytes(data_or_path[:8]) == MAGIC
    try:
        with open(data_or_path, "rb") as f:
            return f.read(8) == MAGIC
    except OSError:
        return False


def peek(blob) -> tuple[str, str]:
    """(id do cofre remetente, id do cofre destinatário), sem chave nenhuma: para escolher a mensagem."""
    blob = bytes(blob[:HEAD_SIZE])
    if len(blob) < HEAD_SIZE or blob[:8] != MAGIC:
        raise NotEnvelope()
    return uuid.UUID(bytes=blob[8:24]).hex, uuid.UUID(bytes=blob[24:40]).hex


def open_envelope(blob, me: Identity, my_vault_id: str) -> Opened:
    """Envelope (bytes) → conteúdo, metadados e o parceiro que mandou. Recusa qualquer alteração."""
    from cryptography.exceptions import InvalidSignature, InvalidTag
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    blob = memoryview(blob)
    if len(blob) < 8 or bytes(blob[:8]) != MAGIC:
        if len(blob) >= 7 and bytes(blob[:7]) == MAGIC[:7]:
            raise EnvelopeError("Este envio foi feito por uma versão mais nova do app. Atualize este app.")
        raise NotEnvelope()
    if len(blob) < HEAD_SIZE:
        raise EnvelopeDamaged()
    head = bytes(blob[:HEAD_SIZE])
    _m, frm, to, file_id, chunk, wrapped, signature, meta_len, meta_nonce = _HEAD.unpack(head)
    if to != _vault_bytes(my_vault_id):
        raise NotForThisVault()
    sender = None
    for p in me.partners:
        if _vault_bytes(p["vault_id"]) == frm:
            sender = p
            break
    if sender is None:
        raise UnknownSender()
    if chunk != CHUNK or not TAG <= meta_len <= MAX_META or HEAD_SIZE + meta_len > len(blob):
        raise EnvelopeDamaged()
    try:
        Ed25519PublicKey.from_public_bytes(_unb64(sender["sig"], 32)).verify(signature, head[:_SIGNED])
    except InvalidSignature:
        raise EnvelopeDamaged("A assinatura do envio não confere: ele foi alterado ou não veio do cofre conectado.") \
            from None
    try:
        file_key = _suite().decrypt(wrapped, me._kx(), info=HPKE_INFO + head[:_HPKE_BOUND])
        if len(file_key) != 32:
            raise EnvelopeDamaged()
        aes = _aesgcm(file_key)
        meta_raw = aes.decrypt(meta_nonce, bytes(blob[HEAD_SIZE:HEAD_SIZE + meta_len]), head)
        body = blob[HEAD_SIZE + meta_len:]
        n = max(1, -(-len(body) // (CHUNK + TAG)))
        parts = []
        for i in range(n):
            piece = body[i * (CHUNK + TAG):(i + 1) * (CHUNK + TAG)]
            if len(piece) < TAG:
                raise EnvelopeDamaged()
            parts.append(aes.decrypt(_chunk_nonce(i, i == n - 1), bytes(piece), file_id))
    except (InvalidTag, ValueError):
        raise EnvelopeDamaged() from None
    data = b"".join(parts)
    try:
        meta = json.loads(meta_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise EnvelopeDamaged() from None
    if not isinstance(meta, dict):
        raise EnvelopeDamaged()
    want = meta.get("sha256")
    if isinstance(want, str) and want != hashlib.sha256(data).hexdigest():
        raise EnvelopeDamaged()
    return Opened(data, meta, dict(sender))


def safe_name(name, fallback: str = "Documento.pdf") -> str:
    """Nome de arquivo vindo do envelope → só o nome, sem pastas nem caracteres proibidos no Windows."""
    import re
    s = str(name or "").replace("\\", "/").rsplit("/", 1)[-1]
    s = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "-", s).strip(" .")
    if not s or s.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(10)),
                                             *(f"LPT{i}" for i in range(10))}:
        s = fallback
    return s[:180]
