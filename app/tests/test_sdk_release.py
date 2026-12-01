"""The SDK's releases and the provider base image (ADR-0007 §6): scripts/sdk_release.py on a throwaway git repository,
scripts/publish-provider-base.sh against a fake `docker` (the registry is the boundary), and the workflows that call
them."""
from __future__ import annotations

import importlib.util
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("sdk_release_script", ROOT / "scripts" / "sdk_release.py")
script = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = script
SPEC.loader.exec_module(script)

DIGEST = "sha256:" + "d" * 64


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


def _commit(repo: Path, message: str) -> None:
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", message)


def _tag(repo: Path, tag: str) -> None:
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "tag", "-a", tag, "-m", tag)


def _write(repo: Path, path: str, text: str) -> None:
    target = repo / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _version(repo: Path, version: str) -> None:
    _write(repo, "sdk/pyproject.toml", f'[project]\nname = "musizeer-sdk"\nversion = "{version}"\n')


@pytest.fixture
def repo(tmp_path) -> Path:
    if shutil.which("git") is None:  # the CI runner has it; the application's image does not
        pytest.skip("needs git")
    _git(tmp_path, "init", "-q")
    _version(tmp_path, "6.0.0")
    _write(tmp_path, "sdk/src/musizeer_sdk/interfaces.py", "PROVIDER_API_VERSION = 6\n")
    _write(tmp_path, "provider-base/Dockerfile", "FROM python:3.12-slim\n")
    _write(tmp_path, "app/main.py", "print('host')\n")
    _commit(tmp_path, "initial")
    return tmp_path


# ---- what a commit's SDK is ------------------------------------------------------------------


def test_a_version_without_its_tag_is_new(repo):
    assert script.plan(repo) == script.Plan("6.0.0", 6, "sdk-v6.0.0", "new")


def test_a_tagged_version_with_the_same_sources_is_tagged(repo):
    _tag(repo, "sdk-v6.0.0")
    _write(repo, "app/main.py", "print('the host changed, not the base image')\n")
    _commit(repo, "host only")

    assert script.plan(repo).state == "tagged"


@pytest.mark.parametrize("path, named", [
    ("sdk/src/musizeer_sdk/interfaces.py", "sdk/"),
    ("provider-base/Dockerfile", "provider-base/"),
])
def test_sources_changed_under_a_tagged_version_are_refused(repo, path, named):
    _tag(repo, "sdk-v6.0.0")
    _write(repo, path, (repo / path).read_text() + "# changed\n")
    _commit(repo, "a change of the image")

    with pytest.raises(script.SdkReleaseError) as refusal:
        script.plan(repo)

    assert refusal.value.code == "changed_without_version"
    assert named in str(refusal.value) and "sdk-v6.0.0" in str(refusal.value)


def test_a_change_with_a_new_version_is_new(repo):
    _tag(repo, "sdk-v6.0.0")
    _write(repo, "sdk/src/musizeer_sdk/interfaces.py", "PROVIDER_API_VERSION = 6\n# an addition\n")
    _version(repo, "6.1.0")
    _commit(repo, "SDK 6.1.0")

    assert script.plan(repo) == script.Plan("6.1.0", 6, "sdk-v6.1.0", "new")


def test_the_major_of_the_sdk_is_the_provider_contract(repo):
    _version(repo, "7.0.0")
    _commit(repo, "a major without the contract")

    with pytest.raises(script.SdkReleaseError) as refusal:
        script.plan(repo)

    assert refusal.value.code == "contract_mismatch"


def test_a_checkout_without_its_history_is_refused_not_read_as_new(repo, tmp_path):
    shallow = tmp_path / "shallow"
    _tag(repo, "sdk-v6.0.0")
    subprocess.run(["git", "clone", "-q", "--depth", "1", f"file://{repo}", str(shallow)], check=True, capture_output=True)

    with pytest.raises(script.SdkReleaseError) as refusal:
        script.plan(shallow)

    assert refusal.value.code == "shallow_checkout"


def test_a_folder_that_is_not_a_checkout_is_refused(tmp_path):
    _version(tmp_path, "6.0.0")
    _write(tmp_path, "sdk/src/musizeer_sdk/interfaces.py", "PROVIDER_API_VERSION = 6\n")

    with pytest.raises(script.SdkReleaseError) as refusal:
        script.plan(tmp_path)

    assert refusal.value.code == "not_a_repository"


def test_the_repository_itself_is_consistent():
    version, contract = script.sdk_version(ROOT), script.contract(ROOT)
    assert int(version.split(".")[0]) == contract


# ---- the command line ---------------------------------------------------------------------------


def test_plan_prints_what_the_workflow_reads(repo, monkeypatch, capsys):
    monkeypatch.setattr(script, "ROOT", repo)

    assert script.main(["plan"]) == 0
    assert capsys.readouterr().out.splitlines() == ["version=6.0.0", "contract=6", "tag=sdk-v6.0.0", "state=new"]


