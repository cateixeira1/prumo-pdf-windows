"""
Versão 1.20.0: distribuição só pela Microsoft Store (etapa 4 do projeto de segurança).
"""

from __future__ import annotations

import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "app"))
sys.path.insert(0, str(ROOT / "tests"))


def test_packaged_detection_asks_windows(monkeypatch):
    import default_app
    monkeypatch.delenv("PRUMO_FORCE_PACKAGED", raising=False)
    # O Python dos testes não tem identidade de pacote, nem no Windows.
    assert default_app.is_packaged() is False
    monkeypatch.setenv("PRUMO_FORCE_PACKAGED", "1")
    assert default_app.is_packaged() is True


def test_old_install_warning_rules(monkeypatch):
    import core
    import default_app
    monkeypatch.delenv("PRUMO_NO_PROMPTS", raising=False)
    store: dict = {}
    setting = lambda k, d=None: store.get(k, d)          # noqa: E731
    monkeypatch.setattr(default_app, "old_installer_version", lambda: "1.16.0")
    monkeypatch.setattr(default_app, "is_packaged", lambda: False)
    assert not default_app.should_warn_old_install(setting)        # o próprio instalador não avisa
    monkeypatch.setattr(default_app, "is_packaged", lambda: True)
    assert default_app.should_warn_old_install(setting)
    store["old_install_warned"] = core.APP_VERSION
    assert not default_app.should_warn_old_install(setting)        # uma vez por versão
    store.clear()
    monkeypatch.setattr(default_app, "old_installer_version", lambda: None)
    assert not default_app.should_warn_old_install(setting)        # nada instalado: nada a dizer
    monkeypatch.setattr(default_app, "old_installer_version", lambda: "1.16.0")
    monkeypatch.setenv("PRUMO_NO_PROMPTS", "1")
    assert not default_app.should_warn_old_install(setting)


def test_old_installer_key_matches_the_installer():
    import default_app
    iss = (ROOT / "build" / "PrumoPDF.iss").read_text(encoding="utf-8")
    app_id = re.search(r"AppId=\{(\{[0-9A-F-]+\})", iss).group(1)
    assert default_app.OLD_INSTALLER_KEY.endswith(app_id + "_is1")


def test_window_warns_once_and_opens_installed_apps(monkeypatch, tmp_path):
    from PySide6.QtCore import QSettings
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    import app_window
    import core
    import default_app
    from library import Library
    monkeypatch.setattr(default_app, "is_packaged", lambda: True)
    monkeypatch.setattr(default_app, "old_installer_version", lambda: "1.16.0")
    monkeypatch.delenv("PRUMO_NO_PROMPTS", raising=False)
    shown = []
    monkeypatch.setattr(app_window, "alert", lambda win, title, msg="", buttons=(), **kw: shown.append((title, msg)) or 1)
    opened = []
    from PySide6.QtGui import QDesktopServices
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    w = app_window.MainWindow(QSettings(str(tmp_path / "s.ini"), QSettings.IniFormat),
                              Library(tmp_path / "Biblioteca", local_dir=tmp_path / "local"))
    try:
        w.warn_old_install()
        assert len(shown) == 1 and "1.16.0" in shown[0][1]
        assert opened == ["ms-settings:appsfeatures"]
        assert w.setting("old_install_warned") == core.APP_VERSION
        w.warn_old_install()
        assert len(shown) == 1
    finally:
        w.close()
        w.deleteLater()


def test_vault_self_check():
    import main
    r = main.vault_check()
    assert r["ok"], r
    assert r["argon2_reference"] is True


NS = {"m": "http://schemas.microsoft.com/appx/manifest/foundation/windows10",
      "uap": "http://schemas.microsoft.com/appx/manifest/uap/windows10",
      "uap2": "http://schemas.microsoft.com/appx/manifest/uap/windows10/2",
      "uap3": "http://schemas.microsoft.com/appx/manifest/uap/windows10/3"}


def test_store_package_offers_convert_like_the_installer():
    root = ET.parse(ROOT / "build" / "msix" / "AppxManifest.template.xml").getroot()
    verbs = root.findall(".//uap3:FileTypeAssociation/uap2:SupportedVerbs/uap3:Verb", NS)
    assert [(v.get("Id"), v.get("Parameters"), v.text) for v in verbs] == \
        [("PrumoConvert", '--convert "%1"', "Converter em PDF com o Prumo")]
    assoc = root.find(".//uap3:FileTypeAssociation", NS)
    types = {t.text for t in assoc.findall("uap:SupportedFileTypes/uap:FileType", NS)}
    iss = (ROOT / "build" / "PrumoPDF.iss").read_text(encoding="utf-8")
    installer = set(re.findall(r"SystemFileAssociations\\(\.[a-z]+)\\shell\\PrumoConvert", iss))
    assert types == installer
    assert root.find(".//m:Capabilities", NS) is not None


def test_no_public_installer_anymore():
    wf = (ROOT / ".github" / "workflows" / "windows.yml").read_text(encoding="utf-8")
    assert "gh release" not in wf                         # nada na página Releases
    assert "ci_publish" not in wf                         # nenhum instalador na branch pública windows-output
    assert not (ROOT / "build" / "ci_publish.py").exists()
    assert "upload-artifact" in wf and "_Store_sem_assinatura.msix" in wf
    assert "Invoke-CommandInDesktopPackage" in wf          # autoconferência dentro do pacote
    readme = (ROOT / "LEIA-ME.md").read_text(encoding="utf-8")
    assert "Executar assim mesmo" not in readme
    assert "Microsoft Store" in readme


def test_version():
    import core
    assert tuple(int(x) for x in core.APP_VERSION.split(".")) >= (1, 20, 0)
