"""Follow SDK objects through a program, in two releases at the same time.

Every expression evaluates to a pair: what it is in the old release and what it
is in the new one. Where the old side is known and the new side is missing or
bound differently, that line is affected by the upgrade.
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Iterator, Optional

from .compare import BREAK, WARN, Call, compare_call, compare_value
from .sdk import EXTERNAL, ROOT, Class, DictOf, Func, Instance, ListOf, Module, Release

SKIP_DIRS = {".git", ".hg", ".venv", "venv", "env", "node_modules", "__pycache__", "build", "dist",
             ".tox", ".nox", "site-packages", ".mypy_cache", ".ruff_cache"}  # fmt: skip
SHELL_SUFFIXES = {".sh", ".bash", ".zsh", ".yml", ".yaml"}
SHELL_NAMES = {"Makefile", "Dockerfile", "justfile", "Justfile", "Procfile"}
IGNORE = "btbump: ignore"
# An unannotated parameter with one of these names is taken to be a Subtensor.
ASSUMED = {"subtensor", "async_subtensor"}


@dataclass(frozen=True, order=True)
class Finding:
    path: str
    line: int
    column: int
    severity: str
    symbol: str
    message: str
    code: str = ""
    assumed: bool = False


@dataclass
class Report:
    findings: list[Finding]
    checked: int = 0  # SDK uses that were resolved in the old release
    unresolved: int = 0  # uses of the SDK that we could not follow
    files: int = 0
    skipped: tuple[str, ...] = ()  # files that do not parse

    def count(self, severity: str) -> int:
        return sum(f.severity == severity for f in self.findings)


@dataclass(frozen=True, eq=False)
class Pair:
    old: object
    new: object
    label: str
    assumed: bool = False


@dataclass(frozen=True, eq=False)
class Local:
    """A function in the scanned file, or a method of one of its classes."""

    node: ast.AST
    self_ref: Optional["SelfRef"] = None


@dataclass(frozen=True, eq=False)
class SelfRef:
    attrs: dict


class FileScanner:
    def __init__(self, old: Release, new: Release, path: str, source: str):
        self.old, self.new, self.path = old, new, path
        self.lines = source.splitlines()
        self.tree = ast.parse(source)
        self.findings: dict[tuple, Finding] = {}
        self.checked: set[tuple] = set()
        self.unresolved: set[tuple] = set()
        self.quiet = 0
        self.guards = 0
        self._inferring: set[int] = set()

    def run(self) -> None:
        self.block(self.tree.body, {})

    # Reporting ---------------------------------------------------------------

    def report(self, node: ast.AST, pair: Pair, severity: str, message: str) -> None:
        if self.quiet:
            return
        text = self.lines[node.lineno - 1] if node.lineno <= len(self.lines) else ""
        if IGNORE in text:
            return
        if self.guards and severity == BREAK:
            severity, message = WARN, message + " (inside try/except, so it may be handled)"
        finding = Finding(self.path, node.lineno, node.col_offset + 1, severity, pair.label,
                          message, text.strip(), pair.assumed)  # fmt: skip
        self.findings.setdefault((node.lineno, pair.label, message), finding)

    def seen(self, node: ast.AST, resolved: bool) -> None:
        if not self.quiet:
            place = (node.lineno, node.col_offset, getattr(node, "end_col_offset", 0), type(node))
            (self.checked if resolved else self.unresolved).add(place)

    # Statements --------------------------------------------------------------

    def block(self, body: Iterable[ast.stmt], env: dict) -> None:
        for stmt in body:
            self.statement(stmt, env)

    def statement(self, stmt: ast.stmt, env: dict) -> None:
        if isinstance(stmt, ast.Import):
            for alias in stmt.names:
                if alias.name.split(".")[0] == ROOT:
                    if alias.name != ROOT:
                        self.import_module(stmt, alias.name)
                    bound = alias.name if alias.asname else ROOT
                    env[alias.asname or ROOT] = self.module(bound)
                else:
                    env.pop(alias.asname or alias.name.split(".")[0], None)
        elif isinstance(stmt, ast.ImportFrom):
            self.import_from(stmt, env)
        elif isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
            for dec in stmt.decorator_list:
                self.eval(dec, env)
            env[stmt.name] = Local(stmt)
            self.function(stmt, env)
        elif isinstance(stmt, ast.ClassDef):
            self.class_body(stmt, env)
        elif isinstance(stmt, ast.Assign):
            value = self.eval(stmt.value, env)
            for target in stmt.targets:
                self.assign(target, value, env)
        elif isinstance(stmt, ast.AnnAssign):
            value = self.eval(stmt.value, env) if stmt.value else None
            self.assign(stmt.target, value or self.annotated(stmt.annotation, env), env)
        elif isinstance(stmt, (ast.For, ast.AsyncFor)):
            self.assign(stmt.target, self.item(self.eval(stmt.iter, env)), env)
            self.block(stmt.body, env)
            self.block(stmt.orelse, env)
        elif isinstance(stmt, (ast.With, ast.AsyncWith)):
            for item in stmt.items:
                value = self.eval(item.context_expr, env)
                if item.optional_vars is not None:
                    self.assign(item.optional_vars, self.enter(value), env)
            self.block(stmt.body, env)
        elif isinstance(stmt, ast.Try):
            guarded = any(_handles_missing(h) for h in stmt.handlers)
            self.guards += guarded
            self.block(stmt.body, env)
            self.guards -= guarded
            for handler in stmt.handlers:
                if handler.type is not None:
                    self.eval(handler.type, env)
                self.block(handler.body, env)
            self.block(stmt.orelse, env)
            self.block(stmt.finalbody, env)
        else:  # If, While, Return, Expr, Raise, Match, ...
            for _, value in ast.iter_fields(stmt):
                for child in value if isinstance(value, list) else [value]:
                    if isinstance(child, ast.stmt):
                        self.statement(child, env)
                    elif isinstance(child, ast.match_case):
                        self.block(child.body, env)
                    elif isinstance(child, ast.expr):
                        self.eval(child, env)

    def module(self, name: str) -> Pair:
        def side(release: Release) -> object:
            return Module(name) if release.has_module(name) else None

        return Pair(side(self.old), side(self.new), name)

    def import_module(self, node: ast.stmt, name: str) -> bool:
        pair = self.module(name)
        self.seen(node, pair.old is not None)
        if pair.old is not None and pair.new is None:
            self.report(node, pair, BREAK, "module was removed")
            return False
        return True

    def import_from(self, stmt: ast.ImportFrom, env: dict) -> None:
        module = stmt.module or ""
        ours = not stmt.level and module.split(".")[0] == ROOT
        if ours and not self.import_module(stmt, module):
            return
        for alias in stmt.names:
            name = alias.asname or alias.name
            if not ours:
                env.pop(name, None)
            elif alias.name != "*":
                env[name] = self.attribute(self.module(module), alias.name, alias)

    def function(self, node: ast.AST, env: dict, self_ref: Optional[SelfRef] = None) -> None:
        inner = dict(env)
        args = node.args
        named = args.posonlyargs + args.args + args.kwonlyargs
        for index, arg in enumerate(named):
            value = self.annotated(arg.annotation, env)
            if index == 0 and self_ref is not None:
                value = self_ref
            elif value is None and arg.annotation is None and arg.arg in ASSUMED:
                value = self.instance("Subtensor", assumed=True)
            inner[arg.arg] = value
        for extra in (args.vararg, args.kwarg):
            if extra:
                inner[extra.arg] = None
        for default in args.defaults + [d for d in args.kw_defaults if d]:
            self.eval(default, env)
        self.block(node.body, inner)

    def class_body(self, node: ast.ClassDef, env: dict) -> None:
        for expr in node.bases + [k.value for k in node.keywords] + node.decorator_list:
            self.eval(expr, env)
        env[node.name] = None
        ref = SelfRef({})
        methods = [s for s in node.body if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef))]
        ref.attrs.update({m.name: Local(m, ref) for m in methods})
        self.quiet += 1  # learn what self.x is before reading the methods that use it
        for stmt in node.body:
            if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name):
                ref.attrs[stmt.target.id] = self.annotated(stmt.annotation, env)
        for _ in range(2):
            for method in methods:
                self.function(method, env, ref)
        self.quiet -= 1
        inner = dict(env)
        for stmt in node.body:
            if stmt in methods:
                static = any(getattr(d, "id", "") == "staticmethod" for d in stmt.decorator_list)
                self.function(stmt, env, None if static else ref)
            else:
                self.statement(stmt, inner)

    def assign(self, target: ast.expr, value: object, env: dict) -> None:
        if isinstance(target, ast.Name):
            env[target.id] = value
        elif isinstance(target, ast.Attribute):
            owner = self.eval(target.value, env)
            if isinstance(owner, SelfRef) and value is not None:
                owner.attrs[target.attr] = value
        elif isinstance(target, (ast.Tuple, ast.List)):
            values = value if isinstance(value, tuple) else (None,) * len(target.elts)
            values += (None,) * (len(target.elts) - len(values))
            for leaf, item in zip(target.elts, values):
                self.assign(leaf, item, env)
        elif isinstance(target, ast.Starred):
            self.assign(target.value, None, env)
        elif isinstance(target, ast.Subscript):
            self.eval(target.value, env)
            self.eval(target.slice, env)

    # Types -------------------------------------------------------------------

    def instance(self, name: str, assumed: bool = False) -> Optional[Pair]:
        sides = [r.resolve(ROOT, name) for r in (self.old, self.new)]
        if not isinstance(sides[0], Class):
            return None
        return Pair(*(Instance(s) if isinstance(s, Class) else None for s in sides), name, assumed)

    def annotated(self, node: Optional[ast.expr], env: dict) -> Optional[Pair]:
        """The value a type annotation in the scanned file stands for."""
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            try:
                node = ast.parse(node.value, mode="eval").body
            except SyntaxError:
                return None
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr):
            sides = [node.left, node.right]
            found = [s for s in sides if not (isinstance(s, ast.Constant) and s.value is None)]
            return self.annotated(found[0], env) if len(found) == 1 else None
        if isinstance(node, ast.Subscript):
            if getattr(node.value, "id", getattr(node.value, "attr", "")) == "Optional":
                return self.annotated(node.slice, env)
            return None
        if isinstance(node, (ast.Name, ast.Attribute)):
            pair = self.eval(node, env)
            if isinstance(pair, Pair) and isinstance(pair.old, Class):
                new = Instance(pair.new) if isinstance(pair.new, Class) else None
                return Pair(Instance(pair.old), new, pair.label, pair.assumed)
        return None

    def each(self, value: object, change) -> Optional[Pair]:
        if not isinstance(value, Pair):
            return None
        old, new = change(value.old), change(value.new)
        return Pair(old, new, value.label, value.assumed) if old is not None else None

    def item(self, value: object) -> Optional[Pair]:
        return self.each(value, lambda v: v.item if isinstance(v, ListOf) else None)

    def enter(self, value: object) -> object:
        if not isinstance(value, Pair):
            return value
        sides = [
            release.entered(v) if isinstance(v, Instance) else v
            for release, v in ((self.old, value.old), (self.new, value.new))
        ]
        return Pair(*sides, value.label, value.assumed)

    # Expressions -------------------------------------------------------------

    def eval(self, node: Optional[ast.expr], env: dict) -> object:
        if node is None:
            return None
        if isinstance(node, ast.Name):
            return env.get(node.id)
        if isinstance(node, ast.Attribute):
            owner = self.eval(node.value, env)
            if isinstance(owner, SelfRef):
                found = owner.attrs.get(node.attr)
                if isinstance(found, Local) and _is_property(found.node):
                    return self.local_return(found, env)
                return found
            return self.attribute(owner, node.attr, node) if isinstance(owner, Pair) else None
        if isinstance(node, ast.Call):
            return self.call(node, env)
        if isinstance(node, ast.Await):
            return self.enter_awaited(self.eval(node.value, env))
        if isinstance(node, ast.NamedExpr):
            value = self.eval(node.value, env)
            self.assign(node.target, value, env)
            return value
        if isinstance(node, ast.IfExp):
            self.eval(node.test, env)
            return self.eval(node.body, env) or self.eval(node.orelse, env)
        if isinstance(node, ast.BoolOp):
            values = [self.eval(v, env) for v in node.values]
            return next((v for v in values if v is not None), None)
        if isinstance(node, (ast.Tuple, ast.List)):
            return tuple(self.eval(e, env) for e in node.elts)
        if isinstance(node, ast.Subscript):
            owner = self.eval(node.value, env)
            self.eval(node.slice, env)
            if isinstance(node.slice, ast.Slice):
                return owner
            return self.each(owner, lambda v: v.item if isinstance(v, (ListOf, DictOf)) else None)
        if isinstance(node, (ast.ListComp, ast.SetComp, ast.GeneratorExp, ast.DictComp)):
            inner = dict(env)
            for gen in node.generators:
                self.assign(gen.target, self.item(self.eval(gen.iter, inner)), inner)
                for test in gen.ifs:
                    self.eval(test, inner)
            if isinstance(node, ast.DictComp):
                self.eval(node.key, inner)
                return self.each(self.eval(node.value, inner), lambda v: DictOf(v) if v else None)
            return self.each(self.eval(node.elt, inner), lambda v: ListOf(v) if v else None)
        if isinstance(node, ast.Lambda):
            self.eval(node.body, {**env, **{a.arg: None for a in node.args.args}})
            return None
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                self.eval(child, env)
        return None

    def enter_awaited(self, value: object) -> object:
        """``await bt.Subtensor()`` gives the async client; other awaits change nothing here."""
        if not isinstance(value, Pair):
            return value
        sides = []
        for release, v in ((self.old, value.old), (self.new, value.new)):
            if isinstance(v, Instance) and isinstance(release.member(v.cls, "__await__"), Func):
                v = release.entered(v)
            sides.append(v)
        return Pair(*sides, value.label, value.assumed)

    def attribute(self, owner: Pair, name: str, node: ast.AST) -> Optional[Pair]:
        label = f"{owner.label}.{name}"
        if isinstance(owner.old, DictOf) and name in ("values", "get", "items", "pop"):
            return Pair(owner.old, owner.new, label, owner.assumed)
        old = _attribute(self.old, owner.old, name)
        new = _attribute(self.new, owner.new, name)
        if isinstance(owner.old, (Module, Class, Instance)):
            self.seen(node, old is not None)
        if old is None:
            return None
        pair = Pair(old, new, label, owner.assumed)
        if new is None and owner.new is not None and owner.new is not EXTERNAL:
            hint = self.hint(owner.new, name)
            self.report(node, pair, BREAK, "was removed" + (f"; {hint}" if hint else ""))
        for severity, message in compare_value(old, new):
            self.report(node, pair, severity, message)
        return pair

    def hint(self, owner: object, name: str) -> str:
        """Point at the namespace that has a read of the same name, if there is one."""
        spaces = self.new.namespaces()
        if isinstance(owner, Instance) and (
            owner.cls in spaces.values() or self.new.member(owner.cls, "subnets") is not None
        ):
            for namespace, cls in spaces.items():
                for candidate in (name, name.removeprefix("get_")):
                    if self.new.member(cls, candidate) is not None:
                        return f"`{namespace}.{candidate}` exists in {self.new.version}"
        return ""

    def call(self, node: ast.Call, env: dict) -> object:
        func = self.eval(node.func, env)
        for arg in node.args:
            self.eval(arg.value if isinstance(arg, ast.Starred) else arg, env)
        for keyword in node.keywords:
            self.eval(keyword.value, env)
        if isinstance(func, Local):
            return self.local_return(func, env)
        if not isinstance(func, Pair):
            return self.builtin(node, env)
        if isinstance(func.old, DictOf):
            method = func.label.rsplit(".", 1)[1]
            if method == "values":
                return self.each(func, lambda v: ListOf(v.item) if isinstance(v, DictOf) else None)
            if method in ("get", "pop"):
                return self.each(func, lambda v: v.item if isinstance(v, DictOf) else None)
            return None
        call, before, after, label = Call.of(node), func.old, func.new, func.label
        named = self.by_name(node, func)
        if named is not None:
            call, before, after, label = named
            if before is None:
                return None
            if after is None:
                pair = Pair(before, None, label, func.assumed)
                self.report(node, pair, BREAK, "was removed")
                return None
        pair = Pair(before, after, label, func.assumed)
        if after is not None:
            for severity, message in compare_call(self.old, self.new, before, after, call):
                self.report(node, pair, severity, message)
        old = self.old.returns(before)
        new = self.new.returns(after) if after is not None else None
        return Pair(old, new, _short_label(old, label), func.assumed) if old is not None else None

    def by_name(self, node: ast.Call, func: Pair):
        """``client.read("tempo", netuid=1)`` and ``execute_tool("transfer", {...})``."""
        method = func.label.rsplit(".", 1)[-1]
        if (
            method not in ("read", "execute_tool")
            or not isinstance(func.old, Func)
            or not node.args
            or not isinstance(node.args[0], ast.Constant)
            or not isinstance(node.args[0].value, str)
        ):
            return None
        name = node.args[0].value
        if method == "read":
            plain = Call.of(node)
            call = Call(0, tuple(k for k in plain.keywords if k != "block"), plain.star)
            return call, self.old.reads().get(name), self.new.reads().get(name), f'read("{name}")'
        call = Call(0, (), True)
        if len(node.args) > 1 and isinstance(node.args[1], ast.Dict):
            keys = [k.value if isinstance(k, ast.Constant) else None for k in node.args[1].keys]
            call = Call(0, tuple(k for k in keys if k), None in keys)
        old, new = self.old.intents().get(name), self.new.intents().get(name)
        return call, old, new, f'execute_tool("{name}")'

    def builtin(self, node: ast.Call, env: dict) -> object:
        name = getattr(node.func, "id", "")
        if name == "getattr" and len(node.args) == 2 and isinstance(node.args[1], ast.Constant):
            owner = self.eval(node.args[0], env)
            if isinstance(owner, Pair) and isinstance(node.args[1].value, str):
                return self.attribute(owner, node.args[1].value, node)
        if name in ("list", "sorted", "reversed", "tuple", "set") and node.args:
            return self.eval(node.args[0], env)
        if name in ("next", "max", "min") and len(node.args) == 1:
            return self.item(self.eval(node.args[0], env))
        if ast.unparse(node.func) in ("asyncio.run", "asyncio.wait_for") and node.args:
            return self.eval(node.args[0], env)
        return None

    def local_return(self, func: Local, env: dict) -> object:
        """What a function in this file returns, from its annotation or its return statement."""
        node = func.node
        found = self.annotated(node.returns, env)
        if found is not None or id(node) in self._inferring:
            return found
        self._inferring.add(id(node))
        self.quiet += 1
        try:
            inner = dict(env)
            if func.self_ref is not None and node.args.args:
                inner[node.args.args[0].arg] = func.self_ref
            for stmt in node.body:
                if isinstance(stmt, ast.Return):
                    return self.eval(stmt.value, inner)
                self.statement(stmt, inner)
        finally:
            self.quiet -= 1
            self._inferring.discard(id(node))
        return None


def _is_property(node: ast.AST) -> bool:
    names = {getattr(d, "id", getattr(d, "attr", "")) for d in node.decorator_list}
    return bool(names & {"property", "cached_property"})


def _attribute(release: Release, owner: object, name: str) -> object:
    if owner is EXTERNAL:
        return EXTERNAL
    if isinstance(owner, Module):
        return release.resolve(owner.name, name)
    if isinstance(owner, Class):
        return release.member(owner, name, on_instance=False)
    if isinstance(owner, Instance):
        return release.member(owner.cls, name)
    return None


def _short_label(value: object, fallback: str) -> str:
    return value.cls.name if isinstance(value, Instance) else fallback


def _handles_missing(handler: ast.ExceptHandler) -> bool:
    if handler.type is None:
        return False
    names = {n.id for n in ast.walk(handler.type) if isinstance(n, ast.Name)}
    return bool(names & {"AttributeError", "ImportError", "ModuleNotFoundError", "TypeError"})


# btcli ------------------------------------------------------------------------

_BTCLI = re.compile(r"\bbtcli\s+(query|tx)\s+([a-z][a-z0-9-]*)([^\n;|&]*)")


def scan_shell(old: Release, new: Release, path: str, source: str) -> tuple[list[Finding], int]:
    """``btcli query <read>`` and ``btcli tx <intent>``: both are generated from the SDK."""
    found, checked = [], 0
    joined = re.sub(r"\\\n", lambda m: "  ", source)
    for number, line in _numbered(source, joined):
        if IGNORE in line or line.lstrip().startswith("#"):
            continue
        for match in _BTCLI.finditer(line):
            group, command, rest = match.groups()
            name = command.replace("-", "_")
            before = (old.reads() if group == "query" else old.intents()).get(name)
            after = (new.reads() if group == "query" else new.intents()).get(name)
            if before is None:
                continue
            checked += 1
            label = f"btcli {group} {command}"
            messages = [] if after is not None else ["was removed"]
            if after is not None:
                old_sig, new_sig = old.signature(before), new.signature(after)
                if old_sig and new_sig:
                    was, now = ({p.name for p in s.params} for s in (old_sig, new_sig))
                    for flag in re.findall(r"--([a-z][a-z0-9-]*)", rest):
                        option = flag.replace("-", "_")
                        if option in was and option not in now:
                            messages.append(f"no longer has a `{option}` parameter (--{flag})")
            for message in messages:
                found.append(
                    Finding(path, number, match.start() + 1, BREAK, label, message, line.strip()[:200])
                )
    return found, checked


def _numbered(source: str, joined: str) -> Iterator[tuple[int, str]]:
    number = 1
    original = source.split("\n")
    for line in joined.split("\n"):
        yield number, line
        while number <= len(original) and original[number - 1].endswith("\\"):
            number += 1
        number += 1


# Projects ---------------------------------------------------------------------


def project_files(root: Path) -> Iterator[Path]:
    if root.is_file():
        yield root
        return
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if any(part in SKIP_DIRS for part in relative.parts[:-1]) or not path.is_file():
            continue
        if path.suffix == ".py" or path.suffix in SHELL_SUFFIXES or path.name in SHELL_NAMES:
            yield path


def load_project(root: Path) -> dict[str, str]:
    out = {}
    for path in project_files(root):
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        if ROOT in text or "btcli" in text or any(name in text for name in ASSUMED):
            out[path.as_posix()] = text
    return out


def scan_project(files: dict[str, str], old: Release, new: Release) -> Report:
    findings: list[Finding] = []
    skipped = []
    checked = unresolved = 0
    for path, text in files.items():
        if not path.endswith(".py"):
            found, count = scan_shell(old, new, path, text)
            findings += found
            checked += count
            continue
        try:
            scanner = FileScanner(old, new, path, text)
        except SyntaxError:
            skipped.append(path)
            continue
        scanner.run()
        findings += scanner.findings.values()
        checked += len(scanner.checked)
        unresolved += len(scanner.unresolved - scanner.checked)
    return Report(sorted(findings), checked, unresolved, len(files), tuple(skipped))
