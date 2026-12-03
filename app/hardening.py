"""
Proteções do processo do Prumo contra código e ajustes vindos de fora (versão 1.17.0).

O Prumo está na lista de programas permitidos do Acesso controlado a pastas do Windows (proteção contra
ransomware). Qualquer código que entre no processo dele passa por cima dessa proteção. Por isso, logo na
abertura, antes de carregar o Qt:

- Variáveis de ambiente de teste (PRUMO_A1_STORE, PRUMO_CERT_NO_UI etc.) só valem fora da versão montada.
  Qualquer programa da conta pode gravar variáveis em HKCU\\Environment, sem administrador; na versão
  instalada, elas rebaixariam em silêncio a proteção do certificado A1.
- Variáveis do Qt que apontam pastas de onde ele carrega DLLs (plug-ins da plataforma, QML) são apagadas.
- Na versão montada, DLLs deixam de ser procuradas nas pastas do PATH (SetDefaultDllDirectories): só a
  pasta do programa, a do pacote, a System32 e as pastas que o próprio Prumo indicar.
- O Windows passa a recusar DLLs carregadas de pastas de rede e de arquivos de baixa integridade
  (política de mitigação de carga de imagens).
"""

from __future__ import annotations

import os
import sys

# Variáveis usadas só por testes, CI e demonstração. Na versão montada, nenhuma delas é lida do ambiente.
TEST_VARS = frozenset({
    "PRUMO_A1_STORE",          # "file": guarda o .pfx como arquivo em vez de entregar a chave ao Windows
    "PRUMO_CERT_DIR",          # pasta dos certificados
    "PRUMO_CERT_NO_UI",        # "1": sem a senha do Windows a cada uso da chave
    "PRUMO_CERT_NO_TPM",       # "1": sem o chip TPM
    "PRUMO_FORCE_PACKAGED",    # finge ser o pacote da Microsoft Store
    "PRUMO_NO_PROMPTS",        # não pergunta sobre o leitor padrão de PDF
})

# Variáveis do Qt que indicam pastas de onde ele carrega bibliotecas (DLLs). O QT_PLUGIN_PATH, na versão
# montada, o próprio PyInstaller regrava com a pasta do pacote; as outras ficariam como vieram do ambiente.
QT_LOAD_VARS = ("QT_QPA_PLATFORM_PLUGIN_PATH", "QML_IMPORT_PATH", "QML2_IMPORT_PATH")

_internal: dict[str, str] = {}
_status: dict[str, object] = {}


def is_release() -> bool:
    """Rodando a versão montada (PrumoPDF.exe), e não o código-fonte em desenvolvimento ou nos testes."""
    return bool(getattr(sys, "frozen", False))


def set_internal(name: str, value: str | None) -> None:
    """Ajuste de teste definido pelo próprio Prumo (a demonstração usa), e não pelo ambiente."""
    if value is None:
        _internal.pop(name, None)
    else:
        _internal[name] = value


def test_env(name: str) -> str | None:
    """
    Valor de uma variável de teste. Ajustes internos valem sempre; o ambiente só fora da versão montada.
    """
    if name not in TEST_VARS:
        raise KeyError(name)
    if name in _internal:
        return _internal[name]
    if is_release():
        return None
    return os.environ.get(name)


def clean_qt_environment(environ=None) -> list[str]:
    """Apaga as variáveis do Qt que indicam pastas de DLLs; devolve as que foram apagadas."""
    env = os.environ if environ is None else environ
    removed = [k for k in QT_LOAD_VARS if k in env]
    for k in removed:
        del env[k]
    if is_release():
        bundled = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(sys.executable)), "PySide6", "plugins")
        if os.path.isdir(bundled) and env.get("QT_PLUGIN_PATH") != bundled:
            env["QT_PLUGIN_PATH"] = bundled
            removed.append("QT_PLUGIN_PATH")
    return removed


# Constantes do Windows
_LOAD_LIBRARY_SEARCH_DEFAULT_DIRS = 0x00001000
_PROCESS_IMAGE_LOAD_POLICY = 10          # PROCESS_MITIGATION_POLICY::ProcessImageLoadPolicy
_NO_REMOTE_IMAGES = 0x1                  # recusa DLLs de pastas de rede (\\servidor\...)
_NO_LOW_LABEL_IMAGES = 0x2               # recusa DLLs gravadas por processos de baixa integridade


def _restrict_dll_search() -> bool:
    """Tira as pastas do PATH da busca de DLLs. Só na versão montada (o PyInstaller já indicou a do pacote)."""
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetDefaultDllDirectories.argtypes = [ctypes.c_uint32]
    k32.SetDefaultDllDirectories.restype = ctypes.c_int
    return bool(k32.SetDefaultDllDirectories(_LOAD_LIBRARY_SEARCH_DEFAULT_DIRS))


def _image_load_policy() -> bool:
    import ctypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.SetProcessMitigationPolicy.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_size_t]
    k32.SetProcessMitigationPolicy.restype = ctypes.c_int
    flags = ctypes.c_uint32(_NO_REMOTE_IMAGES | _NO_LOW_LABEL_IMAGES)
    return bool(k32.SetProcessMitigationPolicy(_PROCESS_IMAGE_LOAD_POLICY, ctypes.byref(flags),
                                               ctypes.sizeof(flags)))


def harden_process() -> dict[str, object]:
    """Chamada uma vez, no início do main(), antes de qualquer importação do Qt."""
    if _status:
        return _status
    _status["release"] = is_release()
    _status["qt_vars_removed"] = clean_qt_environment()
    if os.name == "nt":
        for key, fn, wanted in (("dll_search_restricted", _restrict_dll_search, is_release()),
                                ("image_load_policy", _image_load_policy, True)):
            if not wanted:
                _status[key] = False
                continue
            try:
                _status[key] = fn()
            except Exception as exc:  # noqa: BLE001 - Windows antigo: segue sem a proteção, mas registra
                _status[key] = f"erro: {exc!r}"
    return _status


def status() -> dict[str, object]:
    return dict(_status)
