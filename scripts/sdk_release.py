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

``state`` is ``new`` (no tag yet: publish, then tag this commit) or ``tagged`` (the tag exists and the sources are
the same: publishing is skipped when the image exists, ``scripts/publish-provider-base.sh``). A refusal prints
``::error::`` with the reason and exits 1. Standard library only; run from anywhere inside the checkout, with its tags.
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
    shallow = _git(root, "rev-parse", "--is-shallow-repository")
    if shallow is None:
        raise SdkReleaseError("not_a_repository", f"{root} is not a git checkout: its tags cannot be read")
    if shallow == "true":
        raise SdkReleaseError("shallow_checkout", "a shallow checkout lacks the sdk-v tags: check out with fetch-depth: 0")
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


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("plan", "check"):
        print("usage: sdk_release.py plan|check", file=sys.stderr)
        return 2
    try:
        result = plan(ROOT)
    except SdkReleaseError as exc:
        print(f"::error::{exc} ({exc.code})")
        return 1
    if argv[0] == "plan":
        print("\n".join(result.lines()))
    elif result.state == STATE_NEW:
        print(f"SDK {result.version}: not released yet, the next merge into master publishes it and tags {result.tag}")
    else:
        print(f"SDK {result.version}: the base image's sources are the ones of {result.tag}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
