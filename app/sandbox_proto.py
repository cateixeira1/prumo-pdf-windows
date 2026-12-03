"""
Mensagens entre o Prumo e o leitor isolado (sandbox_worker), sem Qt e sem pickle.

Cada mensagem é: "PRS1", tamanho do cabeçalho (4 bytes), quantidade de blocos binários (4 bytes),
o tamanho de cada bloco (8 bytes cada), o cabeçalho em JSON (UTF-8) e os blocos.

Por que não pickle: o leitor isolado lê arquivos que podem ter sido montados para atacar o PDFium. Se um
deles tomar conta do leitor, a única coisa que ele consegue fazer é responder ao Prumo; com pickle, essa
resposta poderia executar código no Prumo. JSON e bytes crus só viram dados.
"""

from __future__ import annotations

import json
import struct

MAGIC = b"PRS1"
MAX_HEADER = 256 * 1024 * 1024        # textos de um PDF inteiro cabem com folga
MAX_BLOBS = 64
MAX_TOTAL = 2 * 1024 * 1024 * 1024    # 2 GiB por mensagem (um PDF grande, ou uma página desenhada)


class ProtocolError(Exception):
    """Mensagem fora do formato: o outro lado está quebrado (ou foi tomado)."""


def _read_exact(f, n: int) -> bytearray:
    buf = bytearray(n)
    if n == 0:
        return buf
    view = memoryview(buf)
    got = 0
    while got < n:
        k = f.readinto(view[got:])
        if not k:
            raise EOFError("canal fechado")
        got += k
    return buf


def send(f, header: dict, blobs: list[bytes] | tuple = ()) -> None:
    head = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    blobs = [b if isinstance(b, (bytes, bytearray)) else memoryview(b).cast("B") for b in blobs]
    parts = [MAGIC, struct.pack("<II", len(head), len(blobs))]
    parts += [struct.pack("<Q", b.nbytes if isinstance(b, memoryview) else len(b)) for b in blobs]
    f.write(b"".join(parts))
    f.write(head)
    for b in blobs:
        f.write(b)
    f.flush()


def recv(f, max_total: int = MAX_TOTAL) -> tuple[dict, list[bytearray]]:
    pre = bytes(_read_exact(f, 12))
    if pre[:4] != MAGIC:
        raise ProtocolError("assinatura inválida")
    head_len, nblobs = struct.unpack("<II", pre[4:])
    if head_len > MAX_HEADER or nblobs > MAX_BLOBS:
        raise ProtocolError("mensagem grande demais")
    sizes = struct.unpack(f"<{nblobs}Q", bytes(_read_exact(f, 8 * nblobs))) if nblobs else ()
    if head_len + sum(sizes) > max_total:
        raise ProtocolError("mensagem grande demais")
    try:
        header = json.loads(_read_exact(f, head_len).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ProtocolError("cabeçalho inválido") from exc
    if not isinstance(header, dict):
        raise ProtocolError("cabeçalho inválido")
    blobs = [_read_exact(f, n) for n in sizes]
    return header, blobs
