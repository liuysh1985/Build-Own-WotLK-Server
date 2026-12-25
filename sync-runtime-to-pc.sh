#!/bin/bash
# One-way migration of the WotLK runtime state to a remote host over SSH.
# Companion of sync-images-to-pc.sh (images); repo files go the git way
# (push origin, pull on the target).
#
# What moves:
#   DB    mysqldump --single-transaction of acore_auth / acore_world /
#         acore_characters / acore_playerbots, streamed through ssh straight
#         into the remote ac-database container (gzip in flight; the dump has
#         CREATE DATABASE IF NOT EXISTS + DROP TABLE IF EXISTS, so it replaces
#         whatever the remote had).
#   DATA  rsync of <base>/runtime/data (maps/dbc/Cameras/vmaps/mmaps...).
#
# What does NOT move: conf/ (the repo owns it — apply on the remote with
# start-server.sh --refresh-conf), logs/, the MySQL root password (server-level,
# stays as the remote generated it; the dump never contains it).
#
# Remote orchestration: world/auth are stopped first (DB writes + read-only map
# data), restored against, then started again if they were up. Root or rootless
# docker/podman on either side — the CLIs are auto-detected (local: docker ->
# podman; remote: probed over ssh).
set -o pipefail
CURRENT_DIR=$(cd `dirname $0`;pwd)

DBS="acore_auth acore_world acore_characters acore_playerbots"

usage() {
    cat <<EOF
Usage: ${0##*/} --target-ip <ip> [OPTIONS]

Migrate local runtime state (databases + runtime/data) to a remote host over
ssh. The remote's matching data is REPLACED. World/auth on the remote are
stopped during the DB restore and restarted after if they were running.

Options:
  --target-ip <ip>        Target host (required)
  --port <port>           SSH port                              (default: 22)
  --base-dir <dir>        Local base dir                        (default: \$WOTLK_BASE_DIR or ~/WotLK)
  --remote-base-dir <dir> Base dir on the target                (default: ~/WotLK; plain path, no spaces)
  --engine <name>         Local CLI: docker | podman | auto     (default: auto; remote CLI auto-detected)
  --skip-db               Only rsync runtime/data, no dump/restore
  --skip-data             Only dump/restore the databases, no rsync
  --no-delete             rsync runtime/data additively (never remove files the local copy lacks)
  --dry-run               Print the full plan; checks nothing, transfers nothing
  -h, --help              Show this help and exit

After a real run, on the remote if this host takes over as THE server:
  cd <remote folder> && git pull && bash start-server.sh --refresh-conf   # repo + conf first
  ...then point clients' realmlist at the new host if its IP changed.
EOF
}

TARGET_IP=""
SSH_PORT="22"
BASE_DIR="${WOTLK_BASE_DIR:-$HOME/WotLK}"
REMOTE_BASE="~/WotLK"
ENGINE_REQUEST="auto"
SKIP_DB=0
SKIP_DATA=0
RSYNC_DELETE="--delete"
DRY_RUN=0

while [ $# -gt 0 ]; do
    case "$1" in
        --target-ip)        TARGET_IP="$2"; shift 2 ;;
        --port)             SSH_PORT="$2"; shift 2 ;;
        --base-dir)         BASE_DIR="$2"; shift 2 ;;
        --remote-base-dir)  REMOTE_BASE="$2"; shift 2 ;;
        --engine)           ENGINE_REQUEST="$2"; shift 2 ;;
        --skip-db)          SKIP_DB=1; shift ;;
        --skip-data)        SKIP_DATA=1; shift ;;
        --no-delete)        RSYNC_DELETE=""; shift ;;
        --dry-run)          DRY_RUN=1; shift ;;
        -h|--help)          usage; exit 0 ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 1 ;;
    esac
done

if [ -z "${TARGET_IP}" ]; then
    echo "Error: --target-ip is required." >&2
    usage >&2
    exit 1
fi
if [ "${SKIP_DB}" -eq 1 ] && [ "${SKIP_DATA}" -eq 1 ]; then
    echo "Nothing to do: --skip-db and --skip-data are both set." >&2
    exit 1
