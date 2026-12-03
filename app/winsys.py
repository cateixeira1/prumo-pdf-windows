"""
Programas do Windows chamados pelo Prumo, sempre pelo caminho completo.

Quando um programa é chamado só pelo nome ("powershell"), o Windows procura primeiro na pasta do
Prumo e depois na pasta atual, antes da pasta do sistema (documentação do CreateProcess). Um
"powershell.exe" falso deixado na pasta atual seria executado no lugar do verdadeiro. Por isso:

- os programas do sistema são chamados pelo caminho da pasta do Windows (GetSystemDirectory e
  GetWindowsDirectory, não variáveis de ambiente, que qualquer programa pode mudar);
- programas de terceiros (LibreOffice, Tesseract) são procurados só nas pastas absolutas do PATH,
  sem a pasta atual (o shutil.which do Python, no Windows, olha a pasta atual primeiro);
- a pasta atual do Prumo vira a pasta do próprio programa (em Arquivos de Programas, onde um
  programa comum não grava), depois de os caminhos recebidos ao abrir já estarem completos.
"""

from __future__ import annotations

import os
import sys
from functools import lru_cache
from pathlib import Path


@lru_cache(maxsize=None)
def windows_dir() -> Path:
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(520)
            n = ctypes.windll.kernel32.GetWindowsDirectoryW(buf, 520)
            if 0 < n < 520:
                return Path(buf.value)
        except Exception:  # noqa: BLE001
            pass
    return Path(os.environ.get("SystemRoot") or r"C:\Windows")


@lru_cache(maxsize=None)
def system_dir() -> Path:
    if os.name == "nt":
        try:
            import ctypes
            buf = ctypes.create_unicode_buffer(520)
            n = ctypes.windll.kernel32.GetSystemDirectoryW(buf, 520)
            if 0 < n < 520:
                return Path(buf.value)
        except Exception:  # noqa: BLE001
            pass
    return windows_dir() / "System32"


def powershell() -> str:
    """O PowerShell do Windows (5.1), que existe em todo Windows 10 e 11."""
    p = system_dir() / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return str(p) if os.name != "nt" or p.is_file() else "powershell.exe"


def explorer() -> str:
    p = windows_dir() / "explorer.exe"
    return str(p) if os.name != "nt" or p.is_file() else "explorer.exe"


def system_exe(name: str) -> str:
    """Um programa da pasta System32 (taskkill.exe, por exemplo)."""
    p = system_dir() / name
    return str(p) if os.name != "nt" or p.is_file() else name


# O PowerShell aceita cinco caracteres como aspas simples: ' e as tipográficas ‘ ’ ‚ ‛.
PS_SINGLE_QUOTES = "'\u2018\u2019\u201a\u201b"


def ps_quote(text) -> str:
    """
    Texto entre aspas simples para um script do PowerShell. Dentro de aspas simples nada é interpretado e
    qualquer uma das cinco aspas, repetida, vale o próprio caractere; sem repetir as tipográficas, um nome de
    arquivo ou de pasta com ’ fecharia o texto e o resto seria executado como comando.
    """
    out = "".join(ch * 2 if ch in PS_SINGLE_QUOTES else ch for ch in str(text))
    return "'" + out + "'"


def which(name: str) -> Path | None:
    """
    Como o shutil.which, mas só nas pastas absolutas do PATH: nunca a pasta atual, nem "." ou
    caminhos relativos que alguém tenha posto no PATH.
    """
    exts = [""]
    if os.name == "nt" and not Path(name).suffix:
        exts = [e.lower() for e in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(";") if e]
    for d in os.environ.get("PATH", "").split(os.pathsep):
        d = d.strip().strip('"')
        if not d or not os.path.isabs(d):
            continue
        for e in exts:
            c = Path(d) / (name + e)
            if c.is_file() and (os.name == "nt" or os.access(c, os.X_OK)):
                return c
    return None


