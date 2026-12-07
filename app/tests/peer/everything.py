"""
The provider of ``tests/test_provider_peer_runner.py``, served by the runner of ANOTHER release of the SDK: the oldest
of the contract's major (ADR-0007 §3.1), installed in an interpreter of its own. It imports only ``musizeer_sdk``, and
only what the first release of the major already has, so every release of the major can run it.

It implements every call of its own SDK's contract. The host decides what it does: ``PEER_ANSWERS`` names a JSON file,
read at every call, of what each method answers (``result``, encoded by the host for this SDK; ``stream``; ``chunks``
for a storage stream) or raises (``raise``: an exception of the contract, encoded; ``raise_builtin``: a builtin
exception's name and message). What it is called with is appended to ``PEER_RECEIVED``, one JSON line per call,
encoded by its own codec, for the host to compare.
"""
from __future__ import annotations

import builtins
import dataclasses
import inspect
import json
import os

from musizeer_sdk import wire
from musizeer_sdk.auth import AccountModel, AuthDefinition, AuthFlow
from musizeer_sdk.interfaces import (
    BaseProvider, DownloadProvider, IdentificationProvider, LyricsProvider, MetadataProvider, StorageProvider,
    SyncProvider,
)
from musizeer_sdk.manifest import DECLARED_QUERIES

ROLES = (MetadataProvider, DownloadProvider, LyricsProvider, StorageProvider, SyncProvider, IdentificationProvider)
DECLARED = {name for names in DECLARED_QUERIES.values() for name in names}
CALLS = sorted({
    name
    for abc in (BaseProvider, *ROLES) for name, member in vars(abc).items()
    if not name.startswith("_") and inspect.isfunction(member) and name not in DECLARED and name != "config_schema"
})


def _answer(name: str):
    with open(os.environ["PEER_ANSWERS"], encoding="utf-8") as answers:
        entry = json.load(answers)[name]
    if "raise" in entry:
        raise wire.decode(entry["raise"])
    if "raise_builtin" in entry:
        kind, message = entry["raise_builtin"]
        raise getattr(builtins, kind)(message)
    result = wire.decode(entry["result"])
    if "chunks" in entry:
        return dataclasses.replace(result, chunks=iter([bytes.fromhex(chunk) for chunk in entry["chunks"]]))
    return iter(result) if entry["stream"] else result


def _implement(name: str):
    def method(self, *args, **kwargs):
        with open(os.environ["PEER_RECEIVED"], "a", encoding="utf-8") as received:
            received.write(json.dumps({"name": name, "call": wire.encode([args, kwargs])}) + "\n")
        return _answer(name)

    method.__name__ = name
    return method


Everything = type(
    "Everything",
    ROLES,
    {
        "name": "everything", "label": "Everything",
        "auth": AuthDefinition(flow=AuthFlow.NONE, account_model=AccountModel.NONE),
        "supported_identifier_types": {"isrc"}, "supports_fuzzy": True, "supports_stream_offset": True,
        "streams_full_tracks": True, "max_concurrent_downloads": 2,
        **{name: _implement(name) for name in CALLS},
    },
)
