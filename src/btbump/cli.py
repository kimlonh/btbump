from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from . import __version__
from .compare import BREAK, NOTE, WARN
from .pins import pin_at_ref, pin_in_tree
from .releases import list_releases, read_sources, version_key, wheel_bytes
from .scan import Report, load_project, scan_project
from .sdk import Release

TITLES = {BREAK: "BREAKS", WARN: "CHANGED", NOTE: "NOTE"}


def load(version: str) -> Release:
    return Release(version, read_sources(wheel_bytes(version)))


def pick_versions(args: argparse.Namespace, root: Path) -> tuple[str, str]:
    start, end = args.old, args.to
    if args.base_ref:
        base, here = pin_at_ref(root, args.base_ref), pin_in_tree(root)
        start = start or (base and base[0])
        end = end or (here and here[0])
    elif not start:
        found = pin_in_tree(root)
        start = found and found[0]
    if not start:
        raise SystemExit("btbump: no bittensor version found in this project; pass --from")
    return start, end or list_releases()[-1]


def visible(report: Report, notes: bool) -> list:
    return [f for f in report.findings if notes or f.severity != NOTE]


def summary(report: Report, old: str, new: str) -> str:
    return (
        f"bittensor {old} -> {new}: {report.count(BREAK)} breaking, {report.count(WARN)} changed, "
        f"{report.checked} SDK uses checked in {report.files} files"
    )


def caveats(report: Report) -> list[str]:
    out = []
    if report.unresolved:
        out.append(f"{report.unresolved} uses not found in the old release either, so not compared")
    if report.skipped:
        out.append("not valid Python, skipped: " + ", ".join(report.skipped))
    return out


def as_text(report: Report, old: str, new: str, notes: bool) -> str:
    lines = []
    for f in visible(report, notes):
        lines.append(f"{f.path}:{f.line}:{f.column}  {TITLES[f.severity]}  {f.symbol}")
        lines.append(f"    {f.message}" + ("  [type assumed from the name]" if f.assumed else ""))
        lines.append(f"    > {f.code}")
    hidden = report.count(NOTE)
    lines += ["", summary(report, old, new)] if lines else [summary(report, old, new)]
    lines += caveats(report)
    if hidden and not notes:
        lines.append(f"{hidden} documentation or type notes hidden; show them with --notes")
    return "\n".join(lines)


def as_markdown(report: Report, old: str, new: str, notes: bool) -> str:
    lines = [f"### btbump: bittensor {old} → {new}", "", summary(report, old, new) + ".", ""]
    rows = visible(report, notes)
    if rows:
        lines += ["| | Where | What | Change |", "|---|---|---|---|"]
        for f in rows:
            message = f.message.replace("|", "\\|")
            lines.append(f"| {TITLES[f.severity]} | `{f.path}:{f.line}` | `{f.symbol}` | {message} |")
    lines += [""] + [f"_{c}_" for c in caveats(report)]
    return "\n".join(lines)


def as_github(report: Report, old: str, new: str, notes: bool) -> str:
    levels = {BREAK: "error", WARN: "warning", NOTE: "notice"}

    def clean(text: str) -> str:
        return text.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")

    def prop(text: str) -> str:
        return clean(text).replace(":", "%3A").replace(",", "%2C")

    return "\n".join(
        [
            f"::{levels[f.severity]} file={prop(f.path)},line={f.line},col={f.column},"
            f"title={prop(f'bittensor {new}')}::{clean(f'{f.symbol} {f.message}')}"
            for f in visible(report, notes)
        ]
        + [summary(report, old, new)]
    )


def as_json(report: Report, old: str, new: str, notes: bool) -> str:
    return json.dumps(
        {
            "from": old,
            "to": new,
            "checked": report.checked,
            "unresolved": report.unresolved,
            "skipped": list(report.skipped),
            "findings": [asdict(f) for f in visible(report, notes)],
        },
        indent=2,
    )


FORMATS = {"text": as_text, "markdown": as_markdown, "github": as_github, "json": as_json}


def check(args: argparse.Namespace) -> int:
    root = Path(args.path)
    old, new = pick_versions(args, root)
    report = scan_project(load_project(root), load(old), load(new))
    print(FORMATS[args.format](report, old, new, args.notes))
    if args.summary:
        with open(args.summary, "a", encoding="utf-8") as handle:
            handle.write(as_markdown(report, old, new, args.notes) + "\n")
    failing = {"break": report.count(BREAK), "never": 0}
    failing["warn"] = failing["break"] + report.count(WARN)
    return 1 if failing[args.fail_on] else 0


def trace(args: argparse.Namespace) -> int:
    """Walk the releases in between and say where each break starts."""
    root = Path(args.path)
    old, new = pick_versions(args, root)
    files, base = load_project(root), load(old)
    first, last = version_key(old), version_key(new)
    steps = [v for v in list_releases() if first < version_key(v) <= last]
    seen: set[tuple] = set()
    safe, clean = old, True
    for version in steps:
        report = scan_project(files, base, load(version))
        clean = clean and not report.count(BREAK)
        safe = version if clean else safe
        fresh = [f for f in visible(report, False) if (f.path, f.line, f.symbol, f.message) not in seen]
        print(f"{version:<10} {report.count(BREAK)} breaking, {report.count(WARN)} changed")
        for f in fresh:
            seen.add((f.path, f.line, f.symbol, f.message))
            print(f"    {TITLES[f.severity]:<8} {f.path}:{f.line}  {f.symbol}: {f.message}")
    print(f"\nYou can go from {old} up to {safe} without a breaking change that btbump can see.")
    return 0 if clean else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="btbump",
        description="Which of your call sites does a bittensor SDK upgrade break or change?",
    )
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name, run, text in (
        ("check", check, "compare two releases against your code"),
        ("trace", trace, "find the release where each break starts, and the last safe one"),
    ):
        sub = commands.add_parser(name, help=text, description=text)
        sub.add_argument("path", nargs="?", default=".")
        sub.add_argument("--from", dest="old", metavar="VERSION", help="default: the project's pin")
        sub.add_argument("--to", metavar="VERSION", help="default: the newest release on PyPI")
        sub.add_argument(
            "--base-ref", metavar="REF", help="take --from from this git ref, --to from the working tree"
        )
        sub.set_defaults(run=run)
        if name == "check":
            sub.add_argument("--format", choices=FORMATS, default="text")
            sub.add_argument("--notes", action="store_true", help="also show documentation and type changes")
            sub.add_argument("--fail-on", choices=("break", "warn", "never"), default="break")
            sub.add_argument("--summary", metavar="FILE", help="also append a Markdown report to FILE")
    args = parser.parse_args(argv)
    try:
        return args.run(args)
    except (ValueError, OSError) as error:
        print(f"btbump: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
