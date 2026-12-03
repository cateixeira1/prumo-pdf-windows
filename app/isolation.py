"""
Onde a leitura de PDFs acontece.

Na janela do Prumo, funções que interpretam um PDF ou uma imagem pedem o trabalho ao leitor isolado
(sandbox). Dentro do próprio leitor (sandbox_worker) e no processo de OCR, que já roda separado da janela,
as mesmas funções fazem o trabalho ali mesmo: LOCAL fica verdadeiro.

`@isolated` marca uma função de arquivo para rodar no leitor isolado, dizendo quais parâmetros são
arquivos: `inputs` (o leitor recebe os bytes), `inouts` (o leitor recebe, altera e devolve; o Prumo grava
de volta no lugar) e `outputs` (o leitor cria; o Prumo grava no caminho pedido). Os outros parâmetros e o
resultado vão em JSON conferido pelas anotações de tipo da função (typed_json). Só funções marcadas assim
podem ser chamadas pelo leitor isolado.
"""

from __future__ import annotations

import functools

LOCAL = False
REGISTRY: dict[str, "Spec"] = {}
# Módulos que o leitor isolado pode importar para achar uma função marcada
MODULES = ("pdfops", "annotations", "forms", "compress", "convert", "core", "dewarp", "signing", "summary")


def remote() -> bool:
    """Verdadeiro na janela do Prumo (pede ao leitor isolado); falso dentro do leitor isolado e do OCR."""
    return not LOCAL


class Spec:
    def __init__(self, fn, name, inputs, inouts, outputs, drop, worker, timeout, progress):
        self.fn, self.name = fn, name
        self.progress = progress                 # parâmetro de andamento: avisos vêm do leitor durante a operação
        self.inputs, self.inouts, self.outputs = tuple(inputs), tuple(inouts), tuple(outputs)
        self.drop = tuple(drop)                  # parâmetros que não atravessam (funções de progresso)
        self.worker, self.timeout = worker, timeout

    def signature(self):
        import inspect
        return inspect.signature(self.fn)

    def hints(self) -> dict:
        import typing
        try:
            return typing.get_type_hints(self.fn)
        except Exception:  # noqa: BLE001
            return {}


def isolated(*, inputs=(), inouts=(), outputs=(), drop=(), worker: str = "batch", timeout: float = 600.0,
             progress: str | None = None):
    def deco(fn):
        name = f"{fn.__module__}.{fn.__name__}"
        spec = Spec(fn, name, inputs, inouts, outputs, drop, worker, timeout, progress)
        REGISTRY[name] = spec

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            if not remote():
                return fn(*args, **kwargs)
            import sandbox
            return sandbox.call_isolated(spec, args, kwargs)
        wrapper.isolated_spec = spec
        return wrapper
    return deco
