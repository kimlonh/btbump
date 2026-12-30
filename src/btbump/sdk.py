"""A static model of one SDK release, built from its source with ``ast``.

Nothing here imports the SDK, so any two releases can be compared side by side
in one process, on any machine, without installing either.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass
from functools import lru_cache
from typing import Iterator, Optional, Union

FuncNode = Union[ast.FunctionDef, ast.AsyncFunctionDef]
ROOT = "bittensor"
# Classes whose instances carry the read namespaces (sub.subnets, sub.staking, ...).
_LATE_NAMESPACES = {"SyncSnapshot"}


@dataclass(frozen=True)
class Param:
    name: str
    kind: str  # "pos" | "kw" | "posonly"
    default: Optional[str] = None  # source text; None means required
    annotation: str = ""

    @property
    def required(self) -> bool:
        return self.default is None


@dataclass(frozen=True)
class Signature:
    params: tuple[Param, ...]
    varargs: bool = False
    varkw: bool = False


# What an expression can evaluate to, for one release ---------------------------


@dataclass(frozen=True)
class Module:
    name: str


@dataclass(frozen=True, eq=False)
class Class:
    module: str
    node: ast.ClassDef

    @property
    def name(self) -> str:
        return self.node.name


@dataclass(frozen=True, eq=False)
class Func:
    module: str
    node: FuncNode
    skip: int = 0  # leading parameters that the caller does not pass (self, view)
    label: str = ""


@dataclass(frozen=True, eq=False)
class Value:
    module: str
    text: str
    annotation: Optional[ast.expr] = None


@dataclass(frozen=True, eq=False)
class Instance:
    cls: Class


@dataclass(frozen=True, eq=False)
class ListOf:
    item: object


@dataclass(frozen=True, eq=False)
class DictOf:
    item: object


class _External:
    """Something defined outside the SDK: we know nothing about it."""

    def __repr__(self) -> str:
        return "EXTERNAL"


EXTERNAL = _External()


def _top_level(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    for stmt in body:
        yield stmt
        if isinstance(stmt, ast.If):
            yield from _top_level(stmt.body)
            yield from _top_level(stmt.orelse)
        elif isinstance(stmt, ast.Try):
            yield from _top_level(stmt.body)
            for handler in stmt.handlers:
                yield from _top_level(handler.body)


def _decorators(node: Union[ast.ClassDef, FuncNode]) -> set[str]:
    names = set()
    for dec in node.decorator_list:
        target = dec.func if isinstance(dec, ast.Call) else dec
        names.add(target.attr if isinstance(target, ast.Attribute) else getattr(target, "id", ""))
    return names


class Release:
    def __init__(self, version: str, sources: dict[str, str]):
        self.version = version
        self._sources = sources
        self._modules: dict[str, str] = {}
        for path in sorted(sources):  # a .pyi sorts after its .py, so it wins
            name = path.rsplit(".", 1)[0].replace("/", ".")
            self._modules[name.removesuffix(".__init__")] = path
        self._trees: dict[str, ast.Module] = {}
        self._bindings: dict[str, dict[str, ast.AST]] = {}
        self._stars: dict[str, list[ast.ImportFrom]] = {}
        self._reads: Optional[dict[str, Func]] = None
        self._intents: Optional[dict[str, Class]] = None

    # Modules and names -------------------------------------------------------

    def has_module(self, name: str) -> bool:
        return name in self._modules

    def tree(self, module: str) -> ast.Module:
        if module not in self._trees:
            self._trees[module] = ast.parse(self._sources[self._modules[module]])
        return self._trees[module]

    def bindings(self, module: str) -> dict[str, ast.AST]:
        if module not in self._bindings:
            found: dict[str, ast.AST] = {}
            stars = []
            for stmt in _top_level(self.tree(module).body):
                if isinstance(stmt, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
                    found[stmt.name] = stmt
                elif isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name):
                            found[target.id] = stmt
                elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                    found[stmt.target.id] = stmt
                elif isinstance(stmt, (ast.Import, ast.ImportFrom)):
                    for alias in stmt.names:
                        if alias.name == "*":
                            stars.append(stmt)
                        else:
                            found[alias.asname or alias.name.split(".")[0]] = stmt
            self._bindings[module], self._stars[module] = found, stars
        return self._bindings[module]

    def _absolute(self, module: str, stmt: ast.ImportFrom) -> str:
        if not stmt.level:
            return stmt.module or ""
        is_package = "/__init__." in self._modules[module]
        parts = module.split(".")
        parts = parts[: len(parts) - stmt.level + (1 if is_package else 0)]
        return ".".join(parts + ([stmt.module] if stmt.module else []))

    def resolve(self, module: str, name: str, _seen: frozenset = frozenset()) -> object:
        """What ``module.name`` is; None when the release does not have it."""
        if not self.has_module(module) or (module, name) in _seen:
            return None
        seen = _seen | {(module, name)}
        node = self.bindings(module).get(name)
        if isinstance(node, ast.ClassDef):
            return Class(module, node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            return Func(module, node)
        if isinstance(node, ast.ImportFrom):
            source = self._absolute(module, node)
            original = next(a.name for a in node.names if (a.asname or a.name) == name)
            if source.split(".")[0] != ROOT:
                return EXTERNAL
            found = self.resolve(source, original, seen)
            if found is None and self.has_module(f"{source}.{original}"):
                return Module(f"{source}.{original}")  # from . import submodule
            return found
        if isinstance(node, ast.Import):
            alias = next(a for a in node.names if (a.asname or a.name.split(".")[0]) == name)
            target = alias.name if alias.asname else alias.name.split(".")[0]
            return Module(target) if self.has_module(target) else EXTERNAL
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            if isinstance(node.value, ast.Name) and node.value.id != name:
                target = self.resolve(module, node.value.id, seen)
                if target is not None:
                    return target
            annotation = node.annotation if isinstance(node, ast.AnnAssign) else None
            text = ast.unparse(node.value) if node.value else ""
            return Value(module, text, annotation)
        if self.has_module(f"{module}.{name}"):
            return Module(f"{module}.{name}")
        for star in self._stars[module]:
            source = self._absolute(module, star)
            if source.split(".")[0] == ROOT and not name.startswith("_"):
                found = self.resolve(source, name, seen)
                if found is not None:
                    return found
        if module == ROOT:  # v11 adds every registered intent to the package at import
            return next((c for c in self.intents().values() if c.name == name), None)
        return None

    # Registries --------------------------------------------------------------

    def _submodules(self, package: str) -> list[str]:
        return [m for m in self._modules if m.startswith(package + ".")]

    def reads(self) -> dict[str, Func]:
        """``client.read("name")`` and ``btcli query name``."""
        if self._reads is None:
            self._reads = {}
            for module in self._submodules(f"{ROOT}.reads"):
                for stmt in self.tree(module).body:
                    if not isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        continue
                    for dec in stmt.decorator_list:
                        if (
                            isinstance(dec, ast.Call)
                            and getattr(dec.func, "id", "") == "read"
                            and dec.args
                            and isinstance(dec.args[0], ast.Constant)
                        ):
                            name = dec.args[0].value
                            self._reads[name] = Func(module, stmt, 1, f'read("{name}")')
            self._reads.update(self._reads_from_stub(self._reads))
        return self._reads

    def _reads_from_stub(self, known: dict[str, Func]) -> dict[str, Func]:
        """Reads that are registered in a loop or by a helper have no ``@read`` to find.

        The typed stub lists every read, next to the hand-written methods. What is in
        the stub and not in ``namespaces.py`` is therefore a registered read.
        """
        source = self._sources.get(f"{ROOT}/namespaces.py")
        if source is None or f"{ROOT}/namespaces.pyi" not in self._sources:
            return {}
        by_hand = {
            stmt.name: {m.name for m in stmt.body if isinstance(m, ast.AsyncFunctionDef)}
            for stmt in ast.parse(source).body
            if isinstance(stmt, ast.ClassDef)
        }
        out = {}
        for cls in self.namespaces().values():
            for stmt in cls.node.body:
                if (
                    isinstance(stmt, ast.AsyncFunctionDef)
                    and stmt.name not in by_hand.get(cls.name, set())
                    and stmt.name not in known
                ):
                    out[stmt.name] = Func(cls.module, _without_block(stmt), 1, f'read("{stmt.name}")')
        return out

    def intents(self) -> dict[str, Class]:
        """``bt.AddStake(...)``, ``execute_tool("add_stake")`` and ``btcli tx add-stake``."""
        if self._intents is None:
            self._intents = {}
            for module in self._submodules(f"{ROOT}.intents"):
                for stmt in self.tree(module).body:
                    if isinstance(stmt, ast.ClassDef) and "register" in _decorators(stmt):
                        op = self.class_attrs(Class(module, stmt)).get("op")
                        if op:
                            self._intents[ast.literal_eval(op)] = Class(module, stmt)
        return self._intents

    @lru_cache(maxsize=None)
    def namespaces(self) -> dict[str, Class]:
        """Read namespaces by attribute name, from ``Client.__init__``."""
        client = self.resolve(ROOT, "Client")
        out = {}
        if isinstance(client, Class) and self.has_module(f"{ROOT}.namespaces"):
            for name, value in self._init_attrs(client).items():
                target = value.func if isinstance(value, ast.Call) else None
                if isinstance(target, ast.Name):
                    found = self.resolve(f"{ROOT}.namespaces", target.id)
                    if isinstance(found, Class):
                        out[name] = found
        return out

    # Classes -----------------------------------------------------------------

    def bases(self, cls: Class) -> list[object]:
        out = []
        for base in cls.node.bases:
            if isinstance(base, ast.Subscript):
                base = base.value
            out.append(self._annotation_target(cls.module, base) or EXTERNAL)
        return out

    def mro(self, cls: Class) -> list[Class]:
        out, queue, seen = [], [cls], set()
        while queue:
            current = queue.pop(0)
            key = (current.module, current.name)
            if key in seen:
                continue
            seen.add(key)
            out.append(current)
            queue.extend(b for b in self.bases(current) if isinstance(b, Class))
        return out

    def _init_attrs(self, cls: Class) -> dict[str, ast.expr]:
        out: dict[str, ast.expr] = {}
        for stmt in cls.node.body:
            if isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__":
                for node in ast.walk(stmt):
                    targets = (
                        node.targets
                        if isinstance(node, ast.Assign)
                        else [node.target]
                        if isinstance(node, ast.AnnAssign)
                        else []
                    )
                    for target in targets:
                        for leaf in target.elts if isinstance(target, ast.Tuple) else [target]:
                            if (
                                isinstance(leaf, ast.Attribute)
                                and getattr(leaf.value, "id", "") == "self"
                                and node.value is not None
                            ):
                                out[leaf.attr] = node.value
        return out

    def class_attrs(self, cls: Class) -> dict[str, str]:
        """Plain class attributes with their source text, nearest class first."""
        out: dict[str, str] = {}
        for owner in self.mro(cls):
            for stmt in owner.node.body:
                if isinstance(stmt, ast.Assign):
                    for target in stmt.targets:
                        if isinstance(target, ast.Name):
                            out.setdefault(target.id, ast.unparse(stmt.value))
                elif isinstance(stmt, ast.AnnAssign) and stmt.value is not None:
                    out.setdefault(stmt.target.id, ast.unparse(stmt.value))  # type: ignore[union-attr]
        return out

    def member(self, cls: Class, name: str, on_instance: bool = True) -> object:
        """Attribute ``name`` of a class or its instance; None when it has none."""
        for owner in self.mro(cls):
            for stmt in reversed(owner.node.body):
                if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name == name:
                    decorators = _decorators(stmt)
                    if decorators & {"property", "cached_property"}:
                        return self.annotation_type(owner.module, stmt.returns) or EXTERNAL
                    bound = on_instance or "classmethod" in decorators
                    skip = 1 if bound and "staticmethod" not in decorators else 0
                    return Func(owner.module, stmt, skip, f"{cls.name}.{name}")
                if isinstance(stmt, ast.ClassDef) and stmt.name == name:
                    return Class(owner.module, stmt)
                if isinstance(stmt, ast.AnnAssign) and getattr(stmt.target, "id", "") == name:
                    if on_instance:
                        annotation = ast.unparse(stmt.annotation)
                        if "_SyncNamespace" in annotation and name in self.namespaces():
                            return Instance(self.namespaces()[name])
                        return self.annotation_type(owner.module, stmt.annotation) or Value(
                            owner.module, "", stmt.annotation
                        )
                    text = ast.unparse(stmt.value) if stmt.value else ""
                    return Value(owner.module, text, stmt.annotation)
                if isinstance(stmt, ast.Assign) and any(getattr(t, "id", "") == name for t in stmt.targets):
                    if isinstance(stmt.value, ast.Name):
                        return self.member(cls, stmt.value.id, on_instance) or EXTERNAL
                    return Value(owner.module, ast.unparse(stmt.value))
            if on_instance:
                value = self._init_attrs(owner).get(name)
                if value is not None:
                    if isinstance(value, ast.Call):
                        target = getattr(value.func, "id", getattr(value.func, "attr", ""))
                        if target == "_SyncNamespace" or target in {
                            c.name for c in self.namespaces().values()
                        }:
                            if name in self.namespaces():
                                return Instance(self.namespaces()[name])
                        found = self._annotation_target(owner.module, value.func)
                        if isinstance(found, Class):
                            return Instance(found)
                    return EXTERNAL
        if on_instance and cls.name in _LATE_NAMESPACES and name in self.namespaces():
            return Instance(self.namespaces()[name])
        return None

    # Annotations -------------------------------------------------------------

    def _annotation_target(self, module: str, node: ast.expr) -> object:
        if isinstance(node, ast.Name):
            return self.resolve(module, node.id)
        if isinstance(node, ast.Attribute):
            owner = self._annotation_target(module, node.value)
            if isinstance(owner, Module):
                return self.resolve(owner.name, node.attr)
        return None

    def annotation_type(self, module: str, node: Optional[ast.expr]) -> object:
        """The value an annotation describes, or None when we cannot tell."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            return self._only(module, [node.left, node.right])
        if isinstance(node, ast.Subscript):
            head = getattr(node.value, "id", getattr(node.value, "attr", "")).lower()
            args = node.slice.elts if isinstance(node.slice, ast.Tuple) else [node.slice]
            if head in ("optional", "union"):
                return self._only(module, args)
            if head in ("list", "sequence", "iterable", "iterator", "asynciterator"):
                item = self.annotation_type(module, args[0])
                return ListOf(item) if item else None
            if head in ("dict", "mapping") and len(args) == 2:
                item = self.annotation_type(module, args[1])
                return DictOf(item) if item else None
            if head in ("awaitable", "classvar", "annotated"):
                return self.annotation_type(module, args[0])
            if head in ("generator", "coroutine"):
                return self.annotation_type(module, args[-1])
            return None
        if isinstance(node, (ast.Name, ast.Attribute)):
            found = self._annotation_target(module, node)
            if isinstance(found, Class):
                return Instance(found)
        return None

    def _only(self, module: str, nodes: list[ast.expr]) -> object:
        rest = [n for n in nodes if not (isinstance(n, ast.Constant) and n.value is None)]
        return self.annotation_type(module, rest[0]) if len(rest) == 1 else None

    # Calls -------------------------------------------------------------------

    def signature(self, target: object) -> Optional[Signature]:
        """How to call ``target``; None when we cannot tell."""
        if isinstance(target, Func):
            return _function_signature(target.node, target.skip)
        if isinstance(target, Class):
            return self._constructor(target)
        return None

    def _constructor(self, cls: Class) -> Optional[Signature]:
        for owner in self.mro(cls):
            for stmt in owner.node.body:
                if isinstance(stmt, ast.FunctionDef) and stmt.name == "__init__":
                    return _function_signature(stmt, 1)
            if "dataclass" in _decorators(owner.node):
                return self._dataclass_signature(owner)
            if any(getattr(b, "id", getattr(b, "attr", "")) == "NamedTuple" for b in owner.node.bases):
                return Signature(tuple(_fields(owner.node)))
        return None

    def _dataclass_signature(self, cls: Class) -> Optional[Signature]:
        fields: dict[str, Param] = {}
        for owner in reversed(self.mro(cls)):
            if "dataclass" in _decorators(owner.node):
                kw_only = any(
                    isinstance(d, ast.Call)
                    and any(k.arg == "kw_only" and ast.unparse(k.value) == "True" for k in d.keywords)
                    for d in owner.node.decorator_list
                )
                for param in _fields(owner.node, kw_only):
                    fields[param.name] = param
        ordered = [p for p in fields.values() if p.kind != "kw"]
        ordered += [p for p in fields.values() if p.kind == "kw"]
        return Signature(tuple(ordered))

    def returns(self, target: object) -> object:
        if isinstance(target, Class):
            return Instance(target)
        if isinstance(target, Func):
            return self.annotation_type(target.module, target.node.returns)
        return None

    def entered(self, instance: Instance) -> object:
        """What ``with x as y`` / ``async with x as y`` binds."""
        for name in ("__aenter__", "__enter__"):
            found = self.member(instance.cls, name)
            if isinstance(found, Func):
                return self.returns(found) or instance
        return instance


