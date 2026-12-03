"""
Windows: inicia o leitor isolado dentro de um AppContainer, preso num Job Object.

AppContainer é a caixa de areia do próprio Windows (a mesma dos apps da Microsoft Store e das abas do
Edge). Sem nenhuma "capacidade", o processo:
- não abre a pasta do usuário (Documentos, Área de Trabalho, Downloads, a biblioteca do Prumo);
- não acessa a rede, nem a própria máquina (localhost);
- só lê o que está liberado para "todos os pacotes de aplicativo", como Arquivos de Programas e o Windows.

O Job Object limita a memória, impede o processo de criar outros processos e encerra o leitor junto com
o Prumo. As políticas de mitigação recusam DLLs da rede ou de baixa integridade.

Plano B (Windows onde o AppContainer falha): o mesmo processo com um token de baixa integridade, sem os
privilégios do usuário. Ele não consegue gravar nos arquivos do usuário, mas ainda pode lê-los e acessar a
rede; por isso o Prumo informa o nível de isolamento na autoconferência.
"""

from __future__ import annotations

import ctypes
import os
import sys
from ctypes import wintypes

CONTAINER_NAME = "ColorSoftware.PrumoPDF.Leitor"
CONTAINER_DISPLAY = "Prumo PDF - leitor isolado"

# Atributos de criação de processo (WinBase.h: ProcThreadAttributeValue)
PROC_THREAD_ATTRIBUTE_HANDLE_LIST = 0x20002
PROC_THREAD_ATTRIBUTE_MITIGATION_POLICY = 0x20007
PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES = 0x20009
PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY = 0x2000E
PROCESS_CREATION_CHILD_PROCESS_RESTRICTED = 0x01

# Políticas de mitigação (UpdateProcThreadAttribute)
MITIGATIONS = (0x1                       # DEP
               | 0x4                     # SEHOP
               | (0x1 << 12)             # encerra em heap corrompido
               | (0x1 << 16)             # ASLR de baixo para cima
               | (0x1 << 24)             # handle inválido encerra o processo
               | (0x1 << 32)             # sem pontos de extensão antigos (AppInit_DLLs, ganchos globais)
               | (0x1 << 52)             # sem DLLs da rede
               | (0x1 << 56))            # sem DLLs de baixa integridade

EXTENDED_STARTUPINFO_PRESENT = 0x00080000
CREATE_SUSPENDED = 0x00000004
CREATE_NO_WINDOW = 0x08000000
CREATE_UNICODE_ENVIRONMENT = 0x00000400
STARTF_USESTDHANDLES = 0x00000100
HANDLE_FLAG_INHERIT = 0x1

JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION = 0x00000400
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
JobObjectBasicUIRestrictions = 4
JobObjectExtendedLimitInformation = 9
UI_LIMITS = 0x1 | 0x2 | 0x4 | 0x8 | 0x10 | 0x20 | 0x40 | 0x80   # handles, área de transferência, ajustes, áreas de trabalho...

ERROR_ALREADY_EXISTS_HR = 0x800700B7
WAIT_OBJECT_0 = 0
INFINITE = 0xFFFFFFFF
STILL_ACTIVE = 259


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", wintypes.LPVOID),
                ("bInheritHandle", wintypes.BOOL)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR), ("lpDesktop", wintypes.LPWSTR),
                ("lpTitle", wintypes.LPWSTR), ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD), ("dwXCountChars", wintypes.DWORD),
                ("dwYCountChars", wintypes.DWORD), ("dwFillAttribute", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p), ("hStdInput", wintypes.HANDLE),
                ("hStdOutput", wintypes.HANDLE), ("hStdError", wintypes.HANDLE)]


class STARTUPINFOEXW(ctypes.Structure):
    _fields_ = [("StartupInfo", STARTUPINFOW), ("lpAttributeList", ctypes.c_void_p)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


class SECURITY_CAPABILITIES(ctypes.Structure):
    _fields_ = [("AppContainerSid", ctypes.c_void_p), ("Capabilities", ctypes.c_void_p),
                ("CapabilityCount", wintypes.DWORD), ("Reserved", wintypes.DWORD)]


class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(n, ctypes.c_uint64) for n in ("ReadOperationCount", "WriteOperationCount",
                                               "OtherOperationCount", "ReadTransferCount",
                                               "WriteTransferCount", "OtherTransferCount")]


class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION), ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class SID_AND_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD)]


class TOKEN_MANDATORY_LABEL(ctypes.Structure):
    _fields_ = [("Label", SID_AND_ATTRIBUTES)]


