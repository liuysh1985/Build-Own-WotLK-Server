#!/bin/bash
# One-way migration of the WotLK runtime state to a remote host over SSH.
# Companion of sync-images-to-pc.sh (images); repo files go the git way
# (push origin, pull on the target).
#
# What moves:
#   DB    Cold copy of the whole MySQL data dir (<base>/runtime/db, the
#         ac-database /var/lib/mysql bind mount). No mysqldump: BOTH sides'
#         world/auth/db are stopped cleanly first; the dir is copied into
#         runtime/db.new and swapped in with two renames (crash-safe, and it
#         works even when the incumbent dir is root/999-owned), then chowned
#         to what the remote engine expects — rootful docker needs 999:999
#         (the mysql uid), rootless podman needs the login user; --db-owner
#         pins it, default auto: incumbent dir's uid:gid, else login user on
#         rootless podman, else 999:999. runtime/db.password travels with
#         it — the root password lives INSIDE the datadir (mysql.user), so
#         the local one wins on the remote. The remote's datadir path is
#         resolved with '<remote cli> inspect ac-database', so a remote
#         launched with a different --base-dir still lands in the right
#         place. Where root is unavoidable it is asked interactively, at
#         most twice: locally to READ a 999-owned source datadir, remotely
#         for the final chown when the ssh user can't chown.
#   DATA  rsync of <base>/runtime/data (maps/dbc/Cameras/vmaps/mmaps...).
#
# What does NOT move: conf/ (the repo owns it — apply on the remote with
# start-server.sh --refresh-conf), logs/.
#
# Bring-up after the copy: if the remote's db.password already matched, this
# script starts remote ac-database (waits for MySQL) and whichever world/auth
# containers ran before. If the password CHANGED, the remote is left DOWN: its
# existing containers were created with the old password baked into env +
# healthcheck, so they need 'bash start-server.sh' on the remote to recreate.
# The LOCAL stack is left STOPPED after a successful run. Root or rootless
# docker/podman on either side — the CLIs are auto-detected (local: docker ->
# podman; remote: probed over ssh).
set -o pipefail
CURRENT_DIR=$(cd `dirname $0`;pwd)

