# btbump

**Before you bump the bittensor SDK: which of *your* lines break, and which quietly start doing something else?**

`bittensor` 11 ships often, and patch releases change behaviour. Two examples, both checked against
the published wheels:

- `BurnedRegister(netuid=1)` constructs fine on 11.0.2 and on 11.3.18. On 11.0.2 it sends
  `burned_register`. On 11.3.18 it sends `register_limit`, with a 5% price tolerance that you never
  set, so it can fail where it used to pay.
- `sub.chain.tx_rate_limit(netuid=1)` works on 11.3.16 and is a `TypeError` on 11.3.17.

Installing the new version does not tell you about either one. `btbump` does, per line of your code:

```console
$ btbump check examples
examples/validator.py:10:28  BREAKS  bittensor.Subtensor.chain.tx_rate_limit
    no longer accepts `netuid=`
examples/validator.py:16:17  CHANGED  bittensor.BurnedRegister
    now sends SubtensorModule.register_limit instead of SubtensorModule.burned_register
...
```

`trace` finds the release where each change starts, and the last one you can take safely:

```console
$ btbump trace examples
...
11.3.11    1 breaking, 3 changed
    BREAKS   examples/validator.py:25  bittensor.AnnounceColdkeySwap: was removed
...
You can go from 11.0.2 up to 11.3.8 without a breaking change that btbump can see.
```

[Watch the demo (1:42)](demo/btbump-demo.mp4)

## Install and use

Python 3.10 or newer, no dependencies. You do not need bittensor installed.

```bash
git clone https://github.com/kimlonh/btbump && cd btbump
pip install .

btbump check                               # your pin -> the newest release on PyPI
btbump check path/ --from 11.3.5 --to 11.3.18
btbump check --notes                       # also documentation and type changes
btbump check --format json                 # or markdown, github
btbump trace                               # where does each change start?
```

The current version is read from `uv.lock`, `poetry.lock`, `pdm.lock`, `requirements.txt`,
`pyproject.toml`, `setup.cfg` or `setup.py`. The exit code is 1 when something breaks
(`--fail-on warn` or `never` changes that) and 2 on an error. Put `# btbump: ignore` on a line to
silence it.

### On Dependabot and Renovate pull requests

```yaml
on:
  pull_request:
    paths: ["**/requirements*.txt", "pyproject.toml", "uv.lock"]
permissions:
  contents: read
jobs:
  btbump:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
        with: { fetch-depth: 0 }
      - uses: kimlonh/btbump@main
```

It compares the pin on the base branch with the pin in the pull request, annotates the affected
lines, and writes a table to the job summary.

## What it checks

| Your code | How it is followed |
|---|---|
| `sub.subnets.metagraph(1)`, `client.staking.get(...)` | read namespaces, sync and async clients, snapshots |
| `bt.AddStake(...)`, `execute_tool("add_stake", {...})` | intents: parameters, signer, chain calls, MEV shield |
| `client.read("tempo", netuid=1)` | the read registry, by name |
| `for s in sub.subnets.all(): s.tempo` | fields of returned objects |
| `bt.storage.X.Y`, `bt.calls.X.y(...)` | the generated chain vocabulary |
| `btcli query tempo`, `btcli tx transfer` in scripts and CI files | commands generated from the same registries |

Each call is bound to the old and the new signature the way Python would bind it. So
`immunity_period(1)` is left alone while `immunity_period()` is reported, although both use the same
changed method.

## How it works

1. Download both wheels from PyPI and check their SHA-256. They are read as zip files. Nothing from
   them is installed, imported or executed.
2. Build a model of each release from its source with `ast`: exports, signatures, return types, and
   the read and intent registries.
3. Walk your code once and track what every expression is in *both* releases. Where the two
   disagree, report the line.

There is no hand-written list of changes, so a release that came out this morning works too.

## Does it get it right?

`validation/` compares btbump with the real, installed SDKs. Results on 2026-12-31:

| Check | Result |
|---|---|
| Parameters from source against `inspect.signature`, on 11.0.0, 11.3.15 and 11.3.18 | 2,355 signatures and 47,100 random calls, 0 differences |
| Random programs, 11.0.0 to 11.3.15 | 48 of 48 broken calls found, 0 false alarms in 2,940 calls |
| Random programs, 11.0.0 to 11.3.18 | 119 of 119 found, 0 false alarms in 2,940 calls |
| Random programs, 11.3.15 to 11.3.18 | 58 of 58 found, 0 false alarms in 4,800 calls |

These programs call the SDK directly, so they test the comparison and not how well btbump follows
objects through complicated code. On five published packages that use bittensor 11, it reported no
breaking changes, and we did not confirm that independently.

```bash
pytest
PYTHONPATH=src path/to/python-with-bittensor validation/against_sdk.py
python validation/end_to_end.py path/to/old-python path/to/new-python
```

## Limits

- A clean result is not a proof. btbump sees signatures, declared chain calls and types. It does not
  see a change inside a function body that leaves those alone, or a change on the chain itself.
- Types are followed inside one file. A client imported from another module of yours is followed
  only if the parameter is annotated (`sub: bt.Subtensor`) or named `subtensor`.
- Some reported calls may already have failed on chain. `immunity_period()` without a netuid is one:
  older releases accepted the call but had no subnet to look up.
- For a pin that is a range, the lower bound is taken as the current version.
- Made for bittensor 11. It runs on 9 and 10, but for that move use the
  [official migration guide](https://www.bittensor.com/docs/migration) or one of the migration
  scanners, which tell you what to write instead.

## Hackathon note

Built from scratch for the 2026 Bittensor Global Hackathon, Developer Tools & Infrastructure track.
The code, tests and documentation were written with an AI assistant (Claude).

MIT licensed.