def test_check_fails_a_pull_request_that_changes_a_tagged_version(repo, monkeypatch, capsys):
    monkeypatch.setattr(script, "ROOT", repo)
    _tag(repo, "sdk-v6.0.0")
    _write(repo, "sdk/src/musizeer_sdk/interfaces.py", "PROVIDER_API_VERSION = 6\n# changed\n")
    _commit(repo, "a change")

    assert script.main(["check"]) == 1
    assert capsys.readouterr().out.startswith("::error::sdk/ changed since sdk-v6.0.0")


# ---- publishing the base image: a published version is never pushed again ------------------------

FAKE_DOCKER = """#!/bin/sh
echo "$*" >> "$FAKE_LOG"
case "$*" in
  "buildx imagetools inspect"*)
    case "$FAKE_REGISTRY" in
      published) printf '{\\n  "mediaType": "application/vnd.oci.image.index.v1+json",\\n  "digest": "%s"\\n}\\n' "$FAKE_DIGEST"; exit 0 ;;
      absent) echo "ERROR: $4: not found" >&2; exit 1 ;;
      *) echo "ERROR: failed to authorize: 401 Unauthorized" >&2; exit 1 ;;
    esac ;;
  "buildx inspect"*) exit 0 ;;
  "buildx build"*)
    while [ $# -gt 0 ]; do
      if [ "$1" = --metadata-file ]; then printf '{"containerimage.digest": "%s"}' "$FAKE_DIGEST" > "$2"; fi
      shift
    done
    exit 0 ;;
esac
exit 0
"""


def _publish(tmp_path: Path, registry: str) -> tuple[subprocess.CompletedProcess, list[str]]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(FAKE_DOCKER)
    docker.chmod(docker.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "docker.log"
    env = {**os.environ, "PATH": f"{bin_dir}:{os.environ['PATH']}", "FAKE_LOG": str(log), "FAKE_REGISTRY": registry,
           "FAKE_DIGEST": DIGEST, "GHCR_NAMESPACE": "ghcr.io/example"}
    done = subprocess.run(["sh", str(ROOT / "scripts" / "publish-provider-base.sh")], env=env, capture_output=True, text=True)
    return done, log.read_text().splitlines() if log.exists() else []


def test_a_version_not_published_yet_is_built_and_pushed_under_both_tags(tmp_path):
    done, calls = _publish(tmp_path, "absent")

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == DIGEST
    (build,) = [c for c in calls if c.startswith("buildx build")]
    version = script.sdk_version(ROOT)
    assert f"-t ghcr.io/example/musizeer-provider-base:{version.split('.')[0]}" in build
    assert f"-t ghcr.io/example/musizeer-provider-base:{version}" in build and "--push" in build


def test_a_published_version_is_never_pushed_again(tmp_path):
    done, calls = _publish(tmp_path, "published")

    assert done.returncode == 0, done.stderr
    assert done.stdout.strip() == DIGEST, "it says the digest the version already has"
    assert "never pushed again" in done.stderr
    assert not any(c.startswith("buildx build") for c in calls)


def test_a_registry_that_does_not_say_not_found_stops_it(tmp_path):
    done, calls = _publish(tmp_path, "unauthorized")

    assert done.returncode == 1
    assert "cannot tell whether" in done.stderr and "401" in done.stderr
    assert not any(c.startswith("buildx build") for c in calls), "an unknown answer is not an absent image"


# ---- the workflows ------------------------------------------------------------------------------


def _workflow(name: str) -> dict:
    return yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())


def test_the_images_workflow_tags_the_sdk_only_after_publishing_and_only_a_new_version():
    job = _workflow("images.yml")["jobs"]["provider-base"]
    assert job["permissions"] == {"contents": "write", "packages": "write"}
    steps = job["steps"]
    assert steps[0]["with"]["fetch-depth"] == 0, "the sdk-v tags are read"
    plan = next(i for i, s in enumerate(steps) if "sdk_release.py plan" in s.get("run", ""))
    publish = next(i for i, s in enumerate(steps) if "publish-provider-base.sh" in s.get("run", ""))
    tag = next(i for i, s in enumerate(steps) if 'git push origin "$TAG"' in s.get("run", ""))
    assert plan < publish < tag
    assert steps[plan]["id"] == "sdk" and steps[tag]["if"] == "steps.sdk.outputs.state == 'new'"
    assert "if" not in steps[publish], "the script itself skips a published version"


def test_every_pull_request_checks_the_sdk_version():
    job = _workflow("ci.yml")["jobs"]["sdk-version"]
    assert job["steps"][0]["with"]["fetch-depth"] == 0
    assert any(s.get("run") == "python3 scripts/sdk_release.py check" for s in job["steps"])
