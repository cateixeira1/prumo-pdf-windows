"""
Prumo como leitor padrão de PDF. O Windows 10 e o 11 não deixam um programa trocar o padrão por conta própria
(a escolha é do usuário), então o Prumo só pergunta e abre a página certa dos Ajustes do Windows.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

REGISTERED_NAME = "Prumo PDF"                 # nome em ...\RegisteredApplications (ver build/PrumoPDF.iss)
STORE_PFN = "ColorSoftware.PrumoPDF_597630k0h63h8"
STORE_APP_ID = "PrumoPDF"


def is_packaged() -> bool:
    """
    Rodando como pacote MSIX (Microsoft Store)? Pergunta ao Windows se o processo tem identidade de pacote:
    GetCurrentPackageFullName sem espaço para a resposta devolve ERROR_INSUFFICIENT_BUFFER (122) num processo
    empacotado e APPMODEL_ERROR_NO_PACKAGE (15700) nos outros.
    """
    import hardening
    if hardening.test_env("PRUMO_FORCE_PACKAGED"):
        return True
    if os.name != "nt":
        return False
    try:
        import ctypes
        from ctypes import wintypes
        size = wintypes.UINT(0)
        return ctypes.windll.kernel32.GetCurrentPackageFullName(ctypes.byref(size), None) == 122
    except Exception:  # noqa: BLE001  (Windows antigo, sem a função)
        return "\\windowsapps\\" in str(Path(sys.executable).resolve()).lower()


# O instalador antigo (Inno Setup, build/PrumoPDF.iss) se registra com esta chave em "Aplicativos instalados".
OLD_INSTALLER_KEY = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{6F1B2C4E-8D3A-4F5B-9C7E-2A1D0E3F4B5C}_is1"


def old_installer_version() -> str | None:
    """Versão do Prumo instalada pelo instalador antigo (fora da Store) neste computador, ou None."""
    if os.name != "nt":
        return None
    import winreg
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, OLD_INSTALLER_KEY, 0, winreg.KEY_READ | view) as key:
                    try:
                        return str(winreg.QueryValueEx(key, "DisplayVersion")[0]) or "?"
                    except OSError:
                        return "?"
            except OSError:
                continue
    return None


def should_warn_old_install(setting) -> bool:
    """Na versão da Store, avisa (uma vez por versão) se a cópia antiga, que não recebe atualizações, continua aqui."""
    import hardening
    if hardening.test_env("PRUMO_NO_PROMPTS") or not is_packaged():
        return False
    import core
    if str(setting("old_install_warned", "")) == core.APP_VERSION:
        return False
    return old_installer_version() is not None


def default_pdf_exe() -> str | None:
    """Caminho do programa que abre .pdf agora (None se não der para saber)."""
    if os.name != "nt":
        return None
    try:
        import ctypes
        from ctypes import wintypes

        ASSOCF_NOTRUNCATE = 0x00000020
        ASSOCSTR_EXECUTABLE = 2
        size = wintypes.DWORD(1024)
        buf = ctypes.create_unicode_buffer(1024)
        hr = ctypes.windll.shlwapi.AssocQueryStringW(ASSOCF_NOTRUNCATE, ASSOCSTR_EXECUTABLE, ".pdf", None,
                                                    buf, ctypes.byref(size))
        return buf.value if hr == 0 and buf.value else None
    except Exception:
        return None


def is_default_pdf_app() -> bool | None:
    """True se o Prumo já é o padrão, False se não é, None se não deu para saber."""
    exe = default_pdf_exe()
    if exe is None:
        return None
    return PureWindowsPath(exe).name.lower() == "prumopdf.exe"


def settings_uri() -> str:
    """Página dos Ajustes do Windows com o Prumo (Windows 11 recente); nas versões antigas abre a lista geral."""
    if is_packaged():
        return "ms-settings:defaultapps?registeredAUMID=" + quote(f"{STORE_PFN}!{STORE_APP_ID}", safe="")
    return "ms-settings:defaultapps?registeredAppMachine=" + quote(REGISTERED_NAME, safe="")


def should_offer(setting) -> bool:
    """Pergunta no máximo uma vez por versão do aplicativo, e nunca de novo se o usuário disser que não quer."""
    import hardening
    if os.name != "nt" or hardening.test_env("PRUMO_NO_PROMPTS"):
        return False
    if str(setting("default_pdf_prompt", "ask")) == "never":
        return False
    if is_default_pdf_app() is True:
        return False
    import core
    return str(setting("default_pdf_prompt_version", "")) != core.APP_VERSION
