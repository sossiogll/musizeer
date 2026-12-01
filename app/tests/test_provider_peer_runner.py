"""
The host against the runner of ANOTHER release of the SDK (ADR-0007 §3.1): every call of the contract, the exceptions
of the contract and the failures the runner classifies, through the host's socket transport to a runner that runs in a
process of its own, on an interpreter where that release is installed.

CI's job ``contract (oldest SDK of the major)`` (``.github/workflows/ci.yml``) builds that interpreter from the oldest
tag of the major (``scripts/sdk_release.py peer``) and gives it here as ``TEST_PEER_SDK_PYTHON``, with the version it
expects as ``TEST_PEER_SDK_VERSION``. Without them this module is skipped, and says so: the default suite reaches its
providers through a runner of this very SDK (``tests/loopback.py``).

The provider is ``tests/peer/everything.py``: it imports only that release's SDK, answers what the host writes in a
file, and writes down what it was called with.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path

import pytest

from musizeer_sdk import wire
from musizeer_sdk.context import StaticProviderContext
from musizeer_sdk.interfaces import StorageStreamResult
from musizeer_sdk.version import SDK_VERSION, minor_of
from services import errors as host_errors
from services.provider_proxy import ProviderCallFailed, connect
from services.provider_socket import SocketTransport

from tests.contract_samples import CONTRACT_EXCEPTIONS, ERRORS, SAMPLES, SESSION, TRACK

PYTHON = os.environ.get("TEST_PEER_SDK_PYTHON")
EXPECTED_VERSION = os.environ.get("TEST_PEER_SDK_VERSION")
PEER_DIR = Path(__file__).resolve().parent / "peer"
HOST_SDK = Path(__file__).resolve().parents[2] / "sdk"
START_SECONDS = 20.0

if not PYTHON:
    pytest.skip(
        "TEST_PEER_SDK_PYTHON is not set: the runner of an older SDK release runs in CI's job "
        "'contract (oldest SDK of the major)'",
        allow_module_level=True,
    )


class Peer:
    """The runner of the peer's SDK serving ``Everything`` on a Unix socket, and the host's proxy of it."""

    def __init__(self, base: Path) -> None:
        self.answers = base / "answers.json"
        self.received = base / "received.jsonl"
        self.answers.write_text("{}")
        self.received.touch()
        self.env = {"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(PEER_DIR),
                    "PEER_ANSWERS": str(self.answers), "PEER_RECEIVED": str(self.received)}
        self.socket = base / "everything.sock"
        self.log = (base / "runner.log").open("w")
        self.process = subprocess.Popen(
            [PYTHON, "-m", "musizeer_sdk.runner", "--provider", "everything:Everything", "--socket", str(self.socket)],
            cwd=base, env=self.env, stdout=self.log, stderr=subprocess.STDOUT,
        )
        deadline = time.monotonic() + START_SECONDS
        while not self.socket.exists():
            if self.process.poll() is not None or time.monotonic() > deadline:
                self.close()
                pytest.fail(f"the peer's runner did not start: {(base / 'runner.log').read_text()}")
            time.sleep(0.05)
        # The provider's workspace is "/workspace" seen from the host too (tests.contract_samples.WORKSPACE): the
        # transport sends the samples' paths as they are.
        transport = SocketTransport(self.socket, "workspace", lambda: Path("/"))
        self.proxy = connect(transport, StaticProviderContext(provider_name="everything"))
        self.peer = minor_of(self.proxy.manifest.sdk_version)

    def answer(self, name: str, entry: dict) -> None:
        self.answers.write_text(json.dumps({name: entry}))

    def last_call(self) -> dict:
        return json.loads(self.received.read_text().splitlines()[-1])

    def close(self) -> None:
        self.process.terminate()
        try:
            self.process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.log.close()


@pytest.fixture(scope="module")
def peer(tmp_path_factory):
    running = Peer(tmp_path_factory.mktemp("peer"))
    yield running
    running.close()


def test_the_runner_is_the_peers_release_not_this_sdk(peer):
    assert EXPECTED_VERSION, "TEST_PEER_SDK_VERSION names the release the job installed"
    assert peer.proxy.manifest.sdk_version == EXPECTED_VERSION
    where = subprocess.run(
        [PYTHON, "-c", "import musizeer_sdk; print(musizeer_sdk.__file__)"],
        env=peer.env, capture_output=True, text=True, check=True,
    ).stdout.strip()
    assert not Path(where).resolve().is_relative_to(HOST_SDK), f"the peer imports this checkout's SDK: {where}"


def _encoded_answer(name: str) -> dict:
    sample = SAMPLES[name]
    result = sample.result
    if isinstance(result, StorageStreamResult):
        chunks = [b"ab", b"", b"\x00\xff"]
        result = StorageStreamResult(file=result.file, url=result.url, headers=result.headers, media_type=result.media_type,
                                     filename=result.filename, size=result.size, offset=result.offset)
        return {"result": wire.encode(result), "stream": False, "chunks": [chunk.hex() for chunk in chunks]}
    return {"result": wire.encode(result), "stream": sample.stream}


@pytest.mark.parametrize("name", sorted(SAMPLES))
def test_a_method_of_the_contract_goes_to_the_peers_runner_and_comes_back_equal(peer, name):
    sample = SAMPLES[name]
    if not peer.proxy.implements(name):
        # A method added after the peer's release: the host learns from the manifest that it is not there.
        assert peer.peer < minor_of(SDK_VERSION), f"a peer of this SDK's own minor implements '{name}'"
        return
    peer.answer(name, _encoded_answer(name))

    answer = getattr(peer.proxy, name)(*sample.args, **sample.kwargs)
    if sample.stream:
        assert not isinstance(answer, list) and list(answer) == sample.result
    elif isinstance(sample.result, StorageStreamResult):
        assert (answer.headers, answer.media_type, answer.filename, answer.size) == (
            sample.result.headers, sample.result.media_type, sample.result.filename, sample.result.size,
        )
        assert list(answer.chunks) == [b"ab", b"", b"\x00\xff"]
    else:
        assert answer == sample.result

    call = peer.last_call()
    assert call["name"] == name
    # What the peer received, read back by the host, is what the host sent as that release knows it.
    received = wire.decode(call["call"])
    assert wire.dumps(received, peer.peer) == wire.dumps([sample.args, sample.kwargs], peer.peer)


@pytest.mark.parametrize("error", CONTRACT_EXCEPTIONS, ids=lambda e: type(e).__name__)
def test_the_exceptions_of_the_contract_raised_by_the_peer_are_raised_as_themselves_on_the_host(peer, error):
    peer.answer("get_lyrics", {"raise": wire.encode(error)})

    with pytest.raises(type(error)) as raised:
        peer.proxy.get_lyrics(TRACK, SESSION)

    assert not isinstance(raised.value, ProviderCallFailed)
    assert raised.value.args == error.args and vars(raised.value) == vars(error)


BUILTIN_ERRORS = [case for case in ERRORS if type(case[0]).__module__ == "builtins"]


@pytest.mark.parametrize("error, kind, status", BUILTIN_ERRORS, ids=lambda v: f"{type(v).__name__}-{str(v)[:24]}" if isinstance(v, Exception) else str(v))
def test_a_failure_the_peers_runner_classifies_has_the_kind_and_status_it_always_had(peer, error, kind, status):
    peer.answer("get_lyrics", {"raise_builtin": [type(error).__name__, *error.args]})

    with pytest.raises(ProviderCallFailed) as failed:
        peer.proxy.get_lyrics(TRACK, SESSION)

    assert host_errors.classify_error(failed.value) == kind
    assert host_errors.http_status_for(kind) == status
    assert failed.value.exception_type == type(error).__name__
