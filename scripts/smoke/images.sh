#!/usr/bin/env bash
# Start each image as UID 1000 (Docker, compose and the Kubernetes manifests) and as an
# arbitrary UID in group 0 (OpenShift), with a read-only root filesystem, and wait for HTTP.
# Usage: scripts/smoke/images.sh [tag]   (build first with `docker compose build`)
set -euo pipefail

tag="${1:-dev}"
registry="ghcr.io/esploro-group"
name="bondfoundry-image-smoke"
trap 'docker rm -fv "$name" >/dev/null 2>&1 || true' EXIT

check() {
  local image="$registry/bondfoundry-$1:$tag" port="$2" path="$3" user
  shift 3
  if [[ "$(docker image inspect --format '{{.Config.User}}' "$image")" =~ ^(|0|root)(:|$) ]]; then
    echo "FAIL $image runs as root by default" >&2
    return 1
  fi
  for user in 1000 1000660000:0; do
    docker run -d --name "$name" --read-only --tmpfs /tmp --user "$user" \
      -p "127.0.0.1::$port" "$@" "$image" >/dev/null
    local url
    url="http://$(docker port "$name" "$port/tcp")$path"
    if ! curl -fsS --retry 30 --retry-delay 1 --retry-all-errors -o /dev/null "$url" 2>/dev/null; then
      echo "FAIL $image as $user did not answer on $path" >&2
      docker logs "$name" >&2
      return 1
    fi
    docker rm -fv "$name" >/dev/null
    echo "ok   $image as $user"
  done
}

check engine 8000 /healthz
# The session database lives in /app/data, which a deployment mounts as a volume.
check agent 9000 /healthz -v /app/data
# nginx resolves the agent's host name when it starts.
check web 8080 / --add-host agent:127.0.0.1
