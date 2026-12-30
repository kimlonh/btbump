import pytest

from btbump.scan import scan_project


@pytest.fixture
def check(old, new):
    def run(code, path="app.py"):
        report = scan_project({path: code}, old, new)
        return [(f.line, f.severity, f.message) for f in report.findings if f.severity != "note"]

    return run


HEAD = "import bittensor as bt\nsub = bt.Subtensor()\n"


def test_same_code_same_release_is_silent(old):
    code = HEAD + "sub.subnets.tempo()\nsub.subnets.gone()\nbt.Transfer('x')\n"
    assert scan_project({"app.py": code}, old, old).findings == []


def test_only_the_call_that_breaks_is_reported(check):
    found = check(HEAD + "sub.subnets.tempo(1)\nsub.subnets.tempo()\nsub.subnets.tempo(netuid=1)\n")
    assert found == [(4, "break", "now requires `netuid`")]


def test_removed_method_is_reported_even_without_a_call(check):
    assert check(HEAD + "f = sub.subnets.gone\n") == [(3, "break", "was removed")]


def test_removed_field_on_a_returned_object(check):
    code = HEAD + "for s in sub.subnets.all():\n    print(s.netuid, s.tempo)\n"
    assert check(code) == [(4, "break", "was removed")]


def test_positional_argument_that_changed_meaning(check):
    messages = [m for _, _, m in check(HEAD + "sub.subnets.info(7)\n")]
    assert "position 1 was `netuid`, it now sets `mechid`" in messages
    assert "default of `lite` changed: True -> False" in messages


def test_a_passed_argument_does_not_depend_on_its_default(check):
    messages = [m for _, _, m in check(HEAD + "sub.subnets.info(7, lite=True)\n")]
    assert not any("default" in m for m in messages)


def test_intent_that_changes_signer(check):
    found = check("from bittensor import Transfer\nTransfer(dest='x', amount=5)\n")
    assert found == [(2, "warn", "`signer` changed: 'coldkey' -> 'hotkey'")]


def test_reads_and_intents_by_name(check):
    code = HEAD + "sub.read('tempo')\nsub.read('gone')\nsub.read('tempo', netuid=1)\n"
    assert check(code) == [
        (3, "break", "now requires `netuid`"),
        (4, "break", "was removed"),
    ]


@pytest.mark.parametrize(
    "code",
    [
        "async def f():\n    async with bt.Subtensor() as c:\n        await c.subnets.gone()\n",
        "async def f():\n    c = await bt.Subtensor()\n    await c.subnets.gone()\n",
        "def f(c: 'bt.Subtensor'):\n    x = 1\n    c.subnets.gone()\n",
        "def f(subtensor):\n    x = 1\n    subtensor.subnets.gone()\n",
        "class A:\n    def go(self):\n        self.s.subnets.gone()\n    def __init__(self):\n        self.s = bt.Subtensor()\n",
        "class A:\n    def s(self):\n        return bt.Subtensor()\n    def go(self): self.s().subnets.gone()\n",
        "def make():\n    return bt.Subtensor()\nmake().subnets.gone()\n",
    ],
)
def test_ways_to_hold_a_client(check, code):
    assert [(s, m) for _, s, m in check("import bittensor as bt\n" + code)] == [("break", "was removed")]


def test_other_libraries_and_shadowed_names_are_left_alone(check):
    code = "import other as bt\nbt.Subtensor().subnets.gone()\n"
    assert check(code) == []
    assert check(HEAD + "sub = object()\nsub.subnets.gone()\n") == []


def test_guarded_and_ignored_lines(check):
    guarded = HEAD + "try:\n    sub.subnets.gone()\nexcept AttributeError:\n    pass\n"
    assert [s for _, s, _ in check(guarded)] == ["warn"]
    assert check(HEAD + "sub.subnets.gone()  # btbump: ignore\n") == []


def test_star_arguments_do_not_count_as_missing(check):
    assert check(HEAD + "sub.subnets.tempo(**options)\n") == []


def test_btcli_in_scripts(check):
    script = "set -e\nbtcli query tempo --netuid 1\nbtcli query \\\n  gone --json\n# btcli query gone\n"
    assert check(script, "run.sh") == [(3, "break", "was removed")]


def test_file_that_does_not_parse_is_listed(old, new):
    report = scan_project({"bad.py": "import bittensor\nprint 'x'\n"}, old, new)
    assert report.skipped == ("bad.py",)


def test_new_parameter_with_an_active_default():
    from conftest import release

    values = dict(netuid="int", info="netuid: int", extra="", field="tempo", signer="coldkey")
    newer = release("1.2", amount="1\n    tolerance: float = 0.05", **values)
    code = "import bittensor as bt\nbt.Transfer(dest='x', amount=1)\nbt.Transfer(dest='x', tolerance=0.1)\n"
    before = release("1.1", amount="1", **values)
    report = scan_project({"a.py": code}, before, newer)
    assert [(f.line, f.message) for f in report.findings] == [
        (2, "has a new parameter `tolerance`, set to 0.05 here")
    ]
