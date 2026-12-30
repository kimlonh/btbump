import pytest

from btbump.sdk import Release

INIT = """
from . import timelock
from ._subtensor import Subtensor
from .client import Client
from .reads.subnets import SubnetInfo
subtensor = Subtensor
"""
CLIENT = """
from typing import Optional
from .namespaces import Subnets
from .result import Result
class Client:
    def __init__(self, network: str = "finney"):
        self.subnets = Subnets(self)
    async def read(self, name: str, **params): ...
    async def execute(self, intent, wallet, **kwargs) -> Result: ...
    async def execute_tool(self, op, args, wallet, **kwargs) -> Result: ...
"""
SUBTENSOR = """
from .client import Client
class _SyncNamespace: ...
class Subtensor:
    def __init__(self, network: str = "finney"):
        self._client = Client(network)
        self.subnets = _SyncNamespace(self._client.subnets, self._call)
    def __await__(self): ...
    async def __aenter__(self) -> Client: ...
    def read(self, name: str, **params): ...
    def execute(self, intent, wallet, **kwargs): ...
"""
NAMESPACES = """
class Subnets:
    async def all(self): ...
"""
STUB = """
from typing import Optional
from .reads.subnets import SubnetInfo
class Subnets:
    async def all(self) -> list[SubnetInfo]: ...
    async def tempo(self, netuid: {netuid}, *, block: Optional[int] = None) -> int: ...
    async def info(self, {info}) -> Optional[SubnetInfo]: ...
    {extra}
"""
READS = """
from dataclasses import dataclass
from .base import read
@dataclass
class SubnetInfo:
    netuid: int
    {field}: int = 0
@read("info", {{}}, category="Subnets")
async def info(view, {info}): ...
"""
RESULT = """
from dataclasses import dataclass
@dataclass
class Result:
    success: bool
"""
INTENTS = """
from dataclasses import dataclass, field
from .registry import register
@register
@dataclass
class Transfer:
    op = "transfer"
    signer = "{signer}"
    dest: str
    amount: int = {amount}
"""


def release(version, **values):
    return Release(
        version,
        {
            "bittensor/__init__.py": INIT,
            "bittensor/client.py": CLIENT,
            "bittensor/_subtensor.py": SUBTENSOR,
            "bittensor/namespaces.py": NAMESPACES,
            "bittensor/namespaces.pyi": STUB.format(**values),
            "bittensor/timelock.py": "def encrypt(data: bytes, rounds: int = 1): ...",
            "bittensor/result.py": RESULT,
            "bittensor/reads/__init__.py": "",
            "bittensor/reads/subnets.py": READS.format(**values),
            "bittensor/intents/__init__.py": "",
            "bittensor/intents/transfer.py": INTENTS.format(**values),
        },
    )


@pytest.fixture(scope="session")
def old():
    return release(
        "1.0", netuid="Optional[int] = None", info="netuid: int, lite: bool = True",
        extra="async def gone(self) -> int: ...", field="tempo", signer="coldkey", amount="1",
    )  # fmt: skip


@pytest.fixture(scope="session")
def new():
    return release(
        "1.1", netuid="int", info="mechid: int, netuid: int = 0, lite: bool = False",
        extra="", field="tempo_blocks", signer="hotkey", amount="2",
    )  # fmt: skip