def program_dir() -> Path:
    """Pasta do programa: a do .exe instalado, ou a pasta app/ em desenvolvimento."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def use_safe_cwd() -> None:
    """Muda a pasta atual para a do programa (chamar depois de completar os caminhos recebidos)."""
    try:
        os.chdir(program_dir())
    except OSError:
        pass


# FOLDERID_ProgramFiles e FOLDERID_ProgramFilesX86. A variável de ambiente ProgramFiles não serve: uma
# variável de usuário com o mesmo nome (que qualquer programa da conta pode criar) tem precedência.
_FOLDERIDS = ("{905E63B6-C1BF-494E-B29C-65B732D3D21A}", "{7C5A40EF-A0FB-4BFC-874A-C0F2E0B9FA8E}")


@lru_cache(maxsize=None)
def program_files_dirs() -> tuple[Path, ...]:
    """Arquivos de Programas (64 e 32 bits), pelo Windows (SHGetKnownFolderPath)."""
    out: list[Path] = []
    if os.name == "nt":
        try:
            import ctypes
            from ctypes import wintypes

            class GUID(ctypes.Structure):
                _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD), ("Data3", wintypes.WORD),
                            ("Data4", ctypes.c_ubyte * 8)]

            # Instâncias próprias: os tipos de argumento definidos aqui não valem para o resto do programa.
            shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
            ole32.CLSIDFromString.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(GUID)]
            shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(GUID), wintypes.DWORD, wintypes.HANDLE,
                                                     ctypes.POINTER(ctypes.c_wchar_p)]
            ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
            for fid in _FOLDERIDS:
                guid = GUID()
                if ole32.CLSIDFromString(fid, ctypes.byref(guid)) != 0:
                    continue
                p = ctypes.c_wchar_p()
                if shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(p)) == 0 and p.value:
                    out.append(Path(p.value))
                ole32.CoTaskMemFree(p)
        except Exception:  # noqa: BLE001
            pass
    if not out:
        for env in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            if os.environ.get(env):
                out.append(Path(os.environ[env]))
    seen: list[Path] = []
    for p in out:
        if p not in seen:
            seen.append(p)
    return tuple(seen)


def hklm_values(subkey: str, value: str = "") -> list[str]:
    """Valores de texto de HKEY_LOCAL_MACHINE (vistas de 64 e 32 bits). Só administradores gravam ali."""
    if os.name != "nt":
        return []
    import winreg
    out: list[str] = []
    for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, subkey, 0, winreg.KEY_READ | view) as k:
                v, kind = winreg.QueryValueEx(k, value)
                if kind in (winreg.REG_SZ, winreg.REG_EXPAND_SZ) and v and v not in out:
                    out.append(str(v))
        except OSError:
            continue
    return out


def network_host(path) -> str | None:
    """
    Nome do computador de um caminho de rede (\\\\servidor\\pasta\\arquivo.pdf), ou None se o caminho é local.
    Abrir um caminho de rede faz o Windows se apresentar àquele computador com as credenciais do usuário.
    """
    s = str(path).replace("/", "\\")
    if s.startswith("\\\\?\\UNC\\"):
        s = "\\\\" + s[8:]
    elif s.startswith(("\\\\?\\", "\\\\.\\")):
        rest = s[4:]
        return None if len(rest) >= 2 and rest[1] == ":" else (rest.split("\\", 1)[0] or "?")
    if s.startswith("\\\\"):
        host = s[2:].split("\\", 1)[0]
        return host or "?"
    return None


def run_in_job(cmd: list[str], timeout: float, **kwargs):
    """
    subprocess.run num Job Object do Windows: se o tempo acabar (ou o Prumo fechar), o programa e todos os
    que ele abriu são encerrados juntos. O LibreOffice, por exemplo, abre o soffice.bin, que o
    subprocess.run sozinho deixaria rodando. Fora do Windows, é o subprocess.run de sempre.
    """
    import subprocess
    if os.name != "nt":
        return subprocess.run(cmd, timeout=timeout, **kwargs)
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k32.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong), ("PerJobUserTimeLimit", ctypes.c_longlong),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("Basic", BASIC), ("Io", IO_COUNTERS), ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t), ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
    job = k32.CreateJobObjectW(None, None)
    if not job:
        return subprocess.run(cmd, timeout=timeout, **kwargs)
    try:
        info = EXTENDED()
        info.Basic.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))   # Extended Limit Info
        capture = kwargs.pop("capture_output", False)
        if capture:
            kwargs.setdefault("stdout", subprocess.PIPE)
            kwargs.setdefault("stderr", subprocess.PIPE)
        proc = subprocess.Popen(cmd, **kwargs)
        k32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle)))
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            k32.TerminateJobObject(job, 1)
            proc.communicate()
            raise
        return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
    finally:
        k32.CloseHandle(job)          # com KILL_ON_JOB_CLOSE, nada do que o programa abriu sobra


# --- Marca de "baixado da internet" (Zone.Identifier) --------------------------------------------
# O Windows grava num fluxo alternativo do arquivo de onde ele veio. Outros leitores (Acrobat, Office) tratam
# com mais cuidado o que tem a marca. Cópias e arquivos gerados a partir de um arquivo marcado levam a marca
# junto (1.18.0): sem isso, a cópia na biblioteca ou o PDF convertido passavam a parecer confiáveis.

ZONE_STREAM = ":Zone.Identifier"


def read_zone(path) -> str | None:
    if os.name != "nt":
        return None
    try:
        with open(f"{Path(path)}{ZONE_STREAM}", "r", encoding="utf-8", errors="replace") as f:
            text = f.read(65536)
    except OSError:
        return None
    return text if "ZoneId" in text else None


def zone_id(text: str | None) -> int:
    import re
    m = re.search(r"ZoneId\s*=\s*(\d+)", text or "")
    return int(m.group(1)) if m else -1


def write_zone(path, text: str | None) -> bool:
    if os.name != "nt" or not text:
        return False
    try:
        with open(f"{Path(path)}{ZONE_STREAM}", "w", encoding="utf-8", newline="\r\n") as f:
            f.write(text)
        return True
    except OSError:
        return False


def strongest_zone(paths) -> str | None:
    """A marca mais restritiva entre os arquivos de origem (internet vence intranet, por exemplo)."""
    best = None
    for p in paths or ():
        z = read_zone(p)
        if z and zone_id(z) > zone_id(best):
            best = z
    return best


def carry_zone(origins, dest) -> bool:
    """Grava em `dest` a marca da origem (um caminho ou vários), se houver."""
    if isinstance(origins, (str, Path)):
        origins = [origins]
    return write_zone(dest, strongest_zone(origins))
