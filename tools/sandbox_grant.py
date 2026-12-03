"""
CI e desenvolvimento no Windows: libera para o AppContainer do leitor isolado a leitura das pastas do
Python, das bibliotecas e do app, para os testes rodarem o leitor isolado de verdade (na versão
instalada isso não é preciso: Arquivos de Programas já é legível).

Uso: python tools/sandbox_grant.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import sandbox  # noqa: E402
import winsandbox  # noqa: E402

import core  # noqa: E402

dirs = sandbox.read_dirs()
tess = core.find_tesseract()        # nos testes, o Tesseract do build (fora de Arquivos de Programas)
if tess is not None:
    dirs.append(str(Path(tess).parent))
for d in dirs:
    winsandbox.grant_read(d)
    print("liberada para leitura:", d)
print("AppContainer:", winsandbox.container().sid_string)
