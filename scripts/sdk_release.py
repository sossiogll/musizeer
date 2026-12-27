#!/usr/bin/env python3
"""The releases of the SDK and of the provider base image (ADR-0007 §6).

The SDK has versions of its own (``sdk/pyproject.toml``; its MAJOR is the provider contract, ``PROVIDER_API_VERSION``)
and tags of its own, ``sdk-vX.Y.Z``. The base image of the providers (``provider-base/Dockerfile`` over ``sdk/``) is
published once per SDK version, as ``:X.Y.Z`` and ``:X``, and a published version is never pushed again: two providers
built "on 6.1.0" a month apart get the same base.

What a tag says: the sources of the base image (``sdk/`` and ``provider-base/``) at that commit are version X.Y.Z. So
those sources may not change under a version that already has its tag: a change needs a new version.

    python3 scripts/sdk_release.py plan    # for the images workflow: key=value lines (version, contract, tag, state)
    python3 scripts/sdk_release.py check   # for a pull request: refuses sources changed under a tagged version
    python3 scripts/sdk_release.py peer    # for CI's contract job: the oldest release of the major (version, ref, source)

``state`` is ``new`` (no tag yet: publish, then tag this commit) or ``tagged`` (the tag exists and the sources are
the same: publishing is skipped when the image exists, ``scripts/publish-provider-base.sh``).

``peer`` names the SDK a provider runner is built from to run the host's contract tests against the oldest release of
the major (ADR-0007 §3.1): the first patch tagged of the BASELINE minor (``sdk/src/musizeer_sdk/version.py``, the
minor a peer that says nothing is taken for). ``source`` is ``tag``; or ``tree`` while the baseline has no tag and this
tree IS the baseline (a ``::warning::`` says so: the first release of a major is tagged at its merge into master, and
6.0.0 was published before the tags), so the runner is built from this tree, apart, never presented as an older one.
A tree past the baseline with no tag of it is refused: the oldest runner of the major cannot be built.

A refusal prints ``::error::`` with the reason and exits 1. Standard library only; run from anywhere inside the
checkout, with its tags.
"""
from __future__ import annotations

import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TAG_PREFIX = "sdk-v"
# What the base image is built from: a change here is a change of the image.
SOURCES = ("sdk", "provider-base")

STATE_NEW = "new"
STATE_TAGGED = "tagged"

_VERSION = re.compile(r'^version = "(\d+)\.(\d+)\.(\d+)"$', re.MULTILINE)
_CONTRACT = re.compile(r"^PROVIDER_API_VERSION = (\d+)$", re.MULTILINE)
_BASELINE = re.compile(r"^BASELINE: tuple\[int, int\] = \((\d+), (\d+)\)$", re.MULTILINE)
_TAG = re.compile(rf"^{re.escape(TAG_PREFIX)}(\d+)\.(\d+)\.(\d+)$")

SOURCE_TAG = "tag"
SOURCE_TREE = "tree"