def _dlls():
    # Instâncias próprias: não mexem nas assinaturas de quem usa ctypes.windll no mesmo processo.
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    uenv = ctypes.WinDLL("userenv", use_last_error=True)
    ole = ctypes.WinDLL("ole32")
    H, B, D, P = wintypes.HANDLE, wintypes.BOOL, wintypes.DWORD, ctypes.c_void_p
    k32.CreatePipe.argtypes = [ctypes.POINTER(H), ctypes.POINTER(H), ctypes.POINTER(SECURITY_ATTRIBUTES), D]
    k32.CreatePipe.restype = B
    k32.SetHandleInformation.argtypes = [H, D, D]
    k32.SetHandleInformation.restype = B
    k32.CloseHandle.argtypes = [H]
    k32.CloseHandle.restype = B
    k32.InitializeProcThreadAttributeList.argtypes = [P, D, D, ctypes.POINTER(ctypes.c_size_t)]
    k32.InitializeProcThreadAttributeList.restype = B
    k32.UpdateProcThreadAttribute.argtypes = [P, D, ctypes.c_size_t, P, ctypes.c_size_t, P, P]
    k32.UpdateProcThreadAttribute.restype = B
    k32.DeleteProcThreadAttributeList.argtypes = [P]
    k32.DeleteProcThreadAttributeList.restype = None
    k32.CreateProcessW.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, P, P, B, D, P, wintypes.LPCWSTR,
                                   ctypes.POINTER(STARTUPINFOEXW), ctypes.POINTER(PROCESS_INFORMATION)]
    k32.CreateProcessW.restype = B
    k32.CreateJobObjectW.argtypes = [P, wintypes.LPCWSTR]
    k32.CreateJobObjectW.restype = H
    k32.SetInformationJobObject.argtypes = [H, ctypes.c_int, P, D]
    k32.SetInformationJobObject.restype = B
    k32.AssignProcessToJobObject.argtypes = [H, H]
    k32.AssignProcessToJobObject.restype = B
    k32.TerminateJobObject.argtypes = [H, wintypes.UINT]
    k32.TerminateJobObject.restype = B
    k32.ResumeThread.argtypes = [H]
    k32.ResumeThread.restype = D
    k32.TerminateProcess.argtypes = [H, wintypes.UINT]
    k32.TerminateProcess.restype = B
    k32.WaitForSingleObject.argtypes = [H, D]
    k32.WaitForSingleObject.restype = D
    k32.GetExitCodeProcess.argtypes = [H, ctypes.POINTER(D)]
    k32.GetExitCodeProcess.restype = B
    k32.GetCurrentProcess.restype = H
    k32.LocalFree.argtypes = [P]
    k32.LocalFree.restype = P
    adv.ConvertSidToStringSidW.argtypes = [P, ctypes.POINTER(wintypes.LPWSTR)]
    adv.ConvertSidToStringSidW.restype = B
    adv.ConvertStringSidToSidW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(P)]
    adv.ConvertStringSidToSidW.restype = B
    adv.FreeSid.argtypes = [P]
    adv.FreeSid.restype = P
    adv.GetLengthSid.argtypes = [P]
    adv.GetLengthSid.restype = D
    adv.OpenProcessToken.argtypes = [H, D, ctypes.POINTER(H)]
    adv.OpenProcessToken.restype = B
    adv.CreateRestrictedToken.argtypes = [H, D, D, P, D, P, D, P, ctypes.POINTER(H)]
    adv.CreateRestrictedToken.restype = B
    adv.SetTokenInformation.argtypes = [H, ctypes.c_int, P, D]
    adv.SetTokenInformation.restype = B
    adv.CreateProcessAsUserW.argtypes = [H, wintypes.LPCWSTR, wintypes.LPWSTR, P, P, B, D, P,
                                         wintypes.LPCWSTR, ctypes.POINTER(STARTUPINFOEXW),
                                         ctypes.POINTER(PROCESS_INFORMATION)]
    adv.CreateProcessAsUserW.restype = B
    uenv.CreateAppContainerProfile.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.LPCWSTR, P, D,
                                               ctypes.POINTER(P)]
    uenv.CreateAppContainerProfile.restype = ctypes.c_long
    uenv.DeriveAppContainerSidFromAppContainerName.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(P)]
    uenv.DeriveAppContainerSidFromAppContainerName.restype = ctypes.c_long
    uenv.GetAppContainerFolderPath.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.LPWSTR)]
    uenv.GetAppContainerFolderPath.restype = ctypes.c_long
    ole.CoTaskMemFree.argtypes = [P]
    ole.CoTaskMemFree.restype = None
    return k32, adv, uenv, ole