fi

RUNTIME_DIR="${BASE_DIR}/runtime"

# --- local CLI (raw docker/podman only — no compose needed to exec/rsync)
detect_local_cli() {
    case "$1" in
        auto)
            if command -v docker >/dev/null 2>&1; then echo docker
            elif command -v podman >/dev/null 2>&1; then echo podman
            else return 1; fi ;;
        docker|podman)
            command -v "$1" >/dev/null 2>&1 || return 1
            echo "$1" ;;
        *) return 2 ;;
    esac
}

if [ "${DRY_RUN}" -eq 1 ]; then
    LOCAL_CLI="$(detect_local_cli "${ENGINE_REQUEST}")" || LOCAL_CLI="<local cli>"
    echo "Dry run — would migrate ${RUNTIME_DIR} to ${TARGET_IP} via ssh -p ${SSH_PORT}:"
    echo ""
    echo "  0. stop remote ac-worldserver/ac-authserver if running"
    if [ "${SKIP_DB}" -eq 0 ]; then
        echo "  1. DB  : ${LOCAL_CLI} exec ac-database mysqldump --single-transaction --databases ${DBS}"
        echo "       | gzip | ssh ${TARGET_IP} '<remote cli> exec -i ac-database mysql …'   (gzipped in flight)"
    fi
    if [ "${SKIP_DATA}" -eq 0 ]; then
        echo "  2. DATA: rsync -avz ${RSYNC_DELETE} -e 'ssh -p ${SSH_PORT}' ${RUNTIME_DIR}/data/ ${TARGET_IP}:${REMOTE_BASE}/runtime/data/"
    fi
    echo "  3. restart whichever remote containers were stopped"
    echo ""
    echo "Not moved: conf/ (repo wins — run start-server.sh --refresh-conf on the remote), logs/,"
    echo "MySQL root password (server-level; stays as the remote generated it)."
    exit 0
fi

LOCAL_CLI="$(detect_local_cli "${ENGINE_REQUEST}")"
case $? in
    1) echo "No working container CLI found locally (need docker or podman; --engine to pick)." >&2; exit 1 ;;
    2) echo "Unknown engine '${ENGINE_REQUEST}' (use: docker | podman | auto)." >&2; exit 1 ;;
esac

if [ ! -d "${RUNTIME_DIR}" ]; then
    echo "Runtime dir not found: ${RUNTIME_DIR}" >&2
    echo "Set --base-dir or run start-server.sh first." >&2
    exit 1
fi

SSH_BASE="ssh -T -o ConnectTimeout=10 -p ${SSH_PORT} ${TARGET_IP}"

# --- remote CLI
REMOTE_CLI="$(${SSH_BASE} 'command -v docker >/dev/null 2>&1 && echo docker || { command -v podman >/dev/null 2>&1 && echo podman; }')" || REMOTE_CLI=""
if [ -z "${REMOTE_CLI}" ]; then
    echo "No docker/podman found on ${TARGET_IP} (ssh -p ${SSH_PORT}). Install one first." >&2
    exit 1
fi
R="${REMOTE_CLI}"

# --- local DB container must be up for mysqldump
if [ "${SKIP_DB}" -eq 0 ]; then
    if ! "${LOCAL_CLI}" ps --format '{{.Names}}' 2>/dev/null | grep -qx ac-database; then
        echo "Local ac-database is not running — needed to dump the databases." >&2
        echo "Start the local stack first (bash start-server.sh), or pass --skip-db." >&2
        exit 1
    fi
fi

# --- remote runtime dirs
${SSH_BASE} "mkdir -p ${REMOTE_BASE}/runtime/data" || {
    echo "Could not create ${REMOTE_BASE}/runtime/data on ${TARGET_IP}" >&2
    exit 1
}

# --- stop remote world/auth (DB writes + read-only map data must be quiet)
STOPPED=""

