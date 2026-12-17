"""
Envelope Color v1: um documento mandado de um cofre da Color Software para outro (Got It! ↔ Prumo PDF).

Este arquivo é o mesmo no Got It! para Windows (app/envelope.py) e no Prumo PDF para Windows
(app/envelope.py). Mudou num, copie para o outro: os testes dos dois conferem os mesmos vetores
(tests/data/envelope_v1). Especificação: docs/envelope-color-v1.md.

Resumo:
- Cada cofre tem uma identidade de troca: um par X25519 (para receber) e um par Ed25519 (para assinar).
  As chaves privadas e a lista de parceiros ficam guardadas dentro do próprio cofre (quem chama este módulo
  é que sela e abre esse registro com a chave do cofre; aqui só há o formato).
- Pareamento: cada app mostra o seu cartão (app, id do cofre e as duas chaves públicas). Os dois apps mostram
  a impressão de cada um dos dois cartões (pairing_code); o usuário confirma que é igual nas duas telas. Se
  alguém trocar um cartão no caminho, as impressões ficam diferentes.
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
FINGERPRINT_LABEL = b"cartao-color v1 impressao"
CARD_FORMAT = "cartao-color"
IDENTITY_FORMAT = "troca-color"
VERSION = 1
APPS = {"prumo": "Prumo PDF", "gotit": "Got It!"}
# Extensão pelo destino: o Windows (e o iPhone) sabem que app abre o envelope.
EXT_FOR = {"prumo": ".prumoenv", "gotit": ".gotitenv"}
MAX_PARTNERS = 64
MAX_REMOVED = 256                   # desconexões guardadas no registro (as mais novas)
MAX_CONTENT = 1 << 30           # 1 GiB, o mesmo limite de PDF do Got It! (assets.MAX_FILE_BYTES)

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


def card_fingerprint(card: dict) -> str:
    """Impressão de um cartão: 24 algarismos (cerca de 80 bits) em 6 grupos de 4."""
    digest = hashlib.sha256(FINGERPRINT_LABEL + b"\n" + card_to_bytes(card)).digest()
    digits = str(int.from_bytes(digest[:16], "big") % 10 ** 24).zfill(24)
    return " ".join(digits[i:i + 4] for i in range(0, 24, 4))


def pairing_code(card_a: dict, card_b: dict) -> str:
    """
    Código de conferência, igual nos dois apps: a impressão de cada um dos dois cartões, em ordem, uma por linha
    (48 algarismos). Cada linha depende de um cartão só. Para enganar a conferência, quem trocar os cartões no
    caminho precisa achar um cartão com a mesma impressão de um cartão verdadeiro (segunda pré-imagem, cerca de
    2^80 tentativas), e não só dois cartões falsos que se combinem (colisão, cerca de 2^40), como acontecia com
    um código só calculado dos dois cartões juntos.
    """
    return "\n".join(sorted([card_fingerprint(card_a), card_fingerprint(card_b)]))


# --- Identidade de troca -------------------------------------------------------------------------------

@dataclass
class Identity:
    """As chaves de troca de um cofre e os parceiros conectados. Guardada cifrada pelo próprio cofre."""
    kx_private: bytes
    sig_private: bytes
    partners: list[dict] = field(default_factory=list)
    # Desconexões (A-6, 17/12/2026): {"vault_id", "app", "at"}. Uma cópia antiga do registro (na nuvem, por
    # exemplo) não traz de volta um parceiro desconectado: ao juntar dois registros, a desconexão mais nova que o
    # pareamento vence (merge). Só vai no JSON quando há alguma (registros antigos continuam iguais, byte a byte).
    removed: list[dict] = field(default_factory=list)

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

    def _removal(self, vault_id: str, app: str) -> dict | None:
        return next((r for r in self.removed if r["vault_id"] == vault_id and r["app"] == app), None)

    def add_partner(self, card: dict) -> dict:
        """Guarda o cartão de um parceiro (o mesmo cofre substitui o anterior). Conectar de novo vale mais que uma
        desconexão anterior, mesmo com o relógio atrasado."""
        card = check_card(card)
        gone = self._removal(card["vault_id"], card["app"])
        entry = {**card, "paired": max(int(time.time()), (gone["at"] + 1) if gone else 0)}
        self.partners = [p for p in self.partners if not (p["vault_id"] == card["vault_id"] and p["app"] == card["app"])]
        if len(self.partners) >= MAX_PARTNERS:
            raise EnvelopeError("Há cofres conectados demais. Desconecte algum antes.")
        self.partners.append(entry)
        self.removed = [r for r in self.removed if r is not gone]
        return entry

    def remove_partner(self, vault_id: str, app: str) -> None:
        """Desconecta e guarda a desconexão (com data depois do pareamento), para que ela vença ao juntar."""
        old = [p for p in self.partners if p["vault_id"] == vault_id and p["app"] == app]
        self.partners = [p for p in self.partners if not (p["vault_id"] == vault_id and p["app"] == app)]
        gone = self._removal(vault_id, app)
        at = max([int(time.time())] + [int(p.get("paired", 0)) + 1 for p in old] + ([gone["at"]] if gone else []))
        self.removed = [r for r in self.removed if r is not gone] + [{"vault_id": vault_id, "app": app, "at": at}]
        self.removed = self.removed[-MAX_REMOVED:]

    @staticmethod
    def merge(keys: "Identity", other: "Identity | None") -> "Identity":
        """Junta dois registros do mesmo cofre: as chaves de `keys`; de cada parceiro (cofre e app), o pareamento
        mais novo; de cada desconexão, a mais nova; e um parceiro com desconexão igual ou mais nova sai."""
        partners: dict = {}
        removed: dict = {}
        for ident in (keys, other):
            for p in (ident.partners if ident is not None else []):
                k = (p["vault_id"], p["app"])
                if k not in partners or p.get("paired", 0) > partners[k].get("paired", 0):
                    partners[k] = dict(p)
            for r in (ident.removed if ident is not None else []):
                k = (r["vault_id"], r["app"])
                if k not in removed or r["at"] > removed[k]["at"]:
                    removed[k] = dict(r)
        kept = [p for k, p in partners.items() if k not in removed or p.get("paired", 0) > removed[k]["at"]]
        kept.sort(key=lambda p: (p.get("paired", 0), p["vault_id"], p["app"]))
        gone = sorted(removed.values(), key=lambda r: (r["at"], r["vault_id"], r["app"]))
        return Identity(keys.kx_private, keys.sig_private, kept[-MAX_PARTNERS:], gone[-MAX_REMOVED:])

    # --- gravação (quem chama sela estes bytes com o cofre) ---
    def to_bytes(self) -> bytes:
        d = {"format": IDENTITY_FORMAT, "version": VERSION, "kx": _b64(self.kx_private), "sig": _b64(self.sig_private),
             "partners": [{**check_card(p), "paired": int(p.get("paired", 0))} for p in self.partners]}
        if self.removed:
            d["removed"] = [{"vault_id": r["vault_id"], "app": r["app"], "at": int(r["at"])} for r in self.removed]
        return _canon(d)

    @classmethod
    def from_bytes(cls, raw: bytes) -> "Identity":
        try:
            d = json.loads(bytes(raw).decode("utf-8"))
            if not isinstance(d, dict) or d.get("format") != IDENTITY_FORMAT or d.get("version") != VERSION:
                raise ValueError
            partners = []
            for p in d.get("partners") or []:
                partners.append({**check_card(p), "paired": int(p.get("paired", 0))})
            removed = []
            for r in d.get("removed") or []:
                if not (isinstance(r, dict) and isinstance(r.get("vault_id"), str) and len(r["vault_id"]) == 32
                        and all(c in "0123456789abcdef" for c in r["vault_id"])
                        and r.get("app") in APPS and isinstance(r.get("at"), int) and not isinstance(r["at"], bool)):
                    raise ValueError("desconexão")
                removed.append({"vault_id": r["vault_id"], "app": r["app"], "at": r["at"]})
            return cls(_unb64(d.get("kx"), 32), _unb64(d.get("sig"), 32), partners[:MAX_PARTNERS],
                       removed[-MAX_REMOVED:])
        except (UnicodeDecodeError, ValueError, TypeError, AttributeError, EnvelopeError):
            raise EnvelopeError("O registro das conexões do cofre está danificado.") from None


# --- Envelope ------------------------------------------------------------------------------------------

@dataclass
class Opened:
    data: bytearray       # decifrado direto aqui, sem segunda cópia
    meta: dict
    sender: dict          # o cartão do parceiro que mandou


def seal_envelope_to(out, data, meta: dict, sender: Identity, sender_card: dict, recipient_card: dict) -> None:
    """Conteúdo → envelope, gravado aos blocos em `out` (um arquivo aberto em modo binário)."""
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PublicKey
    sender_card, recipient_card = check_card(sender_card), check_card(recipient_card)
    view = memoryview(data)
    if len(view) > MAX_CONTENT:
        raise EnvelopeError("O documento é grande demais para um envio cifrado (até 1 GB).")
    meta = dict(meta)
    meta.setdefault("sha256", hashlib.sha256(view).hexdigest())
    meta.setdefault("sent", int(time.time()))
    file_key = os.urandom(32)
    file_id = os.urandom(16)
    prefix = MAGIC + _vault_bytes(sender_card["vault_id"]) + _vault_bytes(recipient_card["vault_id"]) + file_id \
        + struct.pack("<I", CHUNK)
    assert len(prefix) == _HPKE_BOUND
    recipient_key = X25519PublicKey.from_public_bytes(_unb64(recipient_card["kx"], 32))
    wrapped = _suite().encrypt(file_key, recipient_key, info=HPKE_INFO + prefix)
    if len(wrapped) != 80:
        raise EnvelopeError("Falha ao cifrar o envio.")
    signature = sender._sig().sign(prefix + wrapped)
    meta_json = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(meta_json) + TAG > MAX_META:
        raise EnvelopeError("Os dados do envio são grandes demais.")
    meta_nonce = os.urandom(12)
    head = prefix + wrapped + signature + struct.pack("<I", len(meta_json) + TAG) + meta_nonce
    assert len(head) == HEAD_SIZE
    aes = _aesgcm(file_key)
    out.write(head)
    out.write(aes.encrypt(meta_nonce, meta_json, head))
    n = max(1, -(-len(view) // CHUNK))
    for i in range(n):
        out.write(aes.encrypt(_chunk_nonce(i, i == n - 1), bytes(view[i * CHUNK:(i + 1) * CHUNK]), file_id))


def seal_envelope(data, meta: dict, sender: Identity, sender_card: dict, recipient_card: dict) -> bytes:
    """Conteúdo → envelope inteiro (bytes). Para documentos grandes, use seal_envelope_to com um arquivo."""
    import io
    buf = io.BytesIO()
    seal_envelope_to(buf, data, meta, sender, sender_card, recipient_card)
    return buf.getvalue()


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
    import io
    blob = bytes(blob) if not isinstance(blob, (bytes, bytearray)) else blob
    return open_envelope_from(io.BytesIO(blob), len(blob), me, my_vault_id)


def open_envelope_file(path, me: Identity, my_vault_id: str) -> Opened:
    """Envelope num arquivo → como open_envelope, lendo aos blocos (só o conteúdo decifrado fica na memória)."""
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        return open_envelope_from(f, size, me, my_vault_id)


def open_envelope_from(f, size: int, me: Identity, my_vault_id: str) -> Opened:
    from cryptography.exceptions import InvalidSignature, InvalidTag
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    first = f.read(HEAD_SIZE)
    if len(first) < 8 or first[:8] != MAGIC:
        if len(first) >= 7 and first[:7] == MAGIC[:7]:
            raise EnvelopeError("Este envio foi feito por uma versão mais nova do app. Atualize este app.")
        raise NotEnvelope()
    if len(first) < HEAD_SIZE:
        raise EnvelopeDamaged()
    head = bytes(first)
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
    body_len = size - HEAD_SIZE - meta_len
    if chunk != CHUNK or not TAG <= meta_len <= MAX_META or body_len < TAG:
        raise EnvelopeDamaged()
    n = -(-body_len // (CHUNK + TAG))
    plain_len = body_len - n * TAG
    if plain_len < 0 or (body_len % (CHUNK + TAG)) and (body_len % (CHUNK + TAG)) < TAG:
        raise EnvelopeDamaged()
    if plain_len > MAX_CONTENT:
        raise EnvelopeError("O envio cifrado é grande demais (até 1 GB).")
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
        meta_ct = f.read(meta_len)
        if len(meta_ct) != meta_len:
            raise EnvelopeDamaged()
        meta_raw = aes.decrypt(meta_nonce, meta_ct, head)
        data = bytearray(plain_len)
        h = hashlib.sha256()
        pos = 0
        for i in range(n):
            piece = f.read(CHUNK + TAG)
            if len(piece) < TAG:
                raise EnvelopeDamaged()
            part = aes.decrypt(_chunk_nonce(i, i == n - 1), piece, file_id)
            data[pos:pos + len(part)] = part
            h.update(part)
            pos += len(part)
        if pos != plain_len or f.read(1):
            raise EnvelopeDamaged()
    except (InvalidTag, ValueError):
        raise EnvelopeDamaged() from None
    try:
        meta = json.loads(meta_raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise EnvelopeDamaged() from None
    if not isinstance(meta, dict):
        raise EnvelopeDamaged()
    want = meta.get("sha256")
    if isinstance(want, str) and want != h.hexdigest():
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