class SdkReleaseError(Exception):
    """A refusal, with a stable ``code``."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class Plan:
    version: str
    contract: int
    tag: str
    state: str

    def lines(self) -> list[str]:
        return [f"version={self.version}", f"contract={self.contract}", f"tag={self.tag}", f"state={self.state}"]


def _git(root: Path, *args: str) -> str | None:
    """The output of a git command, or None when git answers that the object does not exist."""
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True)
    if done.returncode != 0:
        return None
    return done.stdout.strip()


@dataclass(frozen=True)
class Peer:
    version: str
    ref: str
    source: str

    def lines(self) -> list[str]:
        return [f"version={self.version}", f"ref={self.ref}", f"source={self.source}"]


def sdk_version(root: Path) -> str:
    match = _VERSION.search((root / "sdk" / "pyproject.toml").read_text(encoding="utf-8"))
    if match is None:
        raise SdkReleaseError("version_unreadable", "sdk/pyproject.toml has no version X.Y.Z")
    return ".".join(match.groups())


def contract(root: Path) -> int:
    match = _CONTRACT.search((root / "sdk" / "src" / "musizeer_sdk" / "interfaces.py").read_text(encoding="utf-8"))
    if match is None:
        raise SdkReleaseError("contract_unreadable", "sdk/src/musizeer_sdk/interfaces.py has no PROVIDER_API_VERSION")
    return int(match.group(1))


def baseline(root: Path) -> tuple[int, int]:
    match = _BASELINE.search((root / "sdk" / "src" / "musizeer_sdk" / "version.py").read_text(encoding="utf-8"))
    if match is None:
        raise SdkReleaseError("baseline_unreadable", "sdk/src/musizeer_sdk/version.py has no BASELINE: tuple[int, int] = (X, Y)")
    return int(match.group(1)), int(match.group(2))


def _require_history(root: Path) -> None:
    shallow = _git(root, "rev-parse", "--is-shallow-repository")
    if shallow is None:
        raise SdkReleaseError("not_a_repository", f"{root} is not a git checkout: its tags cannot be read")
    if shallow == "true":
        raise SdkReleaseError("shallow_checkout", "a shallow checkout lacks the sdk-v tags: check out with fetch-depth: 0")


def _tree(root: Path, revision: str, path: str) -> str | None:
    return _git(root, "rev-parse", "--verify", "-q", f"{revision}:{path}")


def plan(root: Path) -> Plan:
    """What the images workflow does with the base image for the commit checked out at ``root``."""
    version, api = sdk_version(root), contract(root)
    if int(version.split(".")[0]) != api:
        raise SdkReleaseError(
            "contract_mismatch",
            f"the SDK's MAJOR is the provider contract: version {version} with PROVIDER_API_VERSION = {api}",
        )
    _require_history(root)
    tag = f"{TAG_PREFIX}{version}"
    if _git(root, "rev-parse", "--verify", "-q", f"refs/tags/{tag}^{{commit}}") is None:
        return Plan(version, api, tag, STATE_NEW)
    changed = [path for path in SOURCES if _tree(root, tag, path) != _tree(root, "HEAD", path)]
    if changed:
        raise SdkReleaseError(
            "changed_without_version",
            f"{' and '.join(f'{p}/' for p in changed)} changed since {tag}, and a published version is never pushed again: "
            f"raise the version in sdk/pyproject.toml (a PATCH for a fix, a MINOR for an addition)",
        )
    return Plan(version, api, tag, STATE_TAGGED)


def peer(root: Path) -> Peer:
    """The oldest release of the major, which CI runs the host's contract tests against."""
    version, api = sdk_version(root), contract(root)
    major, minor = baseline(root)
    if major != api:
        raise SdkReleaseError(
            "baseline_mismatch", f"BASELINE {major}.{minor} is not of the contract's major {api} (PROVIDER_API_VERSION)",
        )
    _require_history(root)
    listed = _git(root, "tag", "--list", f"{TAG_PREFIX}{major}.{minor}.*")
    patches = sorted(
        int(found.group(3)) for found in map(_TAG.match, (listed or "").split()) if found is not None
    )
    if patches:
        oldest = f"{major}.{minor}.{patches[0]}"
        return Peer(oldest, f"{TAG_PREFIX}{oldest}", SOURCE_TAG)
    if tuple(int(part) for part in version.split(".")[:2]) != (major, minor):
        raise SdkReleaseError(
            "baseline_untagged",
            f"the baseline {major}.{minor} has no {TAG_PREFIX}{major}.{minor}.* tag and this tree is {version}: the runner of "
            f"the oldest release of the major cannot be built. Tag the commit that published {major}.{minor} first",
        )
    return Peer(version, "HEAD", SOURCE_TREE)


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("plan", "check", "peer"):
        print("usage: sdk_release.py plan|check|peer", file=sys.stderr)
        return 2
    try:
        result = peer(ROOT) if argv[0] == "peer" else plan(ROOT)
    except SdkReleaseError as exc:
        print(f"::error::{exc} ({exc.code})")
        return 1
    if argv[0] == "peer":
        print("\n".join(result.lines()))
        if result.source == SOURCE_TREE:
            print(
                f"::warning::the baseline of the major has no {TAG_PREFIX} tag yet: the runner is this tree's SDK "
                f"({result.version}), installed apart and run in a process of its own, not a tagged release. The next "
                f"merge into master tags {TAG_PREFIX}{result.version}, and from then on the runner is built from the tag"
            )
    elif argv[0] == "plan":
        print("\n".join(result.lines()))
    elif result.state == STATE_NEW:
        print(f"SDK {result.version}: not released yet, the next merge into master publishes it and tags {result.tag}")
    else:
        print(f"SDK {result.version}: the base image's sources are the ones of {result.tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