def _err(what: str) -> OSError:
    code = ctypes.get_last_error()
    return OSError(code, f"{what}: {ctypes.FormatError(code).strip()} ({code})")


class Container:
    """O AppContainer do leitor: SID e pasta própria (onde ele pode gravar arquivos temporários)."""

    def __init__(self):
        k32, adv, uenv, ole = _dlls()
        self._adv = adv
        sid = ctypes.c_void_p()
        hr = uenv.CreateAppContainerProfile(CONTAINER_NAME, CONTAINER_DISPLAY,
                                            "Lê PDFs e imagens sem acesso aos arquivos do usuário nem à rede.",
                                            None, 0, ctypes.byref(sid))
        if hr & 0xFFFFFFFF == ERROR_ALREADY_EXISTS_HR:
            hr = uenv.DeriveAppContainerSidFromAppContainerName(CONTAINER_NAME, ctypes.byref(sid))
        if hr != 0:
            raise OSError(hr & 0xFFFFFFFF, f"AppContainer: HRESULT 0x{hr & 0xFFFFFFFF:08X}")
        self.sid = sid
        s = wintypes.LPWSTR()
        if not adv.ConvertSidToStringSidW(sid, ctypes.byref(s)):
            raise _err("ConvertSidToStringSid")
        self.sid_string = s.value
        k32.LocalFree(s)
        p = wintypes.LPWSTR()
        hr = uenv.GetAppContainerFolderPath(self.sid_string, ctypes.byref(p))
        if hr != 0:
            raise OSError(hr & 0xFFFFFFFF, f"pasta do AppContainer: HRESULT 0x{hr & 0xFFFFFFFF:08X}")
        self.folder = p.value
        ole.CoTaskMemFree(p)
        self.temp = os.path.join(self.folder, "Temp")
        os.makedirs(self.temp, exist_ok=True)


_container: Container | None = None


def container() -> Container:
    global _container
    if _container is None:
        _container = Container()
    return _container


class Process:
    """Um leitor isolado em execução: canais de ida e volta, Job Object e nível de isolamento."""

    def __init__(self, level, job, hprocess, pid, to_child, from_child, stderr):
        self.level, self._job, self._hprocess, self.pid = level, job, hprocess, pid
        self.stdin, self.stdout, self.stderr = to_child, from_child, stderr
        self._k32 = _dlls()[0]

    def kill(self) -> None:
        if self._job:
            self._k32.TerminateJobObject(self._job, 1)

    def alive(self) -> bool:
        code = wintypes.DWORD()
        return bool(self._hprocess) and bool(self._k32.GetExitCodeProcess(self._hprocess, ctypes.byref(code))) \
            and code.value == STILL_ACTIVE

    def wait(self, timeout_s: float | None = None) -> int | None:
        ms = INFINITE if timeout_s is None else int(timeout_s * 1000)
        if self._k32.WaitForSingleObject(self._hprocess, ms) != WAIT_OBJECT_0:
            return None
        code = wintypes.DWORD()
        self._k32.GetExitCodeProcess(self._hprocess, ctypes.byref(code))
        return code.value

    def close(self) -> None:
        self.kill()
        for f in (self.stdin, self.stdout, self.stderr):
            try:
                f.close()
            except Exception:  # noqa: BLE001
                pass
        for h in (self._hprocess, self._job):
            if h:
                self._k32.CloseHandle(h)
        self._hprocess = self._job = None


