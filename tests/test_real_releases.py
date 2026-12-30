"""The upgrade that motivated the tool, against the real wheels from PyPI."""

import pytest

from btbump.cli import load, main
from btbump.scan import scan_project

pytestmark = pytest.mark.network
CODE = """import bittensor as bt
sub = bt.Subtensor("test")
sub.hyperparameters.immunity_period()
sub.hyperparameters.immunity_period(1)
"""


def test_patch_release_that_breaks_a_call():
    report = scan_project({"a.py": CODE}, load("11.3.16"), load("11.3.17"))
    assert [(f.line, f.message) for f in report.findings if f.severity == "break"] == [
        (3, "now requires `netuid`")
    ]


def test_exit_codes(tmp_path, capsys):
    (tmp_path / "a.py").write_text(CODE)
    (tmp_path / "requirements.txt").write_text("bittensor==11.3.16\n")
    assert main(["check", str(tmp_path), "--to", "11.3.17"]) == 1
    assert main(["check", str(tmp_path), "--to", "11.3.17", "--fail-on", "never"]) == 0
    assert main(["trace", str(tmp_path), "--to", "11.3.17"]) == 1
    assert "up to 11.3.16" in capsys.readouterr().out
