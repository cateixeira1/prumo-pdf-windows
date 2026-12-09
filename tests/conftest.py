"""
Configuração comum dos testes.

Desde a 1.22.0, a primeira importação pergunta se o PDF é movido ou copiado para a biblioteca (um alerta que
espera a resposta). Os testes que importam PDFs de exemplo usam "copiar", como antes; tests/test_v122.py confere
a pergunta e o "mover".
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))


def pytest_configure(config):
    import app_window
    original = app_window.MainWindow.__init__

    def init(self, settings, *args, **kwargs):
        if settings is not None and not settings.contains("import_mode"):
            settings.setValue("import_mode", "copy")
        original(self, settings, *args, **kwargs)

    app_window.MainWindow.__init__ = init
