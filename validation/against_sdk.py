"""Compare btbump's static model with the real, installed SDK.

Run it with a Python that has some bittensor 11 release installed:

    PYTHONPATH=src python validation/against_sdk.py

For every read, namespace method, intent and package export it checks that the
parameters btbump derived from source are the ones ``inspect.signature`` reports,
then binds random calls with both and checks that they accept and reject the same ones.
"""

import importlib.metadata
import inspect
import random
import sys
from pathlib import Path

import bittensor as bt
from bittensor.reads.base import REGISTRY as READS

from btbump.compare import Call, bind
from btbump.sdk import Class, Func, Release

package = Path(bt.__file__).parent
sources = {
    p.relative_to(package.parent).as_posix(): p.read_text()
    for p in package.rglob("*.py*")
    if p.suffix in (".py", ".pyi")
}
release = Release(importlib.metadata.version("bittensor"), sources)
rng = random.Random(11)
checked = binds = 0
problems = []


def compare(label, real, target, skip=0):
    global checked, binds
    static = release.signature(target)
    if static is None:
        problems.append(f"{label}: no static signature")
        return
    signature = inspect.signature(real)
    params = list(signature.parameters.values())[skip:]
    signature = signature.replace(parameters=params)
    plain = [p for p in params if p.kind not in (p.VAR_POSITIONAL, p.VAR_KEYWORD)]
    kinds = {inspect.Parameter.KEYWORD_ONLY: "kw", inspect.Parameter.POSITIONAL_ONLY: "posonly"}
    want = sorted((p.name, kinds.get(p.kind, "pos"), p.default is p.empty) for p in plain)
    got = sorted((p.name, p.kind, p.required) for p in static.params)
    checked += 1
    if want != got:
        problems.append(f"{label}: real {want} static {got}")
        return
    names = [p.name for p in plain] + ["not_a_parameter"]
    for _ in range(20):
        positional = rng.randint(0, len(names))
        keywords = tuple(rng.sample(names, rng.randint(0, len(names))))
        try:
            signature.bind(*[0] * positional, **{k: 0 for k in keywords})
            real_ok = True
        except TypeError:
            real_ok = False
        binds += 1
        if real_ok != (not bind(static, Call(positional, keywords))[1]):
            problems.append(f"{label}: bind({positional}, {keywords}) real={real_ok}")


static_reads = release.reads()
if set(static_reads) != set(READS):
    problems.append(f"reads differ: {set(static_reads) ^ set(READS)}")
for name in sorted(READS.keys() & static_reads.keys()):
    spec = READS[name]
    compare(f"read {name}", spec.fetch, static_reads[name], skip=1)

static_intents = release.intents()
if set(static_intents) != set(bt.intents.REGISTRY):
    problems.append(f"intents differ: {set(static_intents) ^ set(bt.intents.REGISTRY)}")
for op in sorted(bt.intents.REGISTRY.keys() & static_intents.keys()):
    cls = bt.intents.REGISTRY[op]
    compare(f"intent {op}", cls, static_intents[op])

client = bt.Client("test")
for name, cls in release.namespaces().items():
    real = getattr(client, name)
    for method in dir(real):
        if method.startswith("_"):
            continue
        target = release.member(cls, method)
        if not isinstance(target, Func):
            problems.append(f"{name}.{method}: not found statically")
            continue
        if method in READS and method not in type(real).__dict__:
            continue  # served by __getattr__(*args, **kwargs); its read is checked above
        compare(f"{name}.{method}", getattr(real, method), target)

for name in bt.__all__:
    real, target = getattr(bt, name), release.resolve("bittensor", name)
    if target is None:
        problems.append(f"export {name}: not found statically")
    elif inspect.isfunction(real) and isinstance(target, Func):
        compare(f"export {name}", real, target)
    elif isinstance(target, Class) and release.signature(target) is not None:
        compare(f"export {name}", real, target)

for pallet, holder in vars(bt.calls).items():
    if inspect.isclass(holder) and holder.__module__ == bt.calls.__name__ and pallet != "Call":
        cls = release.resolve("bittensor._generated.calls", pallet)
        for name, function in vars(holder).items():
            if isinstance(function, staticmethod):
                target = release.member(cls, name, on_instance=False)
                compare(f"calls.{pallet}.{name}", function.__func__, target)

print(f"bittensor {release.version}: {checked} signatures, {binds} random calls, {len(problems)} differences")
for problem in problems[:25]:
    print("  " + problem)
sys.exit(bool(problems))
