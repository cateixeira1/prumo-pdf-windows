"""
Quem está do outro lado do canal local do Prumo (versão 1.17.0).

O Prumo mantém uma janela só: um segundo PrumoPDF.exe (aberto pelo Windows ao dar dois cliques num PDF)
entrega os caminhos ao primeiro por um canal local (named pipe). Nomes de named pipe são globais no
computador, e qualquer processo pode criar um com o mesmo nome. Por isso:

- o nome leva o SID do usuário (e não o nome, que pode ter variações);
- o canal só aceita conexões do mesmo usuário (QLocalServer.UserAccessOption);
- cada lado confere o processo do outro: o mesmo usuário (SID) e o mesmo programa (PrumoPDF.exe).
  Um outro usuário do mesmo computador pode rodar o mesmo PrumoPDF.exe, então o programa sozinho não basta.
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache

_TOKEN_QUERY = 0x0008
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_USER = 1


def _api():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    k32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR,
                                               ctypes.POINTER(wintypes.DWORD)]
    k32.GetNamedPipeServerProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    k32.GetNamedPipeClientProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    k32.LocalFree.argtypes = [ctypes.c_void_p]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(wintypes.LPWSTR)]
    return ctypes, wintypes, k32, adv


def _token_sid(process_handle) -> str | None:
    ctypes, wintypes, k32, adv = _api()
    token = wintypes.HANDLE()
    if not adv.OpenProcessToken(process_handle, _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD(0)
        adv.GetTokenInformation(token, _TOKEN_USER, None, 0, ctypes.byref(size))
        if not size.value:
            return None
        buf = ctypes.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, _TOKEN_USER, buf, size, ctypes.byref(size)):
            return None
        sid_ptr = ctypes.c_void_p.from_buffer(buf).value      # TOKEN_USER.User.Sid é o primeiro campo
        text = wintypes.LPWSTR()
        if not adv.ConvertSidToStringSidW(sid_ptr, ctypes.byref(text)):
            return None
        try:
            return text.value
        finally:
            k32.LocalFree(text)
    finally:
        k32.CloseHandle(token)


@lru_cache(maxsize=None)
def current_user_sid() -> str | None:
    if os.name != "nt":
        return None
    try:
        _ctypes, _w, k32, _adv = _api()
        return _token_sid(k32.GetCurrentProcess())
    except Exception:  # noqa: BLE001
        return None


def process_info(pid: int) -> tuple[str | None, str | None]:
    """(SID do dono, caminho do programa) de um processo; None onde o Windows não deixar ver."""
    if os.name != "nt" or not pid:
        return None, None
    try:
        ctypes, wintypes, k32, _adv = _api()
        h = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            return None, None
        try:
            buf = ctypes.create_unicode_buffer(32768)
            n = wintypes.DWORD(32768)
            image = buf.value if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else None
            return _token_sid(h), image
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None, None


def pipe_peer_pid(handle: int, peer_is_server: bool) -> int | None:
    if os.name != "nt" or not handle:
        return None
    try:
        ctypes, wintypes, k32, _adv = _api()
        pid = wintypes.ULONG(0)
        fn = k32.GetNamedPipeServerProcessId if peer_is_server else k32.GetNamedPipeClientProcessId
        if fn(wintypes.HANDLE(handle), ctypes.byref(pid)):
            return int(pid.value)
    except Exception:  # noqa: BLE001
        pass
    return None


def _same_path(a: str | None, b: str | None) -> bool:
    if not a or not b:
        return False
    return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))


def trusted_peer(handle: int, peer_is_server: bool) -> bool:
    """
    O processo do outro lado do canal é do mesmo usuário e é o mesmo programa que este? Fora do Windows
    (desenvolvimento), o canal é um arquivo com permissão só do usuário e a conferência não se aplica.
    """
    if os.name != "nt":
        return True
    mine = current_user_sid()
    pid = pipe_peer_pid(handle, peer_is_server)
    if not mine or not pid:
        return False
    sid, image = process_info(pid)
    # Compara com o programa deste processo segundo o Windows (e não sys.executable: num ambiente virtual do
    # Python, o python.exe da pasta do ambiente só repassa para o interpretador de verdade).
    _my_sid, my_image = process_info(os.getpid())
    return sid == mine and _same_path(image, my_image or sys.executable)
