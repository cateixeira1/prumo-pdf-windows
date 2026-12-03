"""
Onde a leitura de PDFs acontece.

No Prumo, funções como core.analyze_pdf pedem o trabalho ao leitor isolado (sandbox). Dentro do próprio
leitor (sandbox_worker) e no processo de OCR, que já roda separado da janela, as mesmas funções fazem o
trabalho ali mesmo: LOCAL fica verdadeiro.
"""

LOCAL = False


def remote() -> bool:
    """Verdadeiro na janela do Prumo (pede ao leitor isolado); falso dentro do leitor isolado e do OCR."""
    return not LOCAL
