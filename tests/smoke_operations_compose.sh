#!/usr/bin/env bash
# SPDX-FileCopyrightText: Copyright © 2026, Jared W. Cook
# SPDX-License-Identifier: AGPL-3.0-or-later
# Fixed synthetic fixture for disposable GitHub-hosted runners only.
set -euo pipefail
umask 077
if [[ "${GITHUB_ACTIONS:-}" != true || "${RUNNER_ENVIRONMENT:-}" != github-hosted ]]; then
    echo "This smoke test requires a disposable GitHub-hosted runner." >&2
    exit 1
fi

cd -- "$(dirname -- "${BASH_SOURCE[0]}")/.."
fixture="$(pwd)/tests/fixtures/operations_policy/runtime-compose.yml"
work="$(mktemp -d)"
project="operations-smoke-$(basename "$work" | tr '[:upper:]' '[:lower:]' | tr '.' '-')"
touch "$work/empty.env"
compose=(docker compose --project-directory "$work" --env-file "$work/empty.env" -p "$project" -f "$fixture")
filter="label=com.docker.compose.project=$project"

# A failed resource lookup is not evidence that the project is empty.
empty_project() {
    local containers networks volumes
    containers=$(docker ps -aq --filter "$filter") || return 1
    networks=$(docker network ls -q --filter "$filter") || return 1
    volumes=$(docker volume ls -q --filter "$filter") || return 1
    [[ -z "$containers" && -z "$networks" && -z "$volumes" ]]
}

# Never reuse an existing project. Cleanup is scoped to this fixture.
if ! empty_project; then
    rm -f -- "$work/empty.env"
    rmdir -- "$work"
    echo "Cannot confirm an empty Compose project" >&2
    exit 1
fi
cleanup() {
    local result=$?
    trap - EXIT
    if ! timeout 30s "${compose[@]}" down --timeout 5; then
        result=1
    fi
    if ! empty_project; then
        echo "Cannot verify Compose resource cleanup" >&2
        result=1
    fi
    rm -f -- "$work/empty.env"
    rmdir -- "$work" || result=1
    exit "$result"
}
trap cleanup EXIT

"${compose[@]}" config --quiet
timeout 120s "${compose[@]}" pull
timeout 60s "${compose[@]}" up --abort-on-container-exit --exit-code-from probe --no-build --pull never
container_id=$("${compose[@]}" ps -a -q probe)
[[ "$container_id" =~ ^[0-9a-f]{64}$ ]]
test "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project"}}' "$container_id")" = "$project"
test "$(docker inspect --format '{{index .Config.Labels "com.docker.compose.service"}}' "$container_id")" = probe
test "$(docker inspect --format '{{.State.ExitCode}}' "$container_id")" = 0
test "$(docker inspect --format '{{.State.Status}}' "$container_id")" = exited
test "$(docker inspect --format '{{.Config.User}}' "$container_id")" = "20001:20001"
test "$(docker inspect --format '{{.HostConfig.NetworkMode}}' "$container_id")" = none
test "$(docker inspect --format '{{.HostConfig.ReadonlyRootfs}}' "$container_id")" = true
test "$(docker inspect --format '{{.HostConfig.Privileged}}' "$container_id")" = false
test "$(docker inspect --format '{{json .HostConfig.CapDrop}}' "$container_id")" = '["ALL"]'
test "$(docker inspect --format '{{json .HostConfig.SecurityOpt}}' "$container_id")" = '["no-new-privileges:true"]'
test "$(docker inspect --format '{{.HostConfig.PidsLimit}}' "$container_id")" = 64
test "$(docker inspect --format '{{.HostConfig.Memory}}' "$container_id")" = 134217728
test "$(docker inspect --format '{{.HostConfig.NanoCpus}}' "$container_id")" = 500000000
test "$(docker inspect --format '{{len .HostConfig.PortBindings}}' "$container_id")" = 0
test "$(docker inspect --format '{{len .HostConfig.Binds}}' "$container_id")" = 0
test "$(docker inspect --format '{{len .HostConfig.Devices}}' "$container_id")" = 0
test "$(docker inspect --format '{{len .HostConfig.Tmpfs}}' "$container_id")" = 1
echo "PASS: Compose runtime isolation and resource limits"