def _env_block(temp: str, exe_dir: str) -> ctypes.Array:
    """
    Ambiente do leitor: o do usuário (o Windows precisa de LOCALAPPDATA, USERPROFILE etc. para montar o
    ambiente do AppContainer; sem eles, CreateProcess falha com o erro 203), sem as variáveis que mudam o
    comportamento do Python, do Qt ou do Prumo, com a pasta temporária do próprio leitor e um PATH mínimo.
    """
    sysroot = os.environ.get("SystemRoot", r"C:\Windows")
    env = {k: v for k, v in os.environ.items()
           if k and "=" not in k and not k.upper().startswith(("PYTHON", "QT_", "QML", "PRUMO_", "_MEI", "_PYI"))}
    env.update({"TEMP": temp, "TMP": temp, "PATH": os.pathsep.join([exe_dir, os.path.join(sysroot, "System32")]),
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONUTF8": "1"})
    text = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
    return ctypes.create_unicode_buffer(text, len(text))


def _quote(arg: str) -> str:
    import subprocess
    return subprocess.list2cmdline([arg])


def _low_integrity_token(k32, adv):
    TOKEN_DUPLICATE, TOKEN_QUERY, TOKEN_ASSIGN_PRIMARY, TOKEN_ADJUST_DEFAULT = 0x2, 0x8, 0x1, 0x80
    tok = wintypes.HANDLE()
    if not adv.OpenProcessToken(k32.GetCurrentProcess(),
                                TOKEN_DUPLICATE | TOKEN_QUERY | TOKEN_ASSIGN_PRIMARY | TOKEN_ADJUST_DEFAULT,
                                ctypes.byref(tok)):
        raise _err("OpenProcessToken")
    new = wintypes.HANDLE()
    try:
        if not adv.CreateRestrictedToken(tok, 0x1, 0, None, 0, None, 0, None, ctypes.byref(new)):   # sem privilégios
            raise _err("CreateRestrictedToken")
    finally:
        k32.CloseHandle(tok)
    low = ctypes.c_void_p()
    if not adv.ConvertStringSidToSidW("S-1-16-4096", ctypes.byref(low)):
        k32.CloseHandle(new)
        raise _err("ConvertStringSidToSid")
    try:
        tml = TOKEN_MANDATORY_LABEL(SID_AND_ATTRIBUTES(low, 0x20))   # SE_GROUP_INTEGRITY
        size = ctypes.sizeof(tml) + adv.GetLengthSid(low)
        if not adv.SetTokenInformation(new, 25, ctypes.byref(tml), size):          # TokenIntegrityLevel
            k32.CloseHandle(new)
            raise _err("SetTokenInformation")
    finally:
        k32.LocalFree(low)
    return new


def spawn(argv: list[str], memory_limit: int, level: str = "appcontainer", max_processes: int = 1) -> Process:
    """
    Inicia argv (o próprio executável com --sandbox-worker) isolado. `level`: "appcontainer",
    "low_integrity" (plano B) ou "process". Os canais são passados como handles herdados, e só eles são
    herdados. `max_processes` > 1 deixa o processo criar filhos (o OCR abre o Tesseract), todos no mesmo
    AppContainer e no mesmo Job Object; com 1, criar processos é proibido.
    """
    import msvcrt

    k32, adv, uenv, ole = _dlls()
    exe_dir = os.path.dirname(os.path.abspath(argv[0]))
    if level not in ("appcontainer", "low_integrity", "process"):
        raise ValueError(level)
    c = None
    if level == "appcontainer":
        c = container()
        temp = c.temp
    elif level == "process":       # sem isolamento de arquivos: só processo separado, Job Object e mitigações
        import tempfile
        temp = tempfile.gettempdir()
    else:
        # LocalLow é a pasta do perfil onde processos de baixa integridade podem gravar.
        temp = os.path.join(os.path.expanduser("~"), "AppData", "LocalLow", "PrumoPDF", "Temp")
        os.makedirs(temp, exist_ok=True)

    sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)
    handles = []

    def pipe(child_reads: bool):
        r, w = wintypes.HANDLE(), wintypes.HANDLE()
        if not k32.CreatePipe(ctypes.byref(r), ctypes.byref(w), ctypes.byref(sa), 1 << 20):
            raise _err("CreatePipe")
        mine, theirs = (w, r) if child_reads else (r, w)
        k32.SetHandleInformation(mine, HANDLE_FLAG_INHERIT, 0)
        handles.extend([mine, theirs])
        return mine, theirs

    attrs = None
    job = None
    try:
        req_mine, req_child = pipe(True)
        resp_mine, resp_child = pipe(False)
        err_mine, err_child = pipe(False)
        inherit = (wintypes.HANDLE * 3)(req_child, resp_child, err_child)

        size = ctypes.c_size_t()
        k32.InitializeProcThreadAttributeList(None, 4, 0, ctypes.byref(size))
        attrs = ctypes.create_string_buffer(size.value)
        if not k32.InitializeProcThreadAttributeList(attrs, 4, 0, ctypes.byref(size)):
            raise _err("InitializeProcThreadAttributeList")
        caps = SECURITY_CAPABILITIES(c.sid if c else None, None, 0, 0)
        mitig = ctypes.c_uint64(MITIGATIONS)
        child_policy = wintypes.DWORD(PROCESS_CREATION_CHILD_PROCESS_RESTRICTED)
        ups = [(PROC_THREAD_ATTRIBUTE_HANDLE_LIST, inherit, ctypes.sizeof(inherit)),
               (PROC_THREAD_ATTRIBUTE_MITIGATION_POLICY, mitig, ctypes.sizeof(mitig))]
        if max_processes <= 1:
            ups.append((PROC_THREAD_ATTRIBUTE_CHILD_PROCESS_POLICY, child_policy, ctypes.sizeof(child_policy)))
        if c is not None:
            ups.append((PROC_THREAD_ATTRIBUTE_SECURITY_CAPABILITIES, caps, ctypes.sizeof(caps)))
        for key, val, n in ups:
            if not k32.UpdateProcThreadAttribute(attrs, 0, key, ctypes.byref(val), n, None, None):
                raise _err(f"UpdateProcThreadAttribute 0x{key:X}")

        si = STARTUPINFOEXW()
        si.StartupInfo.cb = ctypes.sizeof(STARTUPINFOEXW)
        si.StartupInfo.dwFlags = STARTF_USESTDHANDLES
        si.StartupInfo.hStdInput, si.StartupInfo.hStdOutput, si.StartupInfo.hStdError = \
            req_child, resp_child, err_child
        si.lpAttributeList = ctypes.cast(attrs, ctypes.c_void_p)
        pi = PROCESS_INFORMATION()
        full = list(argv) + [str(int(req_child.value)), str(int(resp_child.value)), level]
        cmd = ctypes.create_unicode_buffer(" ".join(_quote(a) for a in full))
        env = _env_block(temp, exe_dir)
        flags = EXTENDED_STARTUPINFO_PRESENT | CREATE_SUSPENDED | CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT
        if level != "low_integrity":
            ok = k32.CreateProcessW(argv[0], cmd, None, None, True, flags, env, exe_dir,
                                    ctypes.byref(si), ctypes.byref(pi))
        else:
            tok = _low_integrity_token(k32, adv)
            try:
                ok = adv.CreateProcessAsUserW(tok, argv[0], cmd, None, None, True, flags, env, exe_dir,
                                              ctypes.byref(si), ctypes.byref(pi))
            finally:
                k32.CloseHandle(tok)
        if not ok:
            raise _err("CreateProcess")

        job = k32.CreateJobObjectW(None, None)
        if not job:
            k32.TerminateProcess(pi.hProcess, 1)
            raise _err("CreateJobObject")
        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = (JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_ACTIVE_PROCESS
                                                 | JOB_OBJECT_LIMIT_PROCESS_MEMORY
                                                 | JOB_OBJECT_LIMIT_DIE_ON_UNHANDLED_EXCEPTION)
        info.BasicLimitInformation.ActiveProcessLimit = max(1, int(max_processes))
        info.ProcessMemoryLimit = int(memory_limit)
        ui = wintypes.DWORD(UI_LIMITS)
        if not (k32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info),
                                            ctypes.sizeof(info))
                and k32.SetInformationJobObject(job, JobObjectBasicUIRestrictions, ctypes.byref(ui),
                                                ctypes.sizeof(ui))
                and k32.AssignProcessToJobObject(job, pi.hProcess)):
            e = _err("Job Object")
            k32.TerminateProcess(pi.hProcess, 1)
            k32.CloseHandle(pi.hThread)
            k32.CloseHandle(pi.hProcess)
            raise e
        k32.ResumeThread(pi.hThread)
        k32.CloseHandle(pi.hThread)
        for h in (req_child, resp_child, err_child):       # as pontas do leitor ficam só com ele
            k32.CloseHandle(h)
            handles.remove(h)

        def fileobj(h, mode):
            fd = msvcrt.open_osfhandle(int(h.value), os.O_RDONLY if "r" in mode else os.O_WRONLY)
            handles.remove(h)
            return open(fd, mode, buffering=0 if "r" in mode else 1 << 16)

        proc = Process(level, job, pi.hProcess, pi.dwProcessId,
                       fileobj(req_mine, "wb"), fileobj(resp_mine, "rb"), fileobj(err_mine, "rb"))
        job = None
        return proc
    finally:
        if attrs is not None:
            k32.DeleteProcThreadAttributeList(attrs)
        for h in handles:
            k32.CloseHandle(h)
        if job:
            k32.CloseHandle(job)


def grant_read(path: str) -> None:
    """
    Libera a leitura de uma pasta para o AppContainer do leitor (versão de desenvolvimento ou testes,
    fora de Arquivos de Programas). Na versão instalada não é preciso: Arquivos de Programas já é legível.
    """
    import subprocess

    import winsys
    sid = container().sid_string
    subprocess.run([winsys.system_exe("icacls.exe"), path, "/grant", f"*{sid}:(OI)(CI)RX", "/C", "/Q"],
                   check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                   stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=300)


if sys.platform != "win32":  # pragma: no cover
    raise ImportError("winsandbox só existe no Windows")
