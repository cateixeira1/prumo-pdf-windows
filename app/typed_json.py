"""
JSON com tipos conferidos, para os dados que voltam do leitor isolado.

`dump` transforma dataclasses, tuplas e dicionários em JSON simples. `load` faz o caminho de volta a partir
da anotação de tipo esperada (por exemplo `dict[int, list[annotations.Mark]]`) e recusa tudo que não
bate: campo de tipo errado, dataclass que não era a esperada, número no lugar de texto. Só são criadas as
dataclasses que a própria anotação pede; nada vindo do outro lado escolhe que código roda.
"""

from __future__ import annotations

import dataclasses
import types
import typing
from pathlib import Path, PurePath

MAX_DEPTH = 32


class TypeMismatch(ValueError):
    pass


def dump(obj, depth: int = 0):
    if depth > MAX_DEPTH:
        raise TypeMismatch("profundo demais")
    if obj is None or isinstance(obj, (bool, int, float, str)):
        return obj
    if isinstance(obj, PurePath):
        return str(obj)
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {"__dc__": type(obj).__name__,
                **{f.name: dump(getattr(obj, f.name), depth + 1) for f in dataclasses.fields(obj)}}
    if isinstance(obj, (list, tuple)):
        return [dump(v, depth + 1) for v in obj]
    if isinstance(obj, dict):
        return {"__map__": [[dump(k, depth + 1), dump(v, depth + 1)] for k, v in obj.items()]}
    if isinstance(obj, (set, frozenset)):
        return [dump(v, depth + 1) for v in obj]
    raise TypeMismatch(f"tipo sem conversão: {type(obj).__name__}")


def _plain(v, depth: int):
    """Valor sem tipo declarado (object, dict sem parâmetros): só JSON simples, sem dataclasses."""
    if depth > MAX_DEPTH:
        raise TypeMismatch("profundo demais")
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, list):
        return [_plain(x, depth + 1) for x in v]
    if isinstance(v, dict) and set(v) == {"__map__"} and isinstance(v["__map__"], list):
        out = {}
        for pair in v["__map__"]:
            if not isinstance(pair, list) or len(pair) != 2:
                raise TypeMismatch("mapa inválido")
            k = _plain(pair[0], depth + 1)
            if isinstance(k, list):
                k = tuple(k)
            out[k] = _plain(pair[1], depth + 1)
        return out
    raise TypeMismatch("valor inesperado")


def load(v, hint, depth: int = 0):
    if depth > MAX_DEPTH:
        raise TypeMismatch("profundo demais")
    if hint in (typing.Any, object):
        return _plain(v, depth)
    if hint is type(None):
        if v is not None:
            raise TypeMismatch("esperava None")
        return None
    origin = typing.get_origin(hint)
    args = typing.get_args(hint)
    if origin in (typing.Union, types.UnionType):
        errors = []
        for a in args:
            try:
                return load(v, a, depth)
            except TypeMismatch as exc:
                errors.append(str(exc))
        raise TypeMismatch(" / ".join(errors))
    if hint is bool:
        if not isinstance(v, bool):
            raise TypeMismatch("esperava bool")
        return v
    if hint is int:
        if not isinstance(v, int) or isinstance(v, bool):
            raise TypeMismatch("esperava int")
        return v
    if hint is float:
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            raise TypeMismatch("esperava float")
        return float(v)
    if hint is str:
        if not isinstance(v, str):
            raise TypeMismatch("esperava str")
        return v
    if hint in (Path, PurePath):
        if not isinstance(v, str):
            raise TypeMismatch("esperava caminho")
        return Path(v)
    if dataclasses.is_dataclass(hint):
        if not isinstance(v, dict) or v.get("__dc__") != hint.__name__:
            raise TypeMismatch(f"esperava {hint.__name__}")
        hints = typing.get_type_hints(hint)
        kwargs = {}
        for f in dataclasses.fields(hint):
            if f.name in v:
                kwargs[f.name] = load(v[f.name], hints.get(f.name, object), depth + 1)
            elif f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING:
                raise TypeMismatch(f"falta {f.name}")
        extra = set(v) - {f.name for f in dataclasses.fields(hint)} - {"__dc__"}
        if extra:
            raise TypeMismatch("campos a mais")
        return hint(**kwargs)
    if origin in (list, set, frozenset) or hint in (list, set):
        if not isinstance(v, list):
            raise TypeMismatch("esperava lista")
        item = args[0] if args else object
        out = [load(x, item, depth + 1) for x in v]
        return out if origin in (list, None) or hint is list else origin(out)
    if origin is tuple or hint is tuple:
        if not isinstance(v, list):
            raise TypeMismatch("esperava tupla")
        if not args:
            return tuple(_plain(x, depth + 1) for x in v)
        if len(args) == 2 and args[1] is Ellipsis:
            return tuple(load(x, args[0], depth + 1) for x in v)
        if len(args) != len(v):
            raise TypeMismatch("tupla de tamanho errado")
        return tuple(load(x, a, depth + 1) for x, a in zip(v, args))
    if origin is dict or hint is dict:
        if not isinstance(v, dict) or set(v) != {"__map__"} or not isinstance(v["__map__"], list):
            raise TypeMismatch("esperava dicionário")
        kt, vt = (args if len(args) == 2 else (object, object))
        out = {}
        for pair in v["__map__"]:
            if not isinstance(pair, list) or len(pair) != 2:
                raise TypeMismatch("mapa inválido")
            k = load(pair[0], kt, depth + 1)
            if isinstance(k, list):
                k = tuple(k)
            out[k] = load(pair[1], vt, depth + 1)
        return out
    raise TypeMismatch(f"tipo não suportado: {hint!r}")
