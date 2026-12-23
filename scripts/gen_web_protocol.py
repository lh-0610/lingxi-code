"""从 src/ui/web_protocol.py 生成 web/src/protocol.gen.ts。改了协议就跑一遍：python scripts/gen_web_protocol.py"""
import importlib.util
import inspect
import os
import sys
import types
import typing

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
OUT = os.path.join(ROOT, "web", "src", "protocol.gen.ts")
_BASIC = {str: "string", int: "number", float: "number", bool: "boolean", type(None): "null"}


def load():
    """直接按文件加载，不经过 src.ui 包（那会把整个窗口代码带进来）。"""
    spec = importlib.util.spec_from_file_location("web_protocol", os.path.join(ROOT, "src", "ui", "web_protocol.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def members(cls):
    """类里定义的操作 / 事件，按写的顺序。"""
    return [(name, fn) for name, fn in vars(cls).items() if inspect.isfunction(fn)]


def _ts(tp) -> str:
    if tp in _BASIC:
        return _BASIC[tp]
    if typing.is_typeddict(tp):
        return tp.__name__
    origin, args = typing.get_origin(tp), typing.get_args(tp)
    if origin is typing.Literal:
        return " | ".join(f'"{a}"' if isinstance(a, str) else str(a) for a in args)
    if origin in (typing.Union, types.UnionType):
        return " | ".join(_ts(a) for a in args)
    if origin is list:
        inner = _ts(args[0])
        return f"({inner})[]" if " | " in inner and not inner.startswith("[") else f"{inner}[]"
    if origin is tuple:
        return "[" + ", ".join(_ts(a) for a in args) + "]"
    if origin is dict:
        return f"Record<{_ts(args[0])}, {_ts(args[1])}>"
    raise TypeError(f"协议里用了还不会转的类型：{tp!r}")


def generate(P=None) -> str:
    P = P or load()
    out = ["// 由 scripts/gen_web_protocol.py 从 src/ui/web_protocol.py 生成，不要手改", ""]
    for name, tp in vars(P).items():
        if not (typing.is_typeddict(tp) and tp.__name__ == name):
            continue
        out.append(f"export interface {name} {{")
        for field, hint in typing.get_type_hints(tp, include_extras=True).items():
            optional = field in tp.__optional_keys__
            if typing.get_origin(hint) is typing.NotRequired:
                hint = typing.get_args(hint)[0]
            out.append(f"  {field}{'?' if optional else ''}: {_ts(hint)};")
        out += ["}", ""]
    out.append("/** Python → 网页 */")
    out.append("export type PageOp =")
    for name, fn in members(P.PageOps):
        hints = typing.get_type_hints(fn)
        args = "".join(f", {p}: {_ts(hints[p])}" for p in inspect.signature(fn).parameters)
        out.append(f'  | [op: "{name}"{args}]')
    out[-1] += ";"
    out += ["", "/** 网页 → Python */", "export type HostEvent ="]
    for name, fn in members(P.HostEvents):
        hints = typing.get_type_hints(fn)
        fields = "".join(f"; {p}{'?' if q.default is not inspect.Parameter.empty else ''}: {_ts(hints[p])}"
                         for p, q in inspect.signature(fn).parameters.items())
        out.append(f'  | {{ t: "{name}"{fields} }}')
    out[-1] += ";"
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    with open(OUT, "w", encoding="utf-8", newline="\n") as f:
        f.write(generate())
    print("已生成", os.path.relpath(OUT, ROOT), file=sys.stderr)
