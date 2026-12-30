"""Does one particular call, as written, still mean the same thing?"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from typing import Optional

from .sdk import Class, Func, Release, Signature, Value

BREAK, WARN, NOTE = "break", "warn", "note"
# Intent attributes that decide who signs, and which chain call is sent.
INTENT_ATTRS = ("signer", "origin", "wraps", "mev_shield_default", "mev_shield_required")


@dataclass(frozen=True)
class Call:
    positional: int
    keywords: tuple[str, ...]
    star: bool = False  # *args or **kwargs at the call site

    @staticmethod
    def of(node: ast.Call) -> "Call":
        return Call(
            sum(not isinstance(a, ast.Starred) for a in node.args),
            tuple(k.arg for k in node.keywords if k.arg),
            any(isinstance(a, ast.Starred) for a in node.args) or any(k.arg is None for k in node.keywords),
        )


def bind(signature: Signature, call: Call) -> tuple[dict[str, str], list[str]]:
    """Bind a call like Python does: ({parameter: how it was passed}, errors)."""
    bound: dict[str, str] = {}
    errors: list[str] = []
    slots = [p for p in signature.params if p.kind != "kw"]
    for index in range(call.positional):
        if index < len(slots):
            bound[slots[index].name] = f"position {index + 1}"
        elif not signature.varargs:
            errors.append(
                f"takes {len(slots)} positional argument{'s' * (len(slots) != 1)}, "
                f"this call passes {call.positional}"
            )
            break
    by_name = {p.name: p for p in signature.params if p.kind != "posonly"}
    for name in call.keywords:
        if name in bound and name in by_name:
            errors.append(f"got two values for `{name}`")
        elif name in by_name:
            bound[name] = "keyword"
        elif not signature.varkw:
            errors.append(f"no longer accepts `{name}=`")
    if not call.star:
        missing = [p.name for p in signature.params if p.required and p.name not in bound]
        if missing:
            errors.append("now requires " + ", ".join(f"`{m}`" for m in missing))
    return bound, errors


def compare_call(
    old: Release, new: Release, before: object, after: object, call: Call
) -> list[tuple[str, str]]:
    """Changes that affect this call, as (severity, message)."""
    old_sig, new_sig = old.signature(before), new.signature(after)
    out: list[tuple[str, str]] = []
    if old_sig and new_sig:
        old_bound, old_errors = bind(old_sig, call)
        new_bound, new_errors = bind(new_sig, call)
        if old_errors:
            return []  # it did not work before either: not something this upgrade did
        if new_errors:
            return [(BREAK, "; ".join(new_errors))]
        old_slots = {how: name for name, how in old_bound.items() if how != "keyword"}
        new_slots = {how: name for name, how in new_bound.items() if how != "keyword"}
        for how, name in old_slots.items():
            if how in new_slots and new_slots[how] != name:
                out.append((WARN, f"{how} was `{name}`, it now sets `{new_slots[how]}`"))
        old_params = {p.name: p for p in old_sig.params}
        for param in new_sig.params:
            earlier = old_params.get(param.name)
            if earlier is None:
                if param.name not in new_bound and param.default not in (None, "None", "False"):
                    level = WARN if isinstance(after, Class) else NOTE
                    out.append((level, f"has a new parameter `{param.name}`, set to {param.default} here"))
                continue
            if param.name not in new_bound and param.name not in old_bound:
                if not call.star and earlier.default != param.default:
                    out.append(
                        (WARN, f"default of `{param.name}` changed: {earlier.default} -> {param.default}")
                    )
            elif _plain(earlier.annotation) != _plain(param.annotation):
                out.append(
                    (NOTE, f"type of `{param.name}` changed: {earlier.annotation} -> {param.annotation}")
                )
    if isinstance(before, Func) and isinstance(after, Func):
        was, now = _returns(before), _returns(after)
        if was != now and was and now:
            out.append((WARN, f"returns `{now}`, it was `{was}`"))
        if type(before.node) is not type(after.node):
            word = "async" if isinstance(after.node, ast.AsyncFunctionDef) else "not async"
            out.append((WARN, f"is now {word}"))
    if isinstance(before, Class) and isinstance(after, Class):
        old_attrs, new_attrs = old.class_attrs(before), new.class_attrs(after)
        if "op" in old_attrs:
            for name in INTENT_ATTRS:
                was, now = old_attrs.get(name), new_attrs.get(name)
                if was != now and not (was is None and now in ("False", "None", "()")):
                    out.append((WARN, _attr_change(name, was, now)))
    out += compare_docs(before, after)
    return out


def _attr_change(name: str, was: Optional[str], now: Optional[str]) -> str:
    if name == "wraps" and was and now:
        try:
            old_calls, new_calls = ([".".join(c) for c in ast.literal_eval(t)] for t in (was, now))
        except (ValueError, TypeError):
            return "the chain calls it sends changed"
        gone = [c for c in old_calls if c not in new_calls]
        added = [c for c in new_calls if c not in old_calls]
        if gone and added:
            return f"now sends {', '.join(added)} instead of {', '.join(gone)}"
        if added:
            return f"can now also send {', '.join(added)}"
        return f"no longer sends {', '.join(gone)}" if gone else "lists its chain calls in another order"
    if name.startswith("mev_shield"):
        what = "on by default" if name == "mev_shield_default" else "required"
        return f"MEV shield (encrypted submission) is {what if now == 'True' else 'no longer ' + what}"
    return f"`{name}` changed: {was} -> {now}"


def compare_value(before: object, after: object) -> list[tuple[str, str]]:
    if isinstance(before, Value) and isinstance(after, Value):
        if before.text != after.text and before.text and after.text and len(before.text) < 200:
            return [(WARN, f"value changed: {before.text} -> {_short(after.text)}")]
    return []


def compare_docs(before: object, after: object) -> list[tuple[str, str]]:
    was, now = _doc(before), _doc(after)
    if was == now or not now:
        return []
    if "deprecated" in now.lower() and "deprecated" not in was.lower():
        line = next(x for x in now.splitlines() if "deprecated" in x.lower())
        return [(WARN, f"now documented as deprecated: {line.strip()}")]
    return [(NOTE, "its documentation changed; the behaviour it describes may have too")]


def _doc(target: object) -> str:
    node = getattr(target, "node", None)
    text = ast.get_docstring(node) if node is not None else ""
    return " ".join((text or "").split(" "))


def _returns(func: Func) -> Optional[str]:
    return _plain(ast.unparse(func.node.returns)) if func.node.returns else None


def _plain(annotation: str) -> str:
    return annotation.replace("'", "").replace('"', "")


def _short(text: str) -> str:
    return text if len(text) < 120 else text[:117] + "..."
