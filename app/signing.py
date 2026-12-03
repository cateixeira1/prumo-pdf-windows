"""
Assinatura digital de PDF (PAdES), sem interface.

Certificados aceitos:
- A1 em arquivo (.pfx ou .p12): desde a 1.15, o Prumo entrega a chave ao Windows marcada como não exportável
  (no chip TPM, quando há) e não guarda o arquivo (ver wincert.py). Com proteção forte, o Windows pede a senha
  da chave a cada assinatura. Certificados guardados como arquivo nas versões anteriores ("A1 salvo no Prumo")
  continuam funcionando e passam para o Windows na próxima assinatura (migrate_file_cert).
- Certificados do Windows: A1 instalado no Windows e A3 em token ou cartão (com o programa do
  token instalado, o certificado aparece em "Certificados – Usuário Atual > Pessoal"). A chave não
  sai do token: o Windows (e o programa do token, que pede o PIN) faz a assinatura.

Formato: PAdES (SubFilter ETSI.CAdES.detached), o mesmo que o Adobe Acrobat gera e que o Adobe
Reader e outros leitores reconhecem. A primeira assinatura é de certificação (DocMDP, "só
preenchimento de formulários e novas assinaturas"); as seguintes travam o próprio campo (FieldMDP).
O verificador do ITI (validar.iti.gov.br) exige DocMDP ou FieldMDP: sem eles, o resultado é
"indeterminado".

Depois de assinado, o PDF não pode mais ser alterado: qualquer mudança no arquivo invalida a
assinatura. Por isso o Prumo assina uma cópia ("Nome - assinado.pdf"), e o original continua
editável. Um PDF já assinado recebe as novas assinaturas no próprio arquivo, sem mudar o resto.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from isolation import isolated

from pdfops import UserError

SUFFIX = " - assinado"
POSITIONS = {
    "bottom_left": "Embaixo, à esquerda",
    "bottom_right": "Embaixo, à direita",
    "top_right": "Em cima, à direita",
}
PAGES = {"last": "Última página", "first": "Primeira página"}
# Nível de proteção da assinatura de certificação (DocMDP, "P" na norma ISO 32000): o que ainda pode entrar
# no PDF depois da primeira assinatura sem que ela deixe de valer.
LEVELS = {
    1: ("Nível 1: nenhuma mudança",
        "Depois de assinado, nada pode ser mudado e ninguém mais pode assinar: qualquer mudança invalida a "
        "assinatura. Serve para documento com um só signatário."),
    2: ("Nível 2: novas assinaturas e preenchimento de campos",
        "Outras pessoas ainda podem assinar e preencher campos de formulário sem invalidar a sua assinatura. "
        "Texto, páginas e anotações continuam travados. É o padrão do Prumo e o mais usado em contratos."),
    3: ("Nível 3: assinaturas, campos e comentários",
        "Além do nível 2, permite comentários e anotações (como destaques) feitos por outros leitores, sem "
        "invalidar a assinatura. O texto e as páginas continuam travados."),
}
DEFAULT_LEVEL = 2
STAMP_W, STAMP_H = 230, 62
STAMP_PAD_X, STAMP_PAD_Y = 6, 4          # margem interna do carimbo (pontos)
STAMP_TITLE = "Assinado digitalmente por"
STAMP_SAMPLE_DATE = "em 30/12/2026 23:59:59"
# Data do carimbo em cada idioma (strftime, que é o que o pyHanko usa)
_STAMP_DATE = {"pt": "%d/%m/%Y %H:%M:%S", "es": "%d/%m/%Y %H:%M:%S", "fr": "%d/%m/%Y %H:%M:%S",
               "en": "%Y-%m-%d %H:%M:%S", "de": "%d.%m.%Y %H:%M:%S", "nb": "%d.%m.%Y %H:%M:%S",
               "da": "%d.%m.%Y %H:%M:%S", "fi": "%d.%m.%Y %H:%M:%S", "sv": "%Y-%m-%d %H:%M:%S"}


def _stamp_texts() -> tuple[str, str, str]:
    """(título, modelo da data com {}, formato strftime) no idioma dos textos gravados no PDF."""
    import i18n
    lang = i18n.doc_language()
    return (i18n.tr_in(lang, STAMP_TITLE), i18n.tr_in(lang, "em {}"),
            _STAMP_DATE.get(lang, "%Y-%m-%d %H:%M:%S"))


# --- certificados ----------------------------------------------------------------------

@dataclass
class CertInfo:
    id: str                  # "file:<sha1>" ou "win:<impressão digital>"
    kind: str                # "file" (A1 salvo no Prumo) ou "windows" (A1 instalado ou A3)
    name: str                # nome do titular (sem o CPF/CNPJ que a ICP-Brasil põe no fim)
    subject: str
    issuer: str
    not_before: datetime
    not_after: datetime
    doc: str = ""            # CPF ou CNPJ, quando o certificado traz
    path: Path | None = None
    thumbprint: str = ""
    der: bytes = b""
    chain: list[bytes] = field(default_factory=list)
    store: str = ""          # "prumo": A1 que o Prumo guardou no Windows (chave não exportável)
    provider: str = ""       # provedor de chaves do Windows (TPM ou software)
    key_name: str = ""
    hardware: bool = False   # chave no chip TPM
    protected: bool = False  # o Windows pede a senha da chave a cada uso

    @property
    def expired(self) -> bool:
        return datetime.now(timezone.utc) > self.not_after

    @property
    def label(self) -> str:
        import i18n
        return i18n.raw(f"{self.name} · {i18n.tr(self.kind_label)} · "
                        + i18n.trf("válido até {}", i18n.fmt_date(self.not_after)))

    @property
    def kind_label(self) -> str:
        if self.kind == "file":
            return "A1 salvo no Prumo"
        if self.store == "prumo":
            return "A1 no Windows, no chip TPM" if self.hardware else "A1 no Windows"
        return "Windows (A1 instalado ou A3)"


def cert_dir() -> Path:
    import hardening
    custom = hardening.test_env("PRUMO_CERT_DIR")
    if custom:
        return Path(custom)
    from library import local_data_dir
    return local_data_dir() / "Certificados"


def _name_of(cert) -> tuple[str, str]:
    """(nome, CPF/CNPJ) a partir do CN: na ICP-Brasil, "NOME DA PESSOA:12345678900"."""
    from cryptography.x509.oid import NameOID
    cn = ""
    for a in cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME):
        cn = str(a.value)
    if not cn:
        cn = cert.subject.rfc4514_string()
    m = re.match(r"^(.*?):(\d{11}|\d{14})$", cn.strip())
    return (m.group(1).strip(), m.group(2)) if m else (cn.strip(), "")


def _info_from_der(der: bytes, kind: str, chain: list[bytes] | None = None, **kw) -> CertInfo:
    from cryptography import x509
    cert = x509.load_der_x509_certificate(der)
    name, doc = _name_of(cert)
    return CertInfo(
        id=kw.pop("id"), kind=kind, name=name, doc=doc,
        subject=cert.subject.rfc4514_string(), issuer=cert.issuer.rfc4514_string(),
        not_before=cert.not_valid_before_utc, not_after=cert.not_valid_after_utc,
        der=der, chain=list(chain or []), **kw)


def _usable_for_signing(der: bytes) -> bool:
    """Certificado com uso de chave para assinatura (ou sem restrição declarada)."""
    from cryptography import x509
    cert = x509.load_der_x509_certificate(der)
    try:
        ku = cert.extensions.get_extension_for_class(x509.KeyUsage).value
        return bool(ku.digital_signature or ku.content_commitment)
    except x509.ExtensionNotFound:
        return True


def _load_pfx(data: bytes, password: str):
    """(chave, certificado, outros certificados) de um .pfx; erro claro se a senha não confere."""
    from cryptography.hazmat.primitives.serialization import pkcs12
    try:
        key, cert, others = pkcs12.load_key_and_certificates(data, password.encode("utf-8") if password else None)
    except ValueError:
        raise UserError("Senha do certificado incorreta (ou o arquivo não é um certificado .pfx/.p12).") from None
    if key is None or cert is None:
        raise UserError("O arquivo não tem a chave do certificado. Use o arquivo .pfx/.p12 do certificado A1.")
    return key, cert, list(others or [])


def store_mode() -> str:
    """
    "windows": o A1 vai para o Windows com a chave não exportável (padrão no Windows).
    "file": cópia do .pfx na pasta do Prumo (outros sistemas, testes e demonstração: PRUMO_A1_STORE=file).
    Na versão instalada, PRUMO_A1_STORE não é lida do ambiente (hardening.test_env).
    """
    import hardening
    import wincert
    mode = hardening.test_env("PRUMO_A1_STORE") or "windows"
    return "windows" if mode == "windows" and wincert.available() else "file"


def import_a1(src: str | Path, password: str, hwnd: int | None = None) -> CertInfo:
    """Confere a senha e guarda o certificado A1 para assinar depois (no Windows, sem guardar o arquivo)."""
    if store_mode() == "windows":
        return import_a1_windows(Path(src).read_bytes(), password, hwnd)
    return import_a1_file(src, password)


def _windows_dir() -> Path:
    return cert_dir() / "Windows"


def import_a1_windows(data: bytes, password: str, hwnd: int | None = None) -> CertInfo:
    """
    Entrega a chave ao Windows (não exportável; TPM quando há; senha da chave a cada uso, se der) e guarda só
    a parte pública (certificado e cadeia) na pasta do Prumo, para montar a assinatura.
    """
    import wincert
    from cryptography.hazmat.primitives.serialization import Encoding
    import i18n
    _key, cert, others = _load_pfx(data, password)
    der = cert.public_bytes(Encoding.DER)
    if not _usable_for_signing(der):
        raise UserError("Este certificado não serve para assinatura digital.")
    thumb = hashlib.sha1(der).hexdigest().upper()
    for known in prumo_certificates():
        if known.thumbprint == thumb and wincert.key_state(known.provider, known.key_name) is not None:
            return known                                 # já está no Windows
    name, _doc = _name_of(cert)
    import hardening
    protect = hardening.test_env("PRUMO_CERT_NO_UI") != "1"
    try:
        imp = wincert.import_pfx(data, password, protect=protect, hwnd=hwnd,
                                 use_tpm=hardening.test_env("PRUMO_CERT_NO_TPM") != "1",
                                 title=i18n.tr("Prumo PDF: senha do certificado"),
                                 description=i18n.trf("Senha para assinar com o certificado de {}", i18n.raw(name)))
    except wincert.WinCertError as exc:
        if exc.code in wincert.CANCELLED:
            raise UserError("Você cancelou a janela do Windows. O certificado não foi adicionado.") from None
        raise UserError(i18n.trf("O Windows não aceitou guardar o certificado: {}", str(exc)[:300])) from None
    chain = [o.public_bytes(Encoding.DER) for o in others]
    d = _windows_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{thumb}.json").write_text(json.dumps({
        "der": base64.b64encode(der).decode(), "chain": [base64.b64encode(c).decode() for c in chain],
        "provider": imp.provider, "key": imp.key_name, "hardware": imp.hardware, "protected": imp.protected,
        "attempts": imp.attempts}, ensure_ascii=False), encoding="utf-8")
    return _info_from_der(der, "windows", chain, id=f"win:{thumb}", thumbprint=thumb, store="prumo",
                          provider=imp.provider, key_name=imp.key_name, hardware=imp.hardware,
                          protected=imp.protected)


def prumo_certificates() -> list[CertInfo]:
    """A1 que o Prumo guardou no Windows (só a parte pública fica na pasta do Prumo)."""
    out = []
    d = _windows_dir()
    if not d.exists():
        return out
    for meta in sorted(d.glob("*.json")):
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            der = base64.b64decode(data["der"])
            chain = [base64.b64decode(c) for c in data.get("chain", [])]
            out.append(_info_from_der(der, "windows", chain, id=f"win:{meta.stem}", thumbprint=meta.stem,
                                      store="prumo", provider=data.get("provider", ""), key_name=data.get("key", ""),
                                      hardware=bool(data.get("hardware")), protected=bool(data.get("protected"))))
        except (OSError, ValueError, KeyError):
            continue
    return out


def migrate_file_cert(info: CertInfo, password: str, hwnd: int | None = None) -> CertInfo:
    """
    A1 guardado como arquivo (versões até a 1.14): leva para o Windows com a senha que o usuário acabou de
    digitar e apaga a cópia do arquivo. Se não der, o arquivo continua como estava.
    """
    if info.kind != "file" or info.path is None or store_mode() != "windows":
        return info
    new = import_a1_windows(info.path.read_bytes(), password, hwnd)
    remove_certificate(info)
    return new


def import_a1_file(src: str | Path, password: str) -> CertInfo:
    """Guarda uma cópia do arquivo .pfx (fora do Windows, testes e demonstração)."""
    from cryptography.hazmat.primitives.serialization import Encoding
    data = Path(src).read_bytes()
    _key, cert, others = _load_pfx(data, password)
    der = cert.public_bytes(Encoding.DER)
    if not _usable_for_signing(der):
        raise UserError("Este certificado não serve para assinatura digital.")
    key = hashlib.sha1(der).hexdigest()
    d = cert_dir()
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{key}.pfx").write_bytes(data)
    info = _info_from_der(der, "file", [o.public_bytes(Encoding.DER) for o in others], id=f"file:{key}",
                          path=d / f"{key}.pfx")
    (d / f"{key}.json").write_text(json.dumps({"der": base64.b64encode(der).decode(),
                                               "chain": [base64.b64encode(c).decode() for c in info.chain]}),
                                   encoding="utf-8")
    return info


def saved_certificates() -> list[CertInfo]:
    out = []
    d = cert_dir()
    if not d.exists():
        return out
    for meta in sorted(d.glob("*.json")):
        pfx = meta.with_suffix(".pfx")
        if not pfx.exists():
            continue
        try:
            data = json.loads(meta.read_text(encoding="utf-8"))
            der = base64.b64decode(data["der"])
            chain = [base64.b64decode(c) for c in data.get("chain", [])]
            out.append(_info_from_der(der, "file", chain, id=f"file:{meta.stem}", path=pfx))
        except (OSError, ValueError, KeyError):
            continue
    return out


def remove_certificate(info: CertInfo) -> None:
    if info.store == "prumo":
        import wincert
        wincert.remove(info.thumbprint, info.provider, info.key_name)
        (_windows_dir() / f"{info.thumbprint}.json").unlink(missing_ok=True)
        return
    if info.kind != "file" or info.path is None:
        raise UserError("Certificados do Windows são removidos pelo Windows (certmgr.msc) ou pelo programa do token.")
    _wipe(info.path)
    info.path.with_suffix(".json").unlink(missing_ok=True)


def _wipe(path: Path) -> None:
    """Sobrescreve com zeros antes de apagar (num SSD isso não garante que os dados antigos sumam do disco)."""
    try:
        n = path.stat().st_size
        with open(path, "r+b") as f:
            f.write(b"\0" * n)
            f.flush()
            os.fsync(f.fileno())
    except OSError:
        pass
    path.unlink(missing_ok=True)


# --- certificados do Windows (A1 instalado e A3) ------------------------------------------

_PS_LIST = r"""
$ErrorActionPreference = 'Stop'
$out = @()
foreach ($c in Get-ChildItem Cert:\CurrentUser\My) {
  if (-not $c.HasPrivateKey) { continue }
  $chain = New-Object System.Security.Cryptography.X509Certificates.X509Chain
  $chain.ChainPolicy.RevocationMode = 'NoCheck'
  [void]$chain.Build($c)
  $certs = @()
  foreach ($el in $chain.ChainElements) { if ($el.Certificate.Thumbprint -ne $c.Thumbprint) { $certs += [Convert]::ToBase64String($el.Certificate.RawData) } }
  $out += [pscustomobject]@{ thumb = $c.Thumbprint; der = [Convert]::ToBase64String($c.RawData); chain = $certs }
}
ConvertTo-Json -InputObject @($out) -Depth 4 -Compress
"""

_PS_SIGN = r"""
$ErrorActionPreference = 'Stop'
$data = [Convert]::FromBase64String([Console]::In.ReadToEnd().Trim())
$c = Get-Item ('Cert:\CurrentUser\My\' + $env:PRUMO_THUMB)
$h = [System.Security.Cryptography.HashAlgorithmName]::SHA256
$rsa = [System.Security.Cryptography.X509Certificates.RSACertificateExtensions]::GetRSAPrivateKey($c)
if ($rsa -ne $null) {
  $sig = $rsa.SignData($data, $h, [System.Security.Cryptography.RSASignaturePadding]::Pkcs1)
  Write-Output ('RSA ' + [Convert]::ToBase64String($sig))
} else {
  $ec = [System.Security.Cryptography.X509Certificates.ECDsaCertificateExtensions]::GetECDsaPrivateKey($c)
  $sig = $ec.SignData($data, $h)
  Write-Output ('EC ' + [Convert]::ToBase64String($sig))
}
"""


def _powershell(script: str, stdin: str = "", env: dict | None = None, timeout: int = 180) -> str:
    if sys.platform != "win32":
        raise UserError("Os certificados do Windows só existem no Windows.")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    e = dict(os.environ)
    e.update(env or {})
    try:
        import winsys
        r = subprocess.run([winsys.powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                            "-Command", script], input=stdin, capture_output=True, text=True, timeout=timeout,
                           creationflags=flags, env=e)
    except subprocess.TimeoutExpired:
        raise UserError("O Windows demorou demais para responder (o token está conectado?).") from None
    if r.returncode != 0:
        msg = (r.stderr or r.stdout or "").strip().splitlines()
        detail = next((m for m in msg if m.strip()), "erro desconhecido")
        raise UserError(f"O Windows não conseguiu usar o certificado: {detail[:300]}")
    return r.stdout


def windows_certificates() -> list[CertInfo]:
    """Certificados com chave privada em "Pessoal" (A1 instalado no Windows e A3 em token/cartão)."""
    if sys.platform != "win32":
        return []
    raw = _powershell(_PS_LIST).strip()
    if not raw:
        return []
    try:
        items = json.loads(raw)
    except ValueError:
        return []
    if isinstance(items, dict):
        items = [items]
    out = []
    for it in items or []:
        try:
            der = base64.b64decode(it["der"])
            if not _usable_for_signing(der):
                continue
            chain = [base64.b64decode(c) for c in (it.get("chain") or [])]
            out.append(_info_from_der(der, "windows", chain, id=f"win:{it['thumb']}", thumbprint=it["thumb"]))
        except (KeyError, ValueError):
            continue
    return out


def all_certificates() -> list[CertInfo]:
    ours = prumo_certificates()
    found = saved_certificates() + ours
    try:
        mine = {c.thumbprint.upper() for c in ours}
        found += [c for c in windows_certificates() if c.thumbprint.upper() not in mine]
    except UserError:
        pass
    # o mesmo certificado salvo no Prumo e instalado no Windows aparece uma vez (o do Windows)
    seen = {hashlib.sha1(c.der).hexdigest() for c in found if c.kind == "windows"}
    return [c for c in found if c.kind == "windows" or c.id.split(":", 1)[1] not in seen]


def _p1363_to_der(sig: bytes) -> bytes:
    from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
    n = len(sig) // 2
    return encode_dss_signature(int.from_bytes(sig[:n], "big"), int.from_bytes(sig[n:], "big"))


def windows_sign_raw(thumbprint: str, data: bytes) -> tuple[str, bytes]:
    out = _powershell(_PS_SIGN, base64.b64encode(data).decode(), {"PRUMO_THUMB": thumbprint}).strip()
    line = out.splitlines()[-1] if out else ""
    kind, _, b64 = line.partition(" ")
    if kind not in ("RSA", "EC") or not b64:
        raise UserError("O Windows não devolveu a assinatura.")
    sig = base64.b64decode(b64)
    return kind, (_p1363_to_der(sig) if kind == "EC" else sig)


# --- assinantes do pyHanko ------------------------------------------------------------------

def _asn1(der: bytes):
    from asn1crypto import x509 as ax
    return ax.Certificate.load(der)


def _key_algo(der: bytes) -> tuple[str, int]:
    """("rsa" ou "ecdsa", tamanho da assinatura em bytes)."""
    from cryptography import x509
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    pub = x509.load_der_x509_certificate(der).public_key()
    if isinstance(pub, rsa.RSAPublicKey):
        return "rsa", (pub.key_size + 7) // 8
    if isinstance(pub, ec.EllipticCurvePublicKey):
        return "ecdsa", 2 * ((pub.curve.key_size + 7) // 8) + 9
    raise UserError("Tipo de chave do certificado não suportado (use RSA ou ECDSA).")


def file_signer(info: CertInfo, password: str):
    from asn1crypto import keys
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat
    from pyhanko.sign.signers import SimpleSigner
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    if info.path is None or not info.path.exists():
        raise UserError("O arquivo do certificado não foi encontrado. Adicione o certificado de novo nos Ajustes.")
    key, cert, others = _load_pfx(info.path.read_bytes(), password)
    der = cert.public_bytes(Encoding.DER)
    pkey = keys.PrivateKeyInfo.load(key.private_bytes(Encoding.DER, PrivateFormat.PKCS8, NoEncryption()))
    chain = [_asn1(o.public_bytes(Encoding.DER)) for o in others] + [_asn1(c) for c in info.chain]
    return SimpleSigner(signing_cert=_asn1(der), signing_key=pkey,
                        cert_registry=SimpleCertificateStore.from_certs(chain))


def windows_signer(info: CertInfo, hwnd: int | None = None):
    from asn1crypto import algos
    from pyhanko.sign.signers.pdf_cms import Signer
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    algo, size = _key_algo(info.der)
    if info.store == "prumo":
        return _prumo_signer(info, algo, size, hwnd)

    class _WindowsSigner(Signer):
        async def async_sign_raw(self, data, digest_algorithm, dry_run=False):
            if dry_run:
                return bytes(size)
            if digest_algorithm.lower() != "sha256":
                raise UserError("Resumo criptográfico não suportado.")
            _kind, sig = windows_sign_raw(info.thumbprint, data)
            return sig

    mech = algos.SignedDigestAlgorithm({"algorithm": "sha256_rsa" if algo == "rsa" else "sha256_ecdsa"})
    return _WindowsSigner(signing_cert=_asn1(info.der), signature_mechanism=mech,
                          cert_registry=SimpleCertificateStore.from_certs([_asn1(c) for c in info.chain]))


def _prumo_signer(info: CertInfo, algo: str, size: int, hwnd: int | None):
    """A1 guardado pelo Prumo no Windows: assina aqui mesmo (NCryptSignHash); a chave não sai do Windows."""
    from asn1crypto import algos
    from pyhanko.sign.signers.pdf_cms import Signer
    from pyhanko_certvalidator.registry import SimpleCertificateStore

    import wincert

    class _PrumoWindowsSigner(Signer):
        async def async_sign_raw(self, data, digest_algorithm, dry_run=False):
            if dry_run:
                return bytes(size)
            if digest_algorithm.lower() != "sha256":
                raise UserError("Resumo criptográfico não suportado.")
            digest = hashlib.sha256(data).digest()
            try:
                sig = wincert.sign_digest(info.provider, info.key_name, digest, algo == "rsa", hwnd)
            except wincert.WinCertError as exc:
                if exc.code in wincert.CANCELLED:
                    raise UserError("Assinatura cancelada na janela do Windows.") from None
                if exc.code == wincert.NTE_BAD_KEYSET:
                    raise UserError("A chave deste certificado não está mais no Windows. Remova o certificado "
                                    "nos Ajustes e adicione de novo pelo arquivo .pfx.") from None
                import i18n
                raise UserError(i18n.trf("O Windows não conseguiu usar o certificado: {}", str(exc)[:300])) from None
            return sig if algo == "rsa" else _p1363_to_der(sig)

    mech = algos.SignedDigestAlgorithm({"algorithm": "sha256_rsa" if algo == "rsa" else "sha256_ecdsa"})
    return _PrumoWindowsSigner(signing_cert=_asn1(info.der), signature_mechanism=mech,
                               cert_registry=SimpleCertificateStore.from_certs([_asn1(c) for c in info.chain]))


# --- PDF ---------------------------------------------------------------------------------

def _fields(pdf):
    acro = pdf.Root.get("/AcroForm")
    if acro is None:
        return []
    out, stack = [], list(acro.get("/Fields", []) or [])
    while stack:
        f = stack.pop()
        try:
            out.append(f)
            stack.extend(f.get("/Kids", []) or [])
        except Exception:  # noqa: BLE001
            continue
    return out


@isolated(inputs=("path",), worker="view")
def signature_count(path) -> int:
    """Quantas assinaturas digitais o PDF tem (0 se não tem, ou se não abre sem senha)."""
    import pikepdf
    try:
        with pikepdf.open(str(path)) as pdf:
            return sum(1 for f in _fields(pdf) if f.get("/FT") == "/Sig" and "/V" in f)
    except Exception:  # noqa: BLE001
        return 0


@isolated(inputs=("path",), worker="view")
def signature_field_count(path) -> int:
    """Quantos campos de assinatura o PDF tem, assinados ou vazios."""
    import pikepdf
    try:
        with pikepdf.open(str(path)) as pdf:
            return sum(1 for f in _fields(pdf) if f.get("/FT") == "/Sig")
    except Exception:  # noqa: BLE001
        return 0


def level_for(path, preferred: int = DEFAULT_LEVEL) -> tuple[int, str]:
    """
    (nível a oferecer, motivo): PDF já assinado → o da primeira assinatura (não muda mais); PDF com mais
    de um campo de assinatura → 2, para os outros ainda poderem assinar; senão, o padrão do usuário.
    """
    existing = docmdp_level(path)
    if signature_count(path) > 0:
        return (existing or 0), "signed"
    if signature_field_count(path) > 1:
        return 2, "fields"
    return (preferred if preferred in LEVELS else DEFAULT_LEVEL), "default"


@isolated(inputs=("path",), worker="view")
def docmdp_level(path) -> int | None:
    """Permissão da assinatura de certificação (1: nenhuma mudança; 2: formulários e assinaturas; 3: também anotações)."""
    import pikepdf
    try:
        with pikepdf.open(str(path)) as pdf:
            perms = pdf.Root.get("/Perms")
            ref = perms.get("/DocMDP") if perms is not None else None
            if ref is None:
                return None
            for r in ref.get("/Reference", []) or []:
                if r.get("/TransformMethod") == "/DocMDP":
                    return int(r.get("/TransformParams", {}).get("/P", 2))
            return 2
    except Exception:  # noqa: BLE001
        return None


_METRICS = None


def _text_width(text: str, size: float) -> float:
    """Largura real do texto em Helvetica (a do pyHanko é uma estimativa e subestima letras maiúsculas)."""
    global _METRICS
    try:
        if _METRICS is None:
            from fpdf import FPDF
            f = FPDF(unit="pt")
            f.set_font("Helvetica", size=100)
            _METRICS = f
        return _METRICS.get_string_width(text) * size / 100.0
    except Exception:  # noqa: BLE001  (letra fora do Latin-1, ou fpdf2 ausente: estimativa por excesso)
        return len(text) * 0.72 * size


def _wrap_words(text: str, size: float, width: float) -> list[str]:
    lines: list[str] = []
    cur = ""
    for word in text.split():
        trial = f"{cur} {word}".strip()
        if cur and _text_width(trial, size) > width:
            lines.append(cur)
            cur = word
        else:
            cur = trial
    if cur:
        lines.append(cur)
    return lines


def _shorten(text: str, size: float, width: float) -> str:
    if _text_width(text, size) <= width:
        return text
    while text and _text_width(text + "...", size) > width:
        text = text[:-1]
    return text.rstrip() + "..."


def stamp_layout(name: str) -> tuple[int, int, list[str]]:
    """
    (corpo da letra, entrelinha, linhas) do carimbo: “Assinado digitalmente por”, o nome (em até duas linhas) e
    a data. Nome longo e em maiúsculas (comum na ICP-Brasil) reduz a letra até caber, sem cortar nem comprimir.
    O pyHanko só aceita medidas inteiras aqui, por isso os corpos 8, 7 e 6.
    """
    name = (name or "").strip().encode("cp1252", errors="replace").decode("cp1252")
    title, when, fmt = _stamp_texts()
    import time as _t
    sample = when.replace("{}", _t.strftime(fmt, (2026, 12, 30, 23, 59, 59, 0, 364, 0)))
    inner_w = STAMP_W - 2 * STAMP_PAD_X
    inner_h = STAMP_H - 2 * STAMP_PAD_Y
    for size, lead in ((8, 10), (7, 9), (6, 8)):
        lines = [title] + _wrap_words(name, size, inner_w) + [sample]
        if len(lines) * lead <= inner_h and all(_text_width(x, size) <= inner_w for x in lines):
            return size, lead, lines
    size, lead = 6, 8
    body = _wrap_words(name, size, inner_w)
    room = max(1, inner_h // lead - 2)
    if len(body) > room:
        body = body[:room]
        body[-1] = _shorten(body[-1] + " ...", size, inner_w)
    return size, lead, [title] + [_shorten(x, size, inner_w) for x in body] + [sample]


def _stamp_box(path, page_choice: str, position: str, index: int) -> tuple[int, tuple[int, int, int, int]]:
    """(página, caixa no espaço do PDF) para o carimbo número `index` (0 = primeiro)."""
    import pikepdf

    import io

    import pdfops
    with pikepdf.open(io.BytesIO(path) if isinstance(path, (bytes, bytearray)) else str(path)) as pdf:
        n = len(pdf.pages)
        p = n - 1 if page_choice == "last" else 0
        page = pdf.pages[p].obj
        crop = pdfops._box(page, "/CropBox")
        rot = pdfops._rotation(page)
    x0, y0, x1, y1 = crop
    w, h = (x1 - x0, y1 - y0) if rot in (0, 180) else (y1 - y0, x1 - x0)
    step = index * (STAMP_H + 6)
    if position == "bottom_right":
        dx, dy = w - 36 - STAMP_W, h - 28 - STAMP_H - step
    elif position == "top_right":
        dx, dy = w - 36 - STAMP_W, 28 + step
    else:
        dx, dy = 36, h - 28 - STAMP_H - step
    corners = [pdfops._display_to_user(crop, rot, dx, dy), pdfops._display_to_user(crop, rot, dx + STAMP_W, dy + STAMP_H)]
    xs, ys = [c[0] for c in corners], [c[1] for c in corners]
    return p, (int(min(xs)), int(min(ys)), int(max(xs)), int(max(ys)))


@dataclass
class SignOptions:
    stamp: bool = True
    page: str = "last"
    position: str = "bottom_left"
    reason: str = ""
    location: str = ""
    level: int = DEFAULT_LEVEL      # DocMDP da primeira assinatura (1, 2 ou 3)


def sign_file(src, dest, signer, name: str, options: SignOptions) -> None:
    """Assina `src` e grava em `dest` (atualização incremental: o conteúdo de antes fica intacto)."""
    from pyhanko.pdf_utils.incremental_writer import IncrementalPdfFileWriter
    from pyhanko.pdf_utils.text import TextBoxStyle
    from pyhanko.sign import fields, signers
    from pyhanko.sign.fields import FieldMDPAction, FieldMDPSpec, MDPPerm, SigFieldSpec, SigSeedSubFilter
    from pyhanko.pdf_utils.font.basic import SimpleFontEngineFactory
    from pyhanko.stamp import TextStampStyle

    import pdfops
    if pdfops.is_encrypted(src):
        raise UserError("PDF com senha não pode ser assinado. Remova a senha antes (“Remover senha”).")
    count = signature_count(src)
    level = docmdp_level(src)
    if level == 1:
        raise UserError("A primeira assinatura deste PDF não permite mais nenhuma mudança, nem novas assinaturas.")
    field_name = f"Assinatura{count + 1}"
    import io

    import vault
    data = vault.read_doc(src)          # do cofre: decifrado só na memória
    while True:
        try:
            import pikepdf
            with pikepdf.open(io.BytesIO(data)) as pdf:
                names = {str(f.get("/T", "")) for f in _fields(pdf)}
        except Exception:  # noqa: BLE001
            names = set()
        if field_name not in names:
            break
        count += 1
        field_name = f"Assinatura{count + 1}"
    page, box = _stamp_box(data, options.page, options.position, count) if options.stamp else (0, None)
    # a primeira é de certificação (DocMDP P=1, 2 ou 3, à escolha); as seguintes travam
    # o próprio campo (FieldMDP). Travar todos os campos (/All) faria uma terceira assinatura contar como
    # mudança proibida na segunda.
    spec = SigFieldSpec(sig_field_name=field_name, on_page=page, box=box,
                        field_mdp_spec=FieldMDPSpec(FieldMDPAction.INCLUDE, fields=[field_name]) if count else None)
    meta = signers.PdfSignatureMetadata(
        field_name=field_name, md_algorithm="sha256", subfilter=SigSeedSubFilter.PADES,
        certify=count == 0,
        docmdp_permissions={1: MDPPerm.NO_CHANGES, 2: MDPPerm.FILL_FORMS, 3: MDPPerm.ANNOTATE}.get(
            options.level, MDPPerm.FILL_FORMS),
        reason=options.reason or None, location=options.location or None, name=name or None)
    style = None
    if options.stamp:
        from pyhanko.pdf_utils.layout import AxisAlignment, InnerScaling, Margins, SimpleBoxLayoutRule
        size, lead, lines = stamp_layout(name)
        _title, when, fmt = _stamp_texts()
        text = "\n".join([x.replace("%", "%%") for x in lines[:-1]] + [when.replace("%", "%%").replace("{}", "%(ts)s")])
        style = TextStampStyle(
            stamp_text=text,
            timestamp_format=fmt,
            border_width=1,
            text_box_style=TextBoxStyle(font=SimpleFontEngineFactory("Helvetica", 0.6), font_size=size, leading=lead),
            inner_content_layout=SimpleBoxLayoutRule(
                x_align=AxisAlignment.ALIGN_MIN, y_align=AxisAlignment.ALIGN_MID,
                margins=Margins(left=STAMP_PAD_X, right=STAMP_PAD_X, top=0, bottom=0),
                inner_content_scaling=InnerScaling.NO_SCALING),
            background=None)
    pdf_signer = signers.PdfSigner(meta, signer, stamp_style=style, new_field_spec=spec)
    w = IncrementalPdfFileWriter(io.BytesIO(data), strict=False)
    out = io.BytesIO()
    pdf_signer.sign_pdf(w, output=out, bytes_reserved=24000)
    vault.write_doc(dest, out.getvalue())     # destino .prumo (cofre): cifrado antes de tocar o disco
    _ = fields  # (import usado só para deixar claro de onde vêm os tipos)


def signed_name(item) -> str:
    import i18n
    return i18n.trf("{} - assinado", item.name)


def sign_item(lib, item, signer, name: str, options: SignOptions):
    """
    Assina um PDF da biblioteca. PDF sem assinatura: cria "Nome - assinado.pdf" (o original
    continua editável). PDF já assinado: acrescenta a nova assinatura no próprio arquivo.
    Devolve o PDF assinado.
    """
    if item.meta.locked:
        raise UserError("PDF com senha não pode ser assinado. Remova a senha antes (“Remover senha”).")
    already = signature_count(item.path) > 0
    tmp = lib.temp_path()
    try:
        sign_file(item.path, tmp, signer, name, options)
        if already:
            lib.modify(item, lambda path: shutil.copyfile(tmp, path), keep_review=True)
            result = lib.item(item.id) or item
        else:
            dest = lib.unique_path(item.folder, signed_name(item))
            shutil.move(str(tmp), str(dest))
            result = lib.register(dest, origin=item.path)
            if result is None:
                raise UserError("O PDF assinado foi salvo, mas não apareceu na biblioteca.")
    finally:
        Path(tmp).unlink(missing_ok=True)
    lib.update(result.id, signed=signature_count(result.path))
    return lib.item(result.id) or result


def describe_signatures(path) -> list[dict]:
    """Quem assinou e quando (sem validar a cadeia): para mostrar nos detalhes do PDF."""
    from datetime import datetime
    out = []
    for s in _signatures_raw(path):
        when = s.get("when") or ""
        try:
            when = __import__("i18n").fmt_datetime(datetime.fromisoformat(when)) if when else ""
        except ValueError:
            when = ""
        out.append({"name": str(s.get("name") or ""), "when": when, "field": str(s.get("field") or "")})
    return out


@isolated(inputs=("path",), worker="view")
def _signatures_raw(path) -> list[dict[str, str]]:
    """Assinaturas do PDF (lidas no leitor isolado): nome do titular, data informada e campo."""
    from pyhanko.pdf_utils.reader import PdfFileReader
    out = []
    try:
        with open(path, "rb") as f:
            r = PdfFileReader(f, strict=False)
            for s in r.embedded_signatures:
                cert = s.signer_cert
                cn = cert.subject.native.get("common_name", "") if cert is not None else ""
                m = re.match(r"^(.*?):(\d{11}|\d{14})$", str(cn))
                when = s.self_reported_timestamp
                out.append({"name": m.group(1) if m else str(cn),
                            "when": when.isoformat() if when else "",
                            "field": str(s.field_name or "")})
    except Exception:  # noqa: BLE001
        return []
    return out
