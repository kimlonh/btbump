"""Known answers for whole upgrades, taken from the real SDKs.

    python validation/end_to_end.py OLD_PYTHON NEW_PYTHON

Both arguments are Pythons with different bittensor 11 releases installed. The script
writes a program with thousands of random SDK calls and asks each installed SDK whether it
accepts, rejects or does not have each one. ``btbump check`` has to report exactly the calls
that the old release accepts and the new one does not, plus every use of a removed name.
"""

import json
import random
import subprocess
import sys

from btbump.cli import load
from btbump.scan import scan_project

ASK = """
import sys, json, inspect, importlib.metadata, bittensor as bt
from bittensor.reads.base import REGISTRY
client, out = bt.Client("test"), []
for ns, name, positional, keywords in json.load(sys.stdin):
    try:
        if ns == "read":
            inspect.signature(REGISTRY[name].fetch).bind(0, **{k: 0 for k in keywords})
        else:
            owner = bt if ns == "bt" else getattr(client, ns)
            target = getattr(owner, name)
            if ns != "bt" and name in REGISTRY and name not in type(owner).__dict__:
                keywords = [k for k in keywords if k != "block"]
                inspect.signature(REGISTRY[name].fetch).bind(0, *[0] * positional, **{k: 0 for k in keywords})
            else:
                inspect.signature(target).bind(*[0] * positional, **{k: 0 for k in keywords})
        out.append("ok")
    except TypeError:
        out.append("rejected")
    except (AttributeError, KeyError):
        out.append("absent")
print(json.dumps([importlib.metadata.version("bittensor"), out]))
"""


def ask(python, calls):
    done = subprocess.run(
        [python, "-c", ASK], input=json.dumps(calls), capture_output=True, text=True, check=True
    )
    return json.loads(done.stdout)


def main(old_python, new_python):
    old_version, _ = ask(old_python, [])
    new_version, _ = ask(new_python, [])
    old, new = load(old_version), load(new_version)
    rng = random.Random(2027)
    targets = [("read", n, old.signature(f)) for n, f in old.reads().items()]
    targets += [("bt", c.name, old.signature(c)) for c in old.intents().values()]
    for ns, cls in old.namespaces().items():
        for stmt in cls.node.body:
            name = getattr(stmt, "name", "_")
            if not name.startswith("_"):
                targets.append((ns, name, old.signature(old.member(cls, name))))
    calls = []
    for ns, name, signature in targets:
        names = [p.name for p in signature.params]
        for _ in range(12):
            positional = 0 if ns == "read" else rng.randint(0, len(names))
            rest = names[positional:]
            keywords = [n for n in rest if rng.random() < 0.6]
            calls.append((ns, name, positional, keywords))
    _, before = ask(old_python, calls)
    _, after = ask(new_python, calls)
    lines = ["import bittensor as bt", "client = bt.Client()"]
    for ns, name, positional, keywords in calls:
        args = ["0"] * positional + [f"{k}=0" for k in keywords]
        if ns == "read":
            lines.append(f"client.read({', '.join([repr(name)] + args)})")
        else:
            lines.append(f"{'bt' if ns == 'bt' else 'client.' + ns}.{name}({', '.join(args)})")
    report = scan_project({"calls.py": "\n".join(lines)}, old, new)
    found = {f.line - 3 for f in report.findings if f.severity == "break"}
    truth = {
        i
        for i, (a, b) in enumerate(zip(before, after))
        if (a == "ok" and b != "ok") or (a != "absent" and b == "absent")
    }
    print(
        f"{old_version} -> {new_version}: {len(calls)} calls, {before.count('ok')} valid before, "
        f"{len(truth)} really broken, {len(found & truth)} found, "
        f"{len(truth - found)} missed, {len(found - truth)} false alarms"
    )
    for i in sorted(truth ^ found)[:10]:
        print("  ", "missed" if i in truth else "false alarm", lines[i + 2])
    return bool(truth ^ found)


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:3]))
