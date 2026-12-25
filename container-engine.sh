#!/bin/bash
# container-engine.sh — shared docker/podman engine detection for this repo's
# scripts (start-server.sh, stop-server.sh, extract-maps.sh). Source it, don't
# execute it.
#
# Caller contract — set BEFORE calling container_engine_init:
#   ENGINE_REQUEST   "docker" | "podman" | "auto"  (from --engine / WOTLK_CONTAINER_ENGINE)
#   DRY_RUN          1 when the caller only prints commands (relaxes host checks)
#
# Outputs on success (return 0):
#   ENGINE           "docker" | "podman"
#   CONTAINER_CLI    raw CLI for ps / image inspect / restart / attach
#   COMPOSE_CMD      bash array with the working compose command:
#                    (docker compose) | (podman-compose) | (podman compose)
#
# Notes:
#   - amd64 only: the acore/ac-wotlk-* images and this stack are built and
#     tested for x86-64; real runs abort early on other arches. --dry-run only
#     warns, so the scripts stay testable on non-amd64 laptops.
#   - podman needs a compose implementation: `podman-compose` (>= 1.2, preferred
#     — the fork's base compose uses long-form depends_on conditions) or the
#     `podman compose` subcommand, which itself just delegates to one of them.
#   - DOCKER_* env var names (DOCKER_IMAGE_TAG, DOCKER_VOL_*, the mem_limit
#     tunables, ...) are pure YAML interpolation names — they work identically
#     under podman and are deliberately NOT renamed.

container_engine_install_hint() {
    local id="" id_like=""
    if [ -r /etc/os-release ]; then
        id=$(. /etc/os-release && echo "${ID:-}")
        id_like=$(. /etc/os-release && echo "${ID_LIKE:-}")
    fi
    case " ${id} ${id_like} " in
        *" arch "*)
            echo "sudo pacman -S podman podman-compose aardvark-dns fuse-overlayfs" ;;
        *" fedora "*|*" rhel "*|*" centos "*)
            echo "sudo dnf install podman podman-compose" ;;
        *" debian "*|*" ubuntu "*)
            echo "sudo apt install podman podman-compose   # older releases: pipx install podman-compose" ;;
        *)
            echo "install podman plus a compose implementation, e.g.: pip install --user podman-compose" ;;
    esac
}

# ver_ge NEW MIN — true when NEW >= MIN (dotted versions, sort -V based).
container_engine_ver_ge() {
    [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n1)" = "$2" ]
}

container_engine_try_docker() {
    command -v docker >/dev/null 2>&1 || return 1
    # The compose v2 CLI plugin reports its version without a daemon — a plain
    # "is the plugin there" probe; daemon reachability is checked separately.
    docker compose version >/dev/null 2>&1 || return 1
    ENGINE="docker"
    CONTAINER_CLI="docker"
    COMPOSE_CMD=(docker compose)
    return 0
}

container_engine_try_podman() {
    command -v podman >/dev/null 2>&1 || return 1
    ENGINE="podman"
    CONTAINER_CLI="podman"
    if command -v podman-compose >/dev/null 2>&1; then
        local ver
        ver=$(podman-compose --version 2>/dev/null | grep -oE '[0-9]+(\.[0-9]+)+' | head -n1)
        if [ -n "${ver}" ] && ! container_engine_ver_ge "${ver}" "1.2"; then
            echo "podman-compose ${ver} is too old: the fork's base compose needs long-form depends_on conditions (service_healthy / service_completed_successfully) — podman-compose >= 1.2 required." >&2
            echo "Upgrade hint for this distro:" >&2
            echo "  $(container_engine_install_hint)" >&2
            return 1
        fi
        COMPOSE_CMD=(podman-compose)
    elif podman compose version >/dev/null 2>&1; then
        # 'podman compose' (podman >= 4.7) delegates to an installed
        # podman-compose/docker-compose; nothing left to check here.
        COMPOSE_CMD=(podman compose)
    else
        echo "podman found but no compose implementation behind it — need podman-compose >= 1.2 (or the 'podman compose' subcommand wired to one)." >&2
        echo "Install hint for this distro:" >&2
        echo "  $(container_engine_install_hint)" >&2
        return 1
    fi
    return 0
}

# Engine reachability + host capability checks. Errors only on things that
# would break a real run; skipped entirely under DRY_RUN.
container_engine_host_checks() {
    if [ "${DRY_RUN:-0}" -eq 1 ]; then
        return 0
    fi
    if ! "${CONTAINER_CLI}" info >/dev/null 2>&1; then
        echo "Cannot reach the ${CONTAINER_CLI} engine ('${CONTAINER_CLI} info' failed)." >&2
        case "${ENGINE}" in
            docker) echo "Is the docker daemon running? (systemctl status docker)" >&2 ;;
            podman) echo "Rootless podman needs /etc/subuid + /etc/subgid ranges for this user and working newuidmap/newgidmap." >&2 ;;
        esac
        return 1
    fi
    [ "${ENGINE}" = "podman" ] || return 0
    if [ "$(uname -s)" != "Linux" ]; then
        return 0
    fi
    # SELinux: docker-compose.podman.yml (security_opt label=disable), appended
    # by the start/stop scripts on podman, is what makes the runtime bind mounts
    # pass under enforcing mode — surface it so nobody debugs EACCES blind.
    if command -v getenforce >/dev/null 2>&1 && [ "$(getenforce 2>/dev/null)" = "Enforcing" ]; then
        echo "note: SELinux enforcing — docker-compose.podman.yml (label=disable) is required and loaded by these scripts" >&2
    fi
    # mem_limit/memswap_limit enforcement needs cgroup v2; rootless on v1 silently ignores them.
    if [ "$(stat -fc %T /sys/fs/cgroup 2>/dev/null)" != "cgroup2fs" ]; then
        echo "warning: cgroup v1 detected — rootless podman cannot enforce the mem_limit caps; run podman as root or use a cgroup v2 host" >&2
    fi
}

# container_engine_init [requested] — requested: docker|podman|auto (default auto).
container_engine_init() {
    local requested="${1:-auto}"
    ENGINE=""
    CONTAINER_CLI=""
    COMPOSE_CMD=()

    case "$(uname -m)" in
        x86_64|amd64) : ;;
        *)
            if [ "${DRY_RUN:-0}" -eq 1 ]; then
                echo "warning: this stack is amd64-only; $(uname -m) passes here only because --dry-run starts nothing" >&2
            else
                echo "Unsupported architecture: $(uname -m) — the acore images and this stack are amd64 only." >&2
                return 1
            fi ;;
    esac

    case "${requested}" in
        ""|auto)
            if container_engine_try_docker; then :
            elif container_engine_try_podman; then :
            else
                echo "No working container engine found: need 'docker compose' or podman + a compose implementation." >&2
                echo "Install hint for this distro:" >&2
                echo "  $(container_engine_install_hint)" >&2
                return 1
            fi ;;
        docker)
            if ! container_engine_try_docker; then
                echo "Engine 'docker' requested but 'docker compose' does not work — is docker + the compose plugin installed?" >&2
                return 1
            fi ;;
        podman)
            if ! container_engine_try_podman; then
                echo "Engine 'podman' requested but no working podman compose was found." >&2
                echo "Install hint for this distro:" >&2
                echo "  $(container_engine_install_hint)" >&2
                return 1
            fi ;;
        *)
            echo "Unknown engine '${requested}' (use: docker | podman | auto)." >&2
            return 1 ;;
    esac

    container_engine_host_checks
}