restart_remote() {
    for c in ${STOPPED}; do
        echo "==> restarting remote ${c}"
        ${SSH_BASE} "${R} start ${c}" || echo "warning: could not restart ${c} — start it manually" >&2
    done
}

fail() {
    echo "$1" >&2
    echo "Migration incomplete. Stopped earlier: ${STOPPED:-none}." >&2
    echo "To resume: fix the issue and re-run; to undo the stop: ${R} start ${STOPPED}" >&2
    exit 1
}

REMOTE_RUNNING="$(${SSH_BASE} "${R} ps --format {{.Names}}")" || {
    echo "Could not list containers on ${TARGET_IP}" >&2
    exit 1
}
for c in ac-worldserver ac-authserver; do
    if echo "${REMOTE_RUNNING}" | grep -qx "${c}"; then
        echo "==> stopping remote ${c}"
        ${SSH_BASE} "${R} stop ${c}" || { restart_remote; exit 1; }
        STOPPED="${STOPPED} ${c}"
    fi
done

# --- 1. databases: mysqldump -> gzip -> ssh -> mysql
if [ "${SKIP_DB}" -eq 0 ]; then
    if ! echo "${REMOTE_RUNNING}" | grep -qx ac-database; then
        echo "==> starting remote ac-database (was down)"
        ${SSH_BASE} "${R} start ac-database" || fail "Could not start remote ac-database."
        STARTED_DB=1
        # wait for MySQL to accept connections
        echo "    waiting for remote MySQL…"
        READY=0
        for _ in $(seq 1 60); do
            if ${SSH_BASE} "${R} exec ac-database sh -c 'mysqladmin ping -uroot -p\"\$MYSQL_ROOT_PASSWORD\" --silent'" >/dev/null 2>&1; then
                READY=1; break
            fi
            sleep 2
        done
        [ "${READY}" -eq 1 ] || fail "Remote MySQL did not come up in 120s."
    fi

    echo "==> dumping ${DBS} (single-transaction) and restoring on ${TARGET_IP}"
    DUMP_CMD='exec mysqldump -uroot -p"$MYSQL_ROOT_PASSWORD" --single-transaction --set-gtid-purged=OFF --default-character-set=utf8mb4 --routines --events --databases '"${DBS}"
    LOAD_CMD="${R} exec -i ac-database sh -c 'mysql -uroot -p\"\$MYSQL_ROOT_PASSWORD\" --default-character-set=utf8mb4'"
    "${LOCAL_CLI}" exec ac-database sh -c "${DUMP_CMD}" | gzip \
        | ${SSH_BASE} "${LOAD_CMD}" \
        || { restart_remote; fail "DB dump/restore failed (partial restore possible — re-run to replace)."; }
    echo "    databases restored on ${TARGET_IP}"
fi

# --- 2. runtime/data (maps/dbc/Cameras/vmaps/mmaps)
if [ "${SKIP_DATA}" -eq 0 ]; then
    if [ ! -d "${RUNTIME_DIR}/data" ]; then
        fail "Local ${RUNTIME_DIR}/data not found (needed for the data rsync; use --skip-data to skip)."
    fi
    echo "==> rsyncing ${RUNTIME_DIR}/data/ -> ${TARGET_IP}:${REMOTE_BASE}/runtime/data/ ${RSYNC_DELETE}"
    rsync -avz ${RSYNC_DELETE} -e "ssh -p ${SSH_PORT}" \
        "${RUNTIME_DIR}/data/" "${TARGET_IP}:${REMOTE_BASE}/runtime/data/" \
        || { restart_remote; fail "Data rsync failed (re-run to resume)."; }
fi

# --- 3. bring back what we stopped
restart_remote

echo ""
echo "Runtime migrated to ${TARGET_IP}:${REMOTE_BASE}/runtime"
echo "Next on the remote (repo files the git way: push here, git pull there):"
echo "  bash start-server.sh --refresh-conf"
echo "Reminders:"
echo "  - world/auth were restarted if they ran before; the DB restore alone already includes locale data."
echo "  - clients' realmlist must point at this host if its IP changed (docs/server.md 'Update realmlist')."