def _without_block(node: ast.AsyncFunctionDef) -> ast.AsyncFunctionDef:
    """The namespace wrapper adds a keyword-only ``block=`` that the read does not take."""
    args = node.args
    kept = [(a, d) for a, d in zip(args.kwonlyargs, args.kw_defaults) if a.arg != "block"]
    clean = ast.arguments(
        posonlyargs=args.posonlyargs, args=args.args, vararg=args.vararg, kwarg=args.kwarg,
        defaults=args.defaults, kwonlyargs=[a for a, _ in kept], kw_defaults=[d for _, d in kept],
    )  # fmt: skip
    return ast.AsyncFunctionDef(
        name=node.name, args=clean, body=node.body, decorator_list=[], returns=node.returns
    )


def _fields(node: ast.ClassDef, kw_only: bool = False) -> Iterator[Param]:
    for stmt in node.body:
        if not isinstance(stmt, ast.AnnAssign) or not isinstance(stmt.target, ast.Name):
            continue
        annotation = ast.unparse(stmt.annotation)
        if annotation.strip("'\"").startswith(("ClassVar", "typing.ClassVar")):
            continue
        if annotation.endswith("KW_ONLY"):
            kw_only = True
            continue
        default, this_kw = None, kw_only
        if stmt.value is not None:
            default = ast.unparse(stmt.value)
            if isinstance(stmt.value, ast.Call) and default.startswith(("field(", "dataclasses.field(")):
                options = {k.arg: ast.unparse(k.value) for k in stmt.value.keywords}
                if options.get("init") == "False":
                    continue
                this_kw = options.get("kw_only", str(kw_only)) == "True"
                default = options.get("default") or options.get("default_factory")
        yield Param(stmt.target.id, "kw" if this_kw else "pos", default, annotation)


def _function_signature(node: FuncNode, skip: int) -> Signature:
    args = node.args
    positional = [(a, "posonly") for a in args.posonlyargs] + [(a, "pos") for a in args.args]
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    params = [
        Param(a.arg, kind, ast.unparse(d) if d else None, _text(a.annotation) or "")
        for (a, kind), d in zip(positional, defaults)
    ][skip:]
    params += [
        Param(a.arg, "kw", ast.unparse(d) if d else None, _text(a.annotation) or "")
        for a, d in zip(args.kwonlyargs, args.kw_defaults)
    ]
    return Signature(tuple(params), args.vararg is not None, args.kwarg is not None)


def _text(node: Optional[ast.expr]) -> Optional[str]:
    if node is None:
        return None
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value if node.value.isidentifier() else repr(node.value)
    return ast.unparse(node)
