import pytest

from btbump.pins import find_pin


@pytest.mark.parametrize(
    "name, text, version",
    [
        ("requirements.txt", "numpy\nbittensor==11.3.5\n", "11.3.5"),
        ("requirements.txt", "bittensor[cli]>=11.1,<12", "11.1"),
        ("requirements.txt", "bittensor-cli==9.1\nbittensor-wallet==4.0\nbittensor~=11.3.0", "11.3.0"),
        ("requirements.txt", "# bittensor==9.0\nbittensor==11.0.2", "11.0.2"),
        ("pyproject.toml", 'dependencies = ["bittensor==11.3.8"]', "11.3.8"),
        ("pyproject.toml", 'bittensor = "^11.3.8"', "11.3.8"),
    ],
)
def test_specs(name, text, version):
    assert find_pin({name: text}.get) == (version, name)


def test_lock_file_wins():
    files = {
        "pyproject.toml": 'dependencies = ["bittensor>=11.0"]',
        "uv.lock": '[[package]]\nname = "bittensor-core"\nversion = "0.1.5"\n\n[[package]]\nname = "bittensor"\nversion = "11.3.14"\n',
    }
    assert find_pin(files.get) == ("11.3.14", "uv.lock")


def test_no_pin():
    assert find_pin({"requirements.txt": "bittensor-cli==9.0"}.get) is None
