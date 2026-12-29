import dataclasses
from importlib import import_module
from typing import Any

_DC_KEY = "__dataclass__"
_TUPLE_KEY = "__tuple__"
_FIELDS_KEY = "fields"


def _resolve_type(ref: str) -> type:
    module, sep, qualname = ref.partition(":")
    if not sep or not module or not qualname:
        raise ValueError(f"invalid type reference: {ref!r}")
    obj: Any = import_module(module)
    for part in qualname.split("."):
        obj = getattr(obj, part)
    if not isinstance(obj, type):
        raise TypeError(f"{ref} is not a type")
    return obj


def _is_dataclass_instance(obj: Any) -> bool:
    return dataclasses.is_dataclass(obj) and not isinstance(obj, type)


def _has_initvars(cls: type) -> bool:
    return any(
        f._field_type is dataclasses._FIELD_INITVAR
        for f in cls.__dataclass_fields__.values()
    )


def _encode(value: Any, path: str, seen: set[int]) -> Any:
    if value is None or type(value) in (bool, int, float, str):
        return value
    obj_id = id(value)
    if obj_id in seen:
        raise ValueError(f"{path}: circular reference")
    seen.add(obj_id)
    try:
        if type(value) is list:
            return [_encode(v, f"{path}[{i}]", seen) for i, v in enumerate(value)]
        if type(value) is tuple:
            return {
                _TUPLE_KEY: [
                    _encode(v, f"{path}[{i}]", seen) for i, v in enumerate(value)
                ]
            }
        if type(value) is dict:
            if _DC_KEY in value or _TUPLE_KEY in value:
                raise TypeError(
                    f"{path}: dict uses reserved key {_DC_KEY!r} or {_TUPLE_KEY!r}"
                )
            out = {}
            for k, v in value.items():
                if type(k) is not str:
                    raise TypeError(
                        f"{path}: dict key {k!r} must be str, got {type(k).__name__}"
                    )
                out[k] = _encode(v, f"{path}[{k!r}]", seen)
            return out
        if _is_dataclass_instance(value):
            cls = type(value)
            if cls.__module__ == "__main__" or "<locals>" in cls.__qualname__:
                raise TypeError(
                    f"{path}: cannot serialize dataclass {cls.__module__}:{cls.__qualname__}"
                )
            ref = f"{cls.__module__}:{cls.__qualname__}"
            if _resolve_type(ref) is not cls:
                raise TypeError(f"{path}: {ref} does not resolve back to {cls!r}")
            if _has_initvars(cls):
                raise TypeError(f"{path}: cannot serialize dataclass with InitVar: {ref}")
            fields = {
                f.name: _encode(getattr(value, f.name), f"{path}.{f.name}", seen)
                for f in dataclasses.fields(cls)
                if f.init
            }
            return {_DC_KEY: ref, _FIELDS_KEY: fields}
        raise TypeError(f"{path}: unsupported argument type {type(value).__name__}")
    finally:
        seen.remove(obj_id)


def encode_args(args: dict[str, Any]) -> dict[str, Any]:
    return {k: _encode(v, k, set()) for k, v in args.items()}


def _decode(value: Any) -> Any:
    if isinstance(value, list):
        return [_decode(v) for v in value]
    if isinstance(value, dict):
        if _TUPLE_KEY in value:
            if len(value) != 1 or not isinstance(value[_TUPLE_KEY], list):
                raise ValueError(f"malformed tuple encoding: {value!r}")
            return tuple(_decode(v) for v in value[_TUPLE_KEY])
        if _DC_KEY in value:
            if set(value) != {_DC_KEY, _FIELDS_KEY} or not isinstance(
                value[_FIELDS_KEY], dict
            ):
                raise ValueError(f"malformed dataclass encoding: {value!r}")
            cls = _resolve_type(value[_DC_KEY])
            if not dataclasses.is_dataclass(cls):
                raise TypeError(f"{value[_DC_KEY]} is not a dataclass")
            return cls(**{k: _decode(v) for k, v in value[_FIELDS_KEY].items()})
        return {k: _decode(v) for k, v in value.items()}
    return value


def decode_args(raw: dict[str, Any]) -> dict[str, Any]:
    return {k: _decode(v) for k, v in raw.items()}
