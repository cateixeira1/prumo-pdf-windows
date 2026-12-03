"""
Cofre do Prumo: a biblioteca cifrada (formato "Cofre Prumo v1", o mesmo para Windows e iPhone).

Especificação completa em docs/cofre-prumo-v1.md. Em resumo:

- Chave-mestra: 256 bits aleatórios. Fica no arquivo de chaves (.prumo/cofre.prumo, sincroniza com a
  biblioteca) embrulhada duas vezes com AES-256-GCM: pela senha (Argon2id, 64 MiB, 3 passadas, 1 via) e pela
  chave de recuperação (160 bits aleatórios, HKDF-SHA256). Os dados autenticados incluem o id do cofre e os
  parâmetros da senha.
- Cada PDF vira um arquivo .prumo: cabeçalho com o id do cofre, o id do arquivo e a chave do arquivo
  embrulhada; metadados cifrados (nome original, datas, origem); conteúdo em blocos de 1 MiB com
  AES-256-GCM. O nonce de cada bloco é o número do bloco e a marca de último bloco: trocar, reordenar ou
  cortar blocos é detectado. Toda gravação usa chave de arquivo nova (nunca o mesmo nonce com a mesma chave).
- Chaves derivadas da mestra (HKDF-SHA256, sal = id do cofre): uma embrulha as chaves dos arquivos; outras
  cifram os dados locais (miniaturas, texto extraído).
- Trancar apaga a chave-mestra da memória: ela fica num único bytearray, zerado ao trancar. O Python e a
  biblioteca de criptografia fazem cópias internas que não dá para zerar; o desenho reduz, mas não elimina,
  esse risco.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import threading
import time
import uuid
from pathlib import Path

FORMAT = "cofre-prumo"
VERSION = 1
KEYFILE_NAME = "cofre.prumo"
EXT = ".prumo"
MAGIC = b"PRUMOCF\x01"            # 8 bytes; o último é a versão do formato
CHUNK = 1024 * 1024
TAG = 16
ARGON2 = {"memory_kib": 65536, "iterations": 3, "lanes": 1}
RECOVERY_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"     # Base32 (RFC 4648)
MAX_META = 1024 * 1024

# Campos fixos do cabeçalho de um arquivo .prumo (ver docs/cofre-prumo-v1.md)
_HEAD = struct.Struct("<8s16s16sI12s48sI12s")      # magia, cofre, arquivo, bloco, nonce, chave embrulhada,
HEAD_SIZE = _HEAD.size                             # tamanho dos metadados cifrados, nonce dos metadados


class VaultError(Exception):
    """Erro do cofre com mensagem pronta para o usuário (em português; a tela traduz)."""


class VaultLocked(VaultError):
    def __init__(self, message: str = "O cofre está trancado."):
        super().__init__(message)


class VaultDamaged(VaultError):
    def __init__(self, message: str = "O arquivo do cofre está danificado ou foi alterado."):
        super().__init__(message)


class WrongVault(VaultError):
    def __init__(self, message: str = "Este arquivo é de outro cofre do Prumo."):
        super().__init__(message)


def _b64(b: bytes) -> str:
    return base64.b64encode(b).decode("ascii")


def _unb64(s) -> bytes:
    if not isinstance(s, str):
        raise VaultDamaged()
    try:
        return base64.b64decode(s, validate=True)
    except (ValueError, TypeError):
        raise VaultDamaged() from None


def _aesgcm(key):
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    return AESGCM(bytes(key))


def _hkdf(key, salt: bytes, info: str, length: int = 32) -> bytes:
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info.encode("utf-8")).derive(bytes(key))


def argon2id(password: str, salt: bytes, memory_kib: int, iterations: int, lanes: int) -> bytes:
    from cryptography.hazmat.primitives.kdf.argon2 import Argon2id
    return Argon2id(salt=salt, length=32, iterations=iterations, lanes=lanes,
                    memory_cost=memory_kib).derive(password.encode("utf-8"))


# --- Chave de recuperação -------------------------------------------------------------------------

def _base32(data: bytes) -> str:
    return base64.b32encode(data).decode("ascii").rstrip("=")


def recovery_code(raw: bytes) -> str:
    """20 bytes → 32 letras e números em 8 grupos de 4, mais um grupo de conferência."""
    if len(raw) != 20:
        raise ValueError("a chave de recuperação tem 20 bytes")
    body = _base32(raw)
    check = _base32(hashlib.sha256(b"cofre-prumo recuperacao" + raw).digest())[:4]
    groups = [body[i:i + 4] for i in range(0, 32, 4)] + [check]
    return "-".join(groups)


def parse_recovery(code: str) -> bytes:
    """Texto digitado → 20 bytes. Aceita minúsculas, espaços e hífens; 0, 1 e 8 viram O, I e B."""
    s = "".join(ch for ch in str(code).upper() if not ch.isspace() and ch not in "-_.")
    s = s.translate(str.maketrans({"0": "O", "1": "I", "8": "B"}))
    if len(s) != 36 or any(ch not in RECOVERY_ALPHABET for ch in s):
        raise VaultError("A chave de recuperação tem 36 letras e números, em 9 grupos de 4.")
    raw = base64.b32decode(s[:32])
    if recovery_code(raw).replace("-", "")[32:] != s[32:]:
        raise VaultError("A chave de recuperação está com algum erro de digitação.")
    return raw


# --- Arquivo de chaves ------------------------------------------------------------------------------

def _keyfile_aad(vault_id: str, label: str, extra: dict) -> bytes:
    return json.dumps({"format": FORMAT, "version": VERSION, "vault_id": vault_id, "wrap": label, **extra},
                      sort_keys=True, separators=(",", ":")).encode("utf-8")


class Vault:
    """Um cofre (o arquivo de chaves de uma biblioteca). Trancado até unlock_*()."""

    def __init__(self, keyfile: Path, data: dict):
        self.keyfile = Path(keyfile)
        self._data = data
        self.vault_id: str = data["vault_id"]
        self._id_bytes = uuid.UUID(hex=self.vault_id).bytes
        self._master: bytearray | None = None
        self._lock = threading.RLock()
        self._subkeys: dict[str, bytes] = {}

    # --- criar e abrir ---
    @classmethod
    def create(cls, meta_dir: Path, password: str, *, master: bytes | None = None, recovery: bytes | None = None,
               salt: bytes | None = None, vault_id: str | None = None, params: dict | None = None) -> tuple["Vault", str]:
        """Cria o cofre e grava o arquivo de chaves. Devolve (cofre aberto, chave de recuperação para mostrar)."""
        params = dict(params or ARGON2)
        master = master or os.urandom(32)
        recovery = recovery or os.urandom(20)
        vault_id = vault_id or uuid.uuid4().hex
        data = {"format": FORMAT, "version": VERSION, "vault_id": vault_id,
                "created": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        v = cls(Path(meta_dir) / KEYFILE_NAME, data)
        v._master = bytearray(master)
        v._wrap_password(password, salt=salt, params=params)
        v._wrap_recovery(recovery)
        v._data["check"] = _b64(v._derive("controle")[:16])
        v._save()
        return v, recovery_code(recovery)

    @classmethod
    def load(cls, keyfile: Path) -> "Vault":
        try:
            raw = Path(keyfile).read_bytes()
        except OSError as exc:
            raise VaultError("Não foi possível ler o arquivo de chaves do cofre.") from exc
        if len(raw) > MAX_META:
            raise VaultDamaged()
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise VaultDamaged() from None
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            raise VaultDamaged()
        if data.get("version") != VERSION:
            raise VaultError("Este cofre foi criado por uma versão mais nova do Prumo. Atualize o Prumo.")
        try:
            uuid.UUID(hex=str(data.get("vault_id")))
        except ValueError:
            raise VaultDamaged() from None
        for k in ("password", "recovery"):
            if not isinstance(data.get(k), dict):
                raise VaultDamaged()
        return cls(Path(keyfile), data)

    @staticmethod
    def exists(meta_dir: Path) -> bool:
        return (Path(meta_dir) / KEYFILE_NAME).is_file()

    def _save(self) -> None:
        self.keyfile.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.keyfile.with_name(self.keyfile.name + ".part")
        tmp.write_text(json.dumps(self._data, ensure_ascii=False, indent=1, sort_keys=True), encoding="utf-8")
        os.replace(tmp, self.keyfile)

    def _wrap_password(self, password: str, salt: bytes | None = None, params: dict | None = None) -> None:
        params = dict(params or ARGON2)
        salt = salt or os.urandom(16)
        kek = argon2id(password, salt, params["memory_kib"], params["iterations"], params["lanes"])
        info = {"kdf": "argon2id", **params, "salt": _b64(salt)}
        nonce = os.urandom(12)
        ct = _aesgcm(kek).encrypt(nonce, bytes(self._master), _keyfile_aad(self.vault_id, "password", info))
        self._data["password"] = {**info, "nonce": _b64(nonce), "wrapped": _b64(ct)}

    def _wrap_recovery(self, raw: bytes) -> None:
        salt = os.urandom(16)
        kek = _hkdf(raw, salt, "cofre-prumo v1 recuperacao")
        nonce = os.urandom(12)
        info = {"kdf": "hkdf-sha256", "salt": _b64(salt)}
        ct = _aesgcm(kek).encrypt(nonce, bytes(self._master), _keyfile_aad(self.vault_id, "recovery", info))
        self._data["recovery"] = {**info, "nonce": _b64(nonce), "wrapped": _b64(ct)}

    # --- destrancar e trancar ---
    @property
    def unlocked(self) -> bool:
        return self._master is not None

    def _unwrap(self, kek: bytes, label: str, info: dict) -> bool:
        from cryptography.exceptions import InvalidTag
        entry = self._data[label]
        try:
            master = _aesgcm(kek).decrypt(_unb64(entry.get("nonce")), _unb64(entry.get("wrapped")),
                                          _keyfile_aad(self.vault_id, label, info))
        except InvalidTag:
            return False
        if len(master) != 32:
            raise VaultDamaged()
        with self._lock:
            self._set_master(master)
        return True

    def _set_master(self, master: bytes) -> None:
        self._zero()
        self._master = bytearray(master)

    def unlock_password(self, password: str) -> bool:
        e = self._data["password"]
        try:
            params = {k: int(e[k]) for k in ("memory_kib", "iterations", "lanes")}
        except (KeyError, TypeError, ValueError):
            raise VaultDamaged() from None
        if e.get("kdf") != "argon2id" or not (8 * 1024 <= params["memory_kib"] <= 4 * 1024 * 1024) \
                or not 1 <= params["iterations"] <= 64 or not 1 <= params["lanes"] <= 64:
            raise VaultDamaged()
        salt = _unb64(e.get("salt"))
        kek = argon2id(password, salt, **params)
        return self._unwrap(kek, "password", {"kdf": "argon2id", **params, "salt": _b64(salt)})

    def unlock_recovery(self, code: str) -> bool:
        raw = parse_recovery(code)
        e = self._data["recovery"]
        if e.get("kdf") != "hkdf-sha256":
            raise VaultDamaged()
        salt = _unb64(e.get("salt"))
        kek = _hkdf(raw, salt, "cofre-prumo v1 recuperacao")
        return self._unwrap(kek, "recovery", {"kdf": "hkdf-sha256", "salt": _b64(salt)})

    def unlock_with_master(self, master: bytes) -> bool:
        """Desbloqueio do aparelho (Windows Hello): a mestra já veio de outra cópia embrulhada; confere com a senha."""
        test = Vault(self.keyfile, self._data)
        test._master = bytearray(master)
        try:
            test._wrapping_check()
        except VaultError:
            return False
        finally:
            test._zero()
        with self._lock:
            self._set_master(master)
        return True

    def _wrapping_check(self) -> None:
        """Confere a mestra contra o arquivo de chaves (um valor de controle derivado dela)."""
        check = self._data.get("check")
        if check is None or not hmac.compare_digest(_unb64(check), self._derive("controle")[:16]):
            raise VaultError("chave errada")

    def lock(self) -> None:
        with self._lock:
            self._zero()

    def _zero(self) -> None:
        if self._master is not None:
            for i in range(len(self._master)):
                self._master[i] = 0
        self._master = None
        self._subkeys.clear()

    def _need(self) -> bytearray:
        m = self._master
        if m is None:
            raise VaultLocked()
        return m

    def _derive(self, purpose: str) -> bytes:
        k = self._subkeys.get(purpose)
        if k is None:
            k = _hkdf(self._need(), self._id_bytes, f"cofre-prumo v1 {purpose}")
            self._subkeys[purpose] = k
        return k

    # --- senha e recuperação (com o cofre aberto) ---
    def change_password(self, new_password: str) -> None:
        """Troca a senha: só reembrulha a chave-mestra. Nenhum PDF é reescrito."""
        with self._lock:
            self._need()
            self._wrap_password(new_password)
            self._save()

    def new_recovery(self) -> str:
        """Gera outra chave de recuperação (a anterior deixa de valer)."""
        with self._lock:
            self._need()
            raw = os.urandom(20)
            self._wrap_recovery(raw)
            self._save()
            return recovery_code(raw)

    def device_secret(self) -> bytes:
        """Cópia da mestra para embrulhar no aparelho (Windows Hello). Use e descarte."""
        return bytes(self._need())

    # --- arquivos .prumo ---
    def seal(self, data, meta: dict | None = None) -> bytes:
        """
        Conteúdo → arquivo .prumo inteiro (bytes). Chave de arquivo nova a cada chamada. Os metadados cifrados
        levam o SHA-256 do conteúdo (para achar arquivos repetidos sem decifrar a biblioteca inteira).
        """
        meta = dict(meta or {})
        if meta.get("kind") is None:
            meta["sha256"] = hashlib.sha256(data).hexdigest()
        file_key = os.urandom(32)
        file_id = os.urandom(16)
        head = _HEAD.pack(MAGIC, self._id_bytes, file_id, CHUNK, b"\0" * 12, b"\0" * 48, 0, b"\0" * 12)
        prefix = head[:44]
        wrap_nonce = os.urandom(12)
        wrapped = _aesgcm(self._derive("arquivos")).encrypt(wrap_nonce, file_key, prefix)
        meta_json = json.dumps(meta, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        meta_nonce = os.urandom(12)
        head = _HEAD.pack(MAGIC, self._id_bytes, file_id, CHUNK, wrap_nonce, wrapped,
                          len(meta_json) + TAG, meta_nonce)
        aes = _aesgcm(file_key)
        meta_ct = aes.encrypt(meta_nonce, meta_json, head)
        out = [head, meta_ct]
        view = memoryview(data)
        n = max(1, -(-len(view) // CHUNK))
        for i in range(n):
            last = i == n - 1
            out.append(aes.encrypt(_chunk_nonce(i, last), bytes(view[i * CHUNK:(i + 1) * CHUNK]), file_id))
        return b"".join(out)

    def open(self, blob, want_meta: bool = False):
        """Arquivo .prumo (bytes) → conteúdo; com want_meta, (conteúdo, metadados). Recusa qualquer alteração."""
        from cryptography.exceptions import InvalidTag
        blob = memoryview(blob)
        if len(blob) < HEAD_SIZE or bytes(blob[:8]) != MAGIC:
            raise VaultDamaged("Este arquivo não é do cofre do Prumo.")
        magic, vid, file_id, chunk, wrap_nonce, wrapped, meta_len, meta_nonce = _HEAD.unpack(bytes(blob[:HEAD_SIZE]))
        if vid != self._id_bytes:
            raise WrongVault()
        if chunk != CHUNK or not TAG <= meta_len <= MAX_META or HEAD_SIZE + meta_len > len(blob):
            raise VaultDamaged()
        try:
            file_key = _aesgcm(self._derive("arquivos")).decrypt(wrap_nonce, wrapped, bytes(blob[:44]))
            aes = _aesgcm(file_key)
            meta_raw = aes.decrypt(meta_nonce, bytes(blob[HEAD_SIZE:HEAD_SIZE + meta_len]), bytes(blob[:HEAD_SIZE]))
            body = blob[HEAD_SIZE + meta_len:]
            n = max(1, -(-len(body) // (CHUNK + TAG)))
            parts = []
            for i in range(n):
                piece = body[i * (CHUNK + TAG):(i + 1) * (CHUNK + TAG)]
                if len(piece) < TAG:
                    raise VaultDamaged()
                parts.append(aes.decrypt(_chunk_nonce(i, i == n - 1), bytes(piece), file_id))
        except InvalidTag:
            raise VaultDamaged() from None
        data = b"".join(parts)
        if not want_meta:
            return data
        try:
            meta = json.loads(meta_raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise VaultDamaged() from None
        return data, meta if isinstance(meta, dict) else {}

    def meta_of(self, head) -> dict:
        """Só os metadados de um .prumo (bastam o cabeçalho e o bloco de metadados; o conteúdo não é decifrado)."""
        from cryptography.exceptions import InvalidTag
        head = bytes(head)
        if len(head) < HEAD_SIZE or head[:8] != MAGIC:
            raise VaultDamaged()
        _m, vid, _fid, chunk, wrap_nonce, wrapped, meta_len, meta_nonce = _HEAD.unpack(head[:HEAD_SIZE])
        if vid != self._id_bytes:
            raise WrongVault()
        if not TAG <= meta_len <= MAX_META or len(head) < HEAD_SIZE + meta_len:
            raise VaultDamaged()
        try:
            file_key = _aesgcm(self._derive("arquivos")).decrypt(wrap_nonce, wrapped, head[:44])
            raw = _aesgcm(file_key).decrypt(meta_nonce, head[HEAD_SIZE:HEAD_SIZE + meta_len], head[:HEAD_SIZE])
            meta = json.loads(raw.decode("utf-8"))
        except (InvalidTag, UnicodeDecodeError, ValueError):
            raise VaultDamaged() from None
        return meta if isinstance(meta, dict) else {}

    # --- dados locais (miniaturas, texto): AES-256-GCM com chave derivada por finalidade ---
    def seal_local(self, data: bytes, purpose: str) -> bytes:
        nonce = os.urandom(12)
        return b"PRL1" + nonce + _aesgcm(self._derive("local " + purpose)).encrypt(nonce, bytes(data),
                                                                                  purpose.encode("utf-8"))

    def open_local(self, blob: bytes, purpose: str) -> bytes:
        from cryptography.exceptions import InvalidTag
        if len(blob) < 4 + 12 + TAG or blob[:4] != b"PRL1":
            raise VaultDamaged()
        try:
            return _aesgcm(self._derive("local " + purpose)).decrypt(bytes(blob[4:16]), bytes(blob[16:]),
                                                                     purpose.encode("utf-8"))
        except InvalidTag:
            raise VaultDamaged() from None


def _chunk_nonce(index: int, last: bool) -> bytes:
    return struct.pack(">Q", index) + b"\0\0\0" + (b"\x01" if last else b"\x00")


def is_sealed(data_or_path) -> bool:
    """O conteúdo (ou o arquivo) é um .prumo do cofre?"""
    if isinstance(data_or_path, (bytes, bytearray, memoryview)):
        return bytes(data_or_path[:8]) == MAGIC
    try:
        with open(data_or_path, "rb") as f:
            return f.read(8) == MAGIC
    except OSError:
        return False


# --- O cofre aberto neste processo ---------------------------------------------------------------------

_current: Vault | None = None


def current() -> Vault | None:
    return _current


def set_current(v: Vault | None) -> None:
    global _current
    if _current is not None and _current is not v:
        _current.lock()
    _current = v


def require() -> Vault:
    v = _current
    if v is None or not v.unlocked:
        raise VaultLocked()
    return v


# --- Leitura e gravação de documentos (os pontos por onde passa todo PDF da biblioteca) -----------------

def read_doc(path) -> bytes:
    """Bytes do PDF: arquivo .prumo é decifrado na memória (nada em texto claro no disco)."""
    data = Path(path).read_bytes()
    if data[:8] == MAGIC:
        return require().open(data)
    return data


def write_doc(dest, data, meta: dict | None = None) -> None:
    """Grava o PDF; destino .prumo é cifrado. Grava num arquivo ao lado e troca no fim."""
    dest = Path(dest)
    if dest.suffix.lower() == EXT:
        v = require()
        if meta is None:
            meta = _previous_meta(v, dest) or {"name": dest.stem + ".pdf"}
            meta["modified"] = int(time.time())
        payload = v.seal(data, meta)
    else:
        payload = data
    tmp = dest.with_name(dest.name + ".part")
    with open(tmp, "wb") as f:
        f.write(payload)
    os.replace(tmp, dest)


def content_sha256(path) -> str | None:
    """SHA-256 do conteúdo de um .prumo, lido dos metadados cifrados (sem decifrar o conteúdo)."""
    v = require()
    meta = _previous_meta(v, Path(path))
    value = (meta or {}).get("sha256")
    return value if isinstance(value, str) else None


def _previous_meta(v: Vault, path: Path) -> dict | None:
    """Metadados do arquivo que vai ser substituído (nome original, origem), para continuarem na versão nova."""
    try:
        with open(path, "rb") as f:
            head = f.read(HEAD_SIZE)
            if len(head) < HEAD_SIZE or head[:8] != MAGIC:
                return None
            meta_len = _HEAD.unpack(head)[6]
            if not TAG <= meta_len <= MAX_META:
                return None
            head += f.read(meta_len)
        return v.meta_of(head)
    except (OSError, VaultError):
        return None
