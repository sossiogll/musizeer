#!/bin/sh
# Publish the base image of the provider images to GHCR, for linux/amd64 and linux/arm64.
#
#   scripts/publish-provider-base.sh
#
# Tags: <namespace>/musizeer-provider-base:<contract> (the provider API version, the major version of
# the SDK: what every provider Dockerfile names in FROM) and :<SDK version>. Prints the digest of the
# multi-architecture index.
#
# A published version is never pushed again (ADR-0007 §6): when :<SDK version> already exists it says so,
# prints the digest it has and pushes nothing. A change of the image is a new SDK version
# (scripts/sdk_release.py). Only "not found" counts as absent: any other answer of the registry stops it.
#
#   GHCR_NAMESPACE   where to publish (default ghcr.io/sossiogll)
#
# Needs `docker login ghcr.io` with a token that may write packages (GitHub: write:packages). A new
# package is private and stays so: its visibility is changed on GitHub, never here. The image carries
# org.opencontainers.image.source, which links the package to the repository it is built from.
# Builds with the buildx builder musizeer-publish (docker-container driver: the one that pushes an image
# for several platforms), created when missing. scripts/build-provider-image.sh, for images under test,
# never pushes here.
set -eu

ROOT=$(cd "$(dirname "$0")/.." && pwd)
NAMESPACE=${GHCR_NAMESPACE:-ghcr.io/sossiogll}
BUILDER=musizeer-publish
PLATFORMS=linux/amd64,linux/arm64

SDK_VERSION=$(sed -n 's/^version = "\(.*\)"$/\1/p' "$ROOT/sdk/pyproject.toml" | head -1)
CONTRACT=${SDK_VERSION%%.*}
[ -n "$SDK_VERSION" ] && [ -n "$CONTRACT" ] || { echo "cannot read the SDK version from sdk/pyproject.toml" >&2; exit 1; }
IMAGE=$NAMESPACE/musizeer-provider-base

META=$(mktemp)
ANSWER=$(mktemp)
trap 'rm -f "$META" "$ANSWER"' EXIT

# Is this version published already? "not found" is the only answer that means no.
if docker buildx imagetools inspect "$IMAGE:$SDK_VERSION" --format '{{json .Manifest}}' >"$ANSWER" 2>&1; then
  DIGEST=$(sed -n 's/.*"digest": *"\(sha256:[0-9a-f]\{64\}\)".*/\1/p' "$ANSWER" | head -1)
  [ -n "$DIGEST" ] || { echo "$IMAGE:$SDK_VERSION exists but its digest could not be read" >&2; exit 1; }
  echo "== $IMAGE:$SDK_VERSION is published already and is never pushed again: a change needs a new SDK version" >&2
  echo "$DIGEST"
  exit 0
fi
if ! grep -q 'not found' "$ANSWER"; then
  echo "cannot tell whether $IMAGE:$SDK_VERSION is published:" >&2
  cat "$ANSWER" >&2
  exit 1
fi

docker buildx inspect "$BUILDER" >/dev/null 2>&1 || docker buildx create --name "$BUILDER" --driver docker-container >/dev/null

# GHCR reads the repository, the description and the license of a multi-platform image from the
# annotations of its index: the same values as the labels of the Dockerfile.
set --
for key in org.opencontainers.image.source org.opencontainers.image.description org.opencontainers.image.licenses; do
  value=$(sed -n "s|.*$key=\"\([^\"]*\)\".*|\1|p" "$ROOT/provider-base/Dockerfile" | head -1)
  [ -z "$value" ] || set -- "$@" --annotation "index:$key=$value"
done

echo "== $IMAGE:$CONTRACT and :$SDK_VERSION ($PLATFORMS)" >&2
docker buildx build --builder "$BUILDER" --platform "$PLATFORMS" --provenance=false --sbom=false \
  -f "$ROOT/provider-base/Dockerfile" -t "$IMAGE:$CONTRACT" -t "$IMAGE:$SDK_VERSION" "$@" \
  --metadata-file "$META" --push "$ROOT/sdk" >&2

DIGEST=$(sed -n 's/.*"containerimage.digest": *"\(sha256:[0-9a-f]\{64\}\)".*/\1/p' "$META" | head -1)
[ -n "$DIGEST" ] || { echo "could not read the digest of the pushed index" >&2; exit 1; }
echo "$DIGEST"