usage() {
    cat <<EOF
Usage: ${0##*/} --target-ip <ip> [OPTIONS]

Migrate local runtime state (MySQL data dir + runtime/data) to a remote host
over ssh. The remote's matching data is REPLACED. Both stacks are stopped for
the copy (local and remote world/auth/db); the local stack is left STOPPED
afterwards. The MySQL root password moves with the datadir (runtime/db.password
is synced too); if it changed on the remote, the remote is left down for
'start-server.sh' to recreate its containers.

Options:
  --target-ip <ip>        Target host (required)
  --port <port>           SSH port                              (default: 22)
  --user <user>           SSH user                              (default: your local username / ~/.ssh/config)
  --identity <file>       SSH private key                       (default: \$WOTLK_SSH_IDENTITY or ssh's own selection)
  --base-dir <dir>        Local base dir                        (default: \$WOTLK_BASE_DIR or ~/WotLK)
  --remote-base-dir <dir> Base dir on the target                (default: ~/WotLK; plain path, no spaces)
  --engine <name>         Local CLI: docker | podman | auto     (default: auto; remote CLI auto-detected)
  --db-owner <spec>       Remote datadir owner after the copy   (default: auto — the incumbent dir's uid:gid; fresh target: login user on rootless podman, else 999:999. 'user' forces the login user; sudo may be prompted on the remote)
  --skip-db               Only rsync runtime/data, no datadir copy
  --skip-data             Only copy the MySQL data dir, no rsync of runtime/data
  --no-delete             rsync runtime/data additively (never remove files the local copy lacks)
  --dry-run               Print the full plan; checks nothing, transfers nothing
  -h, --help              Show this help and exit

After a real run, on the remote (REQUIRED if the DB password changed):
  cd <remote folder> && git pull && bash start-server.sh --refresh-conf   # repo + conf first
  ...then point clients' realmlist at the new host if its IP changed.
EOF
}

TARGET_IP=""
SSH_PORT="22"
SSH_USER=""
SSH_ID="${WOTLK_SSH_IDENTITY:-}"
BASE_DIR="${WOTLK_BASE_DIR:-$HOME/WotLK}"
REMOTE_BASE="~/WotLK"
ENGINE_REQUEST="auto"
DB_OWNER="auto"
SKIP_DB=0
SKIP_DATA=0
RSYNC_DELETE="--delete"
DRY_RUN=0

while [ $# -gt 0 ]; do
    case "$1" in
        --target-ip)        TARGET_IP="$2"; shift 2 ;;
        --port)             SSH_PORT="$2"; shift 2 ;;
        --user)             SSH_USER="$2"; shift 2 ;;
        --identity)         SSH_ID="$2"; shift 2 ;;
        --base-dir)         BASE_DIR="$2"; shift 2 ;;
        --remote-base-dir)  REMOTE_BASE="$2"; shift 2 ;;
        --engine)           ENGINE_REQUEST="$2"; shift 2 ;;
        --db-owner)         DB_OWNER="$2"; shift 2 ;;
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
SSH_TARGET="${SSH_USER:+${SSH_USER}@}${TARGET_IP}"
SSH_ID_OPT=""
if [ -n "${SSH_ID}" ]; then
    [ "${DRY_RUN}" -eq 1 ] || [ -f "${SSH_ID}" ] || { echo "Identity file not found: ${SSH_ID}" >&2; exit 1; }
    # absolute path: local rsync may run under sudo (root's HOME differs).
    case "${SSH_ID}" in
        /*)  : ;;
        '~'*) SSH_ID="${HOME}${SSH_ID#\~}" ;;
        *)    SSH_ID="$(cd "$(dirname "${SSH_ID}")" && pwd)/$(basename "${SSH_ID}")" ;;
    esac
    SSH_ID_OPT="-i ${SSH_ID} -o IdentitiesOnly=yes"
fi
if [ "${SKIP_DB}" -eq 1 ] && [ "${SKIP_DATA}" -eq 1 ]; then
    echo "Nothing to do: --skip-db and --skip-data are both set." >&2
    exit 1
fi

RUNTIME_DIR="${BASE_DIR}/runtime"

# --- local CLI (raw docker/podman only — no compose needed to stop/exec/rsync)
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
    echo "Dry run — would migrate ${RUNTIME_DIR} to ${SSH_TARGET} via ssh -p ${SSH_PORT}${SSH_ID:+, key ${SSH_ID}}:"
    echo ""
    echo "  0. stop remote ac-worldserver/ac-authserver if running (quiet maps + DB writes)"
    if [ "${SKIP_DB}" -eq 0 ]; then
        echo "  1. stop local ac-worldserver/ac-authserver/ac-database if running (clean InnoDB shutdown)"
        echo "     stop remote ac-database too"
        echo "  2. DB  : rsync -rlpt --delete ${RUNTIME_DIR}/db/"
        echo "         -> ${TARGET_IP}:<remote /var/lib/mysql dir, from '<remote cli> inspect ac-database',"
        echo "            falling back to ${REMOTE_BASE}/runtime/db>.new        (staged copy)"
        echo "     mv db db.old; mv db.new db                                   (rename swap; db.old kept)"
        echo "     chown -R <owner> db   (--db-owner=${DB_OWNER}: auto = incumbent uid:gid; fresh: login"
        echo "       user on rootless podman, else 999:999 — plain chown, sudo -n, then one prompted sudo)"
        echo "     + copy db.password -> ${REMOTE_BASE}/runtime/db.password"
        echo "       (the root password lives inside the datadir; the local one now wins on the remote)"
        echo "  3. remote: start ac-database (wait for MySQL), then whichever world/auth ran before —"
        echo "     ONLY if the remote's db.password was identical; otherwise the remote stays DOWN and"
        echo "     needs 'bash start-server.sh' there to recreate containers against the new password"
    fi
    if [ "${SKIP_DATA}" -eq 0 ]; then
        echo "  4. DATA: rsync -avz ${RSYNC_DELETE} -e 'ssh -p ${SSH_PORT}' ${RUNTIME_DIR}/data/ ${TARGET_IP}:${REMOTE_BASE}/runtime/data/"
    fi
    echo ""
    if [ "${SKIP_DB}" -eq 0 ] && [ -f "${RUNTIME_DIR}/db/ibdata1" ] && [ ! -r "${RUNTIME_DIR}/db/ibdata1" ]; then
        echo "NOTE: local datadir is not readable as $(id -un) (999-owned?) — the rsync will run via sudo"
        echo "(one password prompt; ssh agent/keys stay usable via explicit env forwarding)."
    fi
    echo "The LOCAL stack is left STOPPED after a successful run — bring it back with 'bash start-server.sh'."
    echo "Not moved: conf/ (repo wins — run start-server.sh --refresh-conf on the remote), logs/."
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

# --- local datadir must exist and be a real (closed) MySQL data dir
if [ "${SKIP_DB}" -eq 0 ]; then
    if [ ! -f "${RUNTIME_DIR}/db/ibdata1" ] || [ ! -d "${RUNTIME_DIR}/db/mysql" ]; then
        echo "No MySQL data dir at ${RUNTIME_DIR}/db (expected ibdata1 + mysql/)." >&2
        echo "Start the local stack once first (bash start-server.sh), or pass --skip-db." >&2
        exit 1
    fi
    if [ ! -f "${RUNTIME_DIR}/db.password" ]; then
        echo "Missing ${RUNTIME_DIR}/db.password — the datadir's root password must travel with it." >&2
        exit 1
    fi
fi

# --- local read access: datadirs written by containers are often owned by the
#     image's mysql uid (999) and unreadable to a plain user. Elevate with
#     sudo ONCE upfront when needed, and keep ssh auth alive inside it
#     (agent socket, PATH, and an absolute known_hosts since root's HOME
#     differs). Never needed when the files are already readable.
NEED_SUDO=0
if [ "${SKIP_DB}" -eq 0 ] && [ ! -r "${RUNTIME_DIR}/db/ibdata1" ]; then NEED_SUDO=1; fi
if [ "${SKIP_DATA}" -eq 0 ] && [ -d "${RUNTIME_DIR}/data" ] && [ ! -r "${RUNTIME_DIR}/data" ]; then NEED_SUDO=1; fi
if [ "${NEED_SUDO}" -eq 1 ]; then
    command -v sudo >/dev/null 2>&1 || {
        echo "Local source files are not readable as $(id -un) and sudo is not installed." >&2
        echo "Fix ownership instead, e.g.: sudo chown -R $(id -u):$(id -g) ${RUNTIME_DIR}/db" >&2
        exit 1
    }
    echo "==> local source files need root to read — asking for sudo once"
    sudo -v || { echo "sudo failed." >&2; exit 1; }
fi

run_rsync() {
    if [ "${NEED_SUDO}" -eq 1 ]; then
        sudo env "SSH_AUTH_SOCK=${SSH_AUTH_SOCK}" "PATH=${PATH}" rsync \
            -e "ssh -p ${SSH_PORT} ${SSH_ID_OPT} -o UserKnownHostsFile=${HOME}/.ssh/known_hosts" "$@"
    else
        rsync -e "ssh -p ${SSH_PORT} ${SSH_ID_OPT}" "$@"
    fi
}

SSH_BASE="ssh -T -o ConnectTimeout=10 -p ${SSH_PORT} ${SSH_ID_OPT} ${SSH_TARGET}"

# --- remote CLI
REMOTE_CLI="$(${SSH_BASE} 'command -v docker >/dev/null 2>&1 && echo docker || { command -v podman >/dev/null 2>&1 && echo podman; }')" || REMOTE_CLI=""
if [ -z "${REMOTE_CLI}" ]; then
    echo "No docker/podman found on ${TARGET_IP} (ssh -p ${SSH_PORT}). Install one first." >&2
    exit 1
fi
R="${REMOTE_CLI}"

# --- remote datadir: ask the engine where /var/lib/mysql actually comes from
#     (works across engines and a remote launched with another --base-dir);
#     a fresh target (no container yet) falls back to the default layout.
REMOTE_DB_DIR=""
if [ "${SKIP_DB}" -eq 0 ]; then
    REMOTE_DB_DIR="$(${SSH_BASE} "${R} inspect -f '{{ range .Mounts }}{{ if eq .Destination \"/var/lib/mysql\" }}{{ .Source }}{{ end }}{{ end }}' ac-database" 2>/dev/null)" || REMOTE_DB_DIR=""
    if [ -z "${REMOTE_DB_DIR}" ]; then
        echo "warning: could not read the remote ac-database /var/lib/mysql mount (fresh target? no permission?)" >&2
        echo "         assuming ${REMOTE_BASE}/runtime/db" >&2
        REMOTE_DB_DIR="${REMOTE_BASE}/runtime/db"
    fi
    echo "remote MySQL data dir: ${TARGET_IP}:${REMOTE_DB_DIR}"
fi

# --- remote runtime dirs (the datadir itself is created as db.new by rsync)
${SSH_BASE} "mkdir -p ${REMOTE_BASE}/runtime ${REMOTE_BASE}/runtime/data" || {
    echo "Could not create ${REMOTE_BASE}/runtime on ${TARGET_IP}" >&2
    exit 1
}

STOPPED_REMOTE=""
STOPPED_LOCAL=""

restart_remote() {
    for c in ${STOPPED_REMOTE}; do
        echo "==> restarting remote ${c}"
        ${SSH_BASE} "${R} start ${c}" || echo "warning: could not restart ${c} — start it manually" >&2
    done
}

restart_local() {
    for c in ${STOPPED_LOCAL}; do
        echo "==> restarting local ${c}"
        "${LOCAL_CLI}" start "${c}" || echo "warning: could not restart ${c} — start it manually" >&2
    done
}

fail() {
    echo "$1" >&2
    echo "Migration incomplete. Rolling back stops..." >&2
    restart_remote
    restart_local
    echo "Fix the issue and re-run this script (every step is idempotent/resumable)." >&2
    exit 1
}

# --- stop remote world/auth (DB writes + read-only map data must be quiet)
REMOTE_RUNNING="$(${SSH_BASE} "${R} ps --format {{.Names}}")" || {
    echo "Could not list containers on ${TARGET_IP}" >&2
    exit 1
}
for c in ac-worldserver ac-authserver; do
    if echo "${REMOTE_RUNNING}" | grep -qx "${c}"; then
        echo "==> stopping remote ${c}"
        ${SSH_BASE} "${R} stop ${c}" || { restart_remote; exit 1; }
        STOPPED_REMOTE="${STOPPED_REMOTE} ${c}"
    fi
done

# --- 1. databases: cold copy of the whole MySQL data dir
REMOTE_PW_MATCHED=0
if [ "${SKIP_DB}" -eq 0 ]; then
    # clean shutdown order: world/auth first (no queries mid-flight), then MySQL.
    # -t 120 gives InnoDB room to shut down without being SIGKILLed into a
    # dirty datadir (docker/podman stop returns 0 even after the kill timeout).
    LOCAL_RUNNING="$("${LOCAL_CLI}" ps --format '{{.Names}}' 2>/dev/null)" || LOCAL_RUNNING=""
    for c in ac-worldserver ac-authserver ac-database; do
        if echo "${LOCAL_RUNNING}" | grep -qx "${c}"; then
            echo "==> stopping local ${c}"
            "${LOCAL_CLI}" stop -t 120 "${c}" || fail "Could not stop local ${c} (is the engine healthy?)."
            STOPPED_LOCAL="${STOPPED_LOCAL} ${c}"
        fi
    done

    if echo "${REMOTE_RUNNING}" | grep -qx ac-database; then
        echo "==> stopping remote ac-database"
        ${SSH_BASE} "${R} stop -t 120 ac-database" || fail "Could not stop remote ac-database."
        STOPPED_REMOTE="${STOPPED_REMOTE} ac-database"
    fi

    # remember the remote's password BEFORE overwriting it
    REMOTE_DB_PW_OLD="$(${SSH_BASE} "cat ${REMOTE_BASE}/runtime/db.password 2>/dev/null")" || REMOTE_DB_PW_OLD=""
    LOCAL_DB_PW="$(cat "${RUNTIME_DIR}/db.password")"

    # owner the remote engine expects, resolved BEFORE the swap:
    #   incumbent dir  -> its uid:gid (whatever the engine already accepted)
    #   fresh + rootless podman -> the login user
    #   fresh + rootful engine (docker, …) -> 999:999 (mysql uid)
    case "${DB_OWNER}" in
        user)
            DB_OWNER_SPEC="$(${SSH_BASE} 'echo $(id -u):$(id -g)')" ;;
        auto)
            DB_OWNER_SPEC="$(${SSH_BASE} "stat -c %u:%g ${REMOTE_DB_DIR} 2>/dev/null")" || DB_OWNER_SPEC=""
            if [ -z "${DB_OWNER_SPEC}" ]; then
                if [ "${R}" = podman ] && \
                   [ "$(${SSH_BASE} "podman info -f '{{.Host.Security.Rootless}}' 2>/dev/null")" = "true" ]; then
                    DB_OWNER_SPEC="$(${SSH_BASE} 'echo $(id -u):$(id -g)')"
                else
                    DB_OWNER_SPEC="999:999"
                fi
            fi ;;
        *)
            DB_OWNER_SPEC="${DB_OWNER}" ;;
    esac
    echo "remote datadir owner after copy: ${DB_OWNER_SPEC}"

    # staged copy + rename swap: works even when the incumbent dir is
    # root/999-owned (renaming needs write on the PARENT only), and a partial
    # copy never touches the live datadir.
    DB_NEW="${REMOTE_DB_DIR}.new"
    DB_OLD="${REMOTE_DB_DIR}.old"
    DB_OLD_CREATED=0
    ${SSH_BASE} "test -e ${REMOTE_DB_DIR}" && DB_OLD_CREATED=1
    echo "==> copying MySQL data dir ${RUNTIME_DIR}/db/ -> ${TARGET_IP}:${DB_NEW}/"
    run_rsync -rlptv --delete "${RUNTIME_DIR}/db/" "${SSH_TARGET}:${DB_NEW}/" \
        || fail "Datadir rsync failed. Do NOT start the remote MySQL on a partial copy — re-run to resume (${DB_NEW} is kept)."

    echo "==> swapping the new datadir into place"
    if ! ${SSH_BASE} "if [ -e ${REMOTE_DB_DIR} ]; then if [ -e ${DB_OLD} ]; then echo 'refusing: ${DB_OLD} already exists — remove it on the target first' >&2; exit 42; fi; mv ${REMOTE_DB_DIR} ${DB_OLD}; fi && mv ${DB_NEW} ${REMOTE_DB_DIR}"; then
        fail "Datadir swap failed (the renames need write on the parent of ${REMOTE_DB_DIR}; see the message above)."
    fi

    echo "==> chowning remote datadir to ${DB_OWNER_SPEC}"
    if ! ${SSH_BASE} "chown -R ${DB_OWNER_SPEC} ${REMOTE_DB_DIR}" 2>/dev/null; then
        if ! ${SSH_BASE} "sudo -n chown -R ${DB_OWNER_SPEC} ${REMOTE_DB_DIR}" 2>/dev/null; then
            echo "    (plain chown failed — asking for sudo on the remote, one prompt)"
            ssh -t -o ConnectTimeout=10 -p ${SSH_PORT} ${SSH_ID_OPT} "${SSH_TARGET}" \
                "chown -R ${DB_OWNER_SPEC} ${REMOTE_DB_DIR}" \
                || fail "Could not chown ${REMOTE_DB_DIR} to ${DB_OWNER_SPEC}. Data IS in place — fix manually on the target: sudo chown -R ${DB_OWNER_SPEC} ${REMOTE_DB_DIR}"
        fi
    fi

    echo "==> syncing db.password (the root password travels inside the datadir)"
    run_rsync -rlpt "${RUNTIME_DIR}/db.password" "${SSH_TARGET}:${REMOTE_BASE}/runtime/db.password" \
        || fail "Could not copy db.password to ${TARGET_IP}:${REMOTE_BASE}/runtime/."

    if [ "${REMOTE_DB_PW_OLD}" = "${LOCAL_DB_PW}" ]; then
        REMOTE_PW_MATCHED=1
        echo "==> starting remote ac-database"
        if ${SSH_BASE} "${R} start ac-database"; then
            # leave ac-database in STOPPED_REMOTE — re-starting a running
            # container is a no-op, and fail() paths can still bring it back.
            echo "    waiting for remote MySQL…"
            READY=0
            for _ in $(seq 1 60); do
                if ${SSH_BASE} "${R} exec ac-database sh -c 'mysqladmin ping -uroot -p\"\$MYSQL_ROOT_PASSWORD\" --silent'" >/dev/null 2>&1; then
                    READY=1; break
                fi
                sleep 2
            done
            [ "${READY}" -eq 1 ] || fail "Remote MySQL did not come up in 120s."
        else
            echo "warning: no ac-database container exists on the remote yet — run 'bash start-server.sh' there." >&2
        fi
    else
        echo "    remote DB password differs from the copied datadir's — leaving the remote stack DOWN."
        echo "    Its containers were created with the OLD password (env + healthcheck + conf);" >&2
        echo "    recreate them with 'bash start-server.sh' on the remote (see footer)." >&2
        # handled by start-server.sh, not by ${R} start — don't let fail()/restart_remote
        # bring back half a stack that can no longer authenticate.
        STOPPED_REMOTE=""
    fi
fi

# --- 2. runtime/data (maps/dbc/Cameras/vmaps/mmaps)
if [ "${SKIP_DATA}" -eq 0 ]; then
    if [ ! -d "${RUNTIME_DIR}/data" ]; then
        fail "Local ${RUNTIME_DIR}/data not found (needed for the data rsync; use --skip-data to skip)."
    fi
    echo "==> rsyncing ${RUNTIME_DIR}/data/ -> ${TARGET_IP}:${REMOTE_BASE}/runtime/data/ ${RSYNC_DELETE}"
    run_rsync -avz ${RSYNC_DELETE} "${RUNTIME_DIR}/data/" "${SSH_TARGET}:${REMOTE_BASE}/runtime/data/" \
        || fail "Data rsync failed (re-run to resume)."
fi

# --- 3. bring back the remote (world/auth if they ran; the DB was started above
#        only when the password matched — otherwise start-server.sh owns it)
restart_remote

echo ""
echo "Runtime migrated to ${TARGET_IP}:${REMOTE_BASE}/runtime"
if [ "${SKIP_DB}" -eq 0 ] && [ "${REMOTE_PW_MATCHED}" -eq 0 ]; then
    echo "NOTE: the MySQL root password CHANGED — the remote stack was left DOWN on purpose." >&2
    echo "      Recreate + start it with 'bash start-server.sh' on the remote." >&2
fi
echo "Next on the remote (repo files the git way: push here, git pull there):"
echo "  bash start-server.sh --refresh-conf"
echo "Reminders:"
echo "  - the root password moved with the datadir; the remote's runtime/db.password was overwritten."
if [ "${DB_OLD_CREATED:-0}" -eq 1 ]; then
    echo "  - previous remote datadir kept at ${REMOTE_DB_DIR}.old — delete it on the target once the new server checks out."
fi
echo "  - the LOCAL stack is left STOPPED — bring it back with 'bash start-server.sh'."
echo "  - clients' realmlist must point at this host if its IP changed (docs/server.md 'Update realmlist')."
