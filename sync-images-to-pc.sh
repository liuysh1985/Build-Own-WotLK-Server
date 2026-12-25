#!/bin/bash
# One-way sync of locally built/pulled container images to the WotLK server PC
# over SSH:  <local cli> save | gzip | ssh <remote> '<remote cli> load'
# Works with docker and/or podman on either side (the archive format is
# compatible; both CLIs auto-detect gzip on load; podman stores the loaded
# images as localhost/acore/... — bare acore/... refs still resolve to them).
# Every load is verified remotely afterwards via image inspect. Companion of
# sync-runtime-to-pc.sh (databases + map data); repo files go the git way.
set -o pipefail
CURRENT_DIR=$(cd `dirname $0`;pwd)

# Stack images (see the fork's docker-compose.yml); --tag picks the tag,
# --image replaces the whole list.

usage() {
    cat <<EOF
Usage: ${0##*/} --target-ip <ip> [OPTIONS]

Stream local container images to a remote host over SSH and load them there
(docker/podman on either side). Default images: the five acore/ac-wotlk-*
stack images at --tag.

Options:
  --target-ip <ip>    Target host (required)
  --port <port>       SSH port                             (default: 22)
  --user <user>       SSH user                             (default: your local username / ~/.ssh/config)
  --identity <file>   SSH private key                      (default: \$WOTLK_SSH_IDENTITY or ssh's own selection)
  --tag <tag>         Image tag of the default image list  (default: \$DOCKER_IMAGE_TAG or master)
  --image <ref>       Sync this image instead of the defaults; repeatable
  --engine <name>     Local CLI: docker | podman | auto    (default: auto; remote CLI is auto-detected)
  --skip-missing      Warn and skip images missing locally instead of failing
  --no-compress       Don't gzip the stream (faster only on very fast LAN, images are already layered)
  --dry-run           Show what would be streamed; checks nothing, transfers nothing
  -h, --help          Show this help and exit

Examples:
  ${0##*/} --target-ip 192.168.34.66 --tag v20261113
  ${0##*/} --target-ip 192.168.34.66 --image acore/ac-wotlk-worldserver:v20261113 --skip-missing
EOF
}

TARGET_IP=""
SSH_PORT="22"
SSH_USER=""
SSH_ID="${WOTLK_SSH_IDENTITY:-}"
TAG="${DOCKER_IMAGE_TAG:-master}"
IMAGES=()
ENGINE_REQUEST="auto"
SKIP_MISSING=0
COMPRESS=1
DRY_RUN=0

while [ $# -gt 0 ]; do
    case "$1" in
        --target-ip)   TARGET_IP="$2"; shift 2 ;;
        --port)        SSH_PORT="$2"; shift 2 ;;
        --user)        SSH_USER="$2"; shift 2 ;;
        --identity)    SSH_ID="$2"; shift 2 ;;
        --tag)         TAG="$2"; shift 2 ;;
        --image)       IMAGES+=("$2"); shift 2 ;;
        --engine)      ENGINE_REQUEST="$2"; shift 2 ;;
        --skip-missing) SKIP_MISSING=1; shift ;;
        --no-compress) COMPRESS=0; shift ;;
        --dry-run)     DRY_RUN=1; shift ;;
        -h|--help)     usage; exit 0 ;;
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
    SSH_ID_OPT="-i ${SSH_ID} -o IdentitiesOnly=yes"
fi

# --- local CLI (only the raw docker/podman command is needed here, no compose)
LOCAL_CLI=""
case "${ENGINE_REQUEST}" in
    auto)
        if command -v docker >/dev/null 2>&1; then LOCAL_CLI="docker"
        elif command -v podman >/dev/null 2>&1; then LOCAL_CLI="podman"
        else
            echo "No container CLI found: install docker or podman locally." >&2
            exit 1
        fi ;;
    docker|podman)
        command -v "${ENGINE_REQUEST}" >/dev/null 2>&1 || {
            echo "Engine '${ENGINE_REQUEST}' requested but '${ENGINE_REQUEST}' is not installed locally." >&2
            exit 1
        }
        LOCAL_CLI="${ENGINE_REQUEST}" ;;
    *)
        echo "Unknown engine '${ENGINE_REQUEST}' (use: docker | podman | auto)." >&2
        exit 1 ;;
esac

if [ ${#IMAGES[@]} -eq 0 ]; then
    for part in db-import worldserver authserver client-data tools; do
        IMAGES+=("acore/ac-wotlk-${part}:${TAG}")
    done
fi

if [ "${DRY_RUN}" -eq 1 ]; then
    echo "Dry run — would stream to ${SSH_TARGET} via ssh -p ${SSH_PORT}${SSH_ID:+, key ${SSH_ID}}:"
    echo ""
    echo "  local CLI : ${LOCAL_CLI}   (remote CLI auto-detected over ssh)"
    echo "  images    :"
    for img in "${IMAGES[@]}"; do echo "    ${img}"; done
    echo ""
    echo "  ${LOCAL_CLI} save ${IMAGES[*]} $( [ "${COMPRESS}" -eq 1 ] && echo "| gzip |" ) ssh -T -p ${SSH_PORT} ${SSH_ID_OPT} ${SSH_TARGET} '<remote cli> load'"
    echo ""
    echo "Note: docker load / podman load detect the gzip stream automatically."
    exit 0
fi

# --- local presence check
OK_IMAGES=()
MISSING=()
for img in "${IMAGES[@]}"; do
    if "${LOCAL_CLI}" image inspect "${img}" >/dev/null 2>&1; then
        OK_IMAGES+=("${img}")
    else
        MISSING+=("${img}")
    fi
done

if [ ${#MISSING[@]} -gt 0 ]; then
    echo "Missing locally (${LOCAL_CLI}):" >&2
    for img in "${MISSING[@]}"; do echo "  ${img}" >&2; done
    if [ "${SKIP_MISSING}" -eq 0 ]; then
        echo "Build them (in the azerothcore-wotlk clone: DOCKER_IMAGE_TAG=${TAG} docker compose build)," >&2
        echo "pull them, narrow the list with --image, or continue without them with --skip-missing." >&2
        exit 1
    fi
    echo "warning: skipping ${#MISSING[@]} missing image(s)" >&2
fi
[ ${#OK_IMAGES[@]} -gt 0 ] || { echo "Nothing to sync." >&2; exit 1; }

# --- remote CLI detection
REMOTE_CLI="$(ssh -T -o ConnectTimeout=10 -p "${SSH_PORT}" ${SSH_ID_OPT} "${SSH_TARGET}" \
    'command -v docker >/dev/null 2>&1 && echo docker || { command -v podman >/dev/null 2>&1 && echo podman; }')" || REMOTE_CLI=""
if [ -z "${REMOTE_CLI}" ]; then
    echo "No docker/podman found on ${TARGET_IP} (ssh -p ${SSH_PORT}). Install one first." >&2
    exit 1
fi

# rough size of what goes over the wire (best effort; docker/podman both expose .Size)
TOTAL_BYTES=0
for img in "${OK_IMAGES[@]}"; do
    sz="$("${LOCAL_CLI}" image inspect -f '{{.Size}}' "${img}" 2>/dev/null)" || sz=""
    case "${sz}" in (''|*[!0-9]*) : ;; *) TOTAL_BYTES=$((TOTAL_BYTES + sz)) ;; esac
done
echo "Syncing ${#OK_IMAGES[@]} image(s), ~$((TOTAL_BYTES / 1024 / 1024 / 1024)) GiB uncompressed, to ${TARGET_IP}:"
for img in "${OK_IMAGES[@]}"; do echo "  ${img}"; done
echo "  ${LOCAL_CLI} -> ssh -p ${SSH_PORT} -> ${REMOTE_CLI} $( [ "${COMPRESS}" -eq 1 ] && echo '(gzipped)')"
echo ""

# --- stream: save | [gzip] | ssh 'load'   (load auto-detects gzip)
if [ "${COMPRESS}" -eq 1 ]; then
    "${LOCAL_CLI}" save "${OK_IMAGES[@]}" | gzip | ssh -T -p "${SSH_PORT}" ${SSH_ID_OPT} "${SSH_TARGET}" "${REMOTE_CLI} load"
else
    "${LOCAL_CLI}" save "${OK_IMAGES[@]}" | ssh -T -p "${SSH_PORT}" ${SSH_ID_OPT} "${SSH_TARGET}" "${REMOTE_CLI} load"
fi
RC=$?

echo ""
if [ ${RC} -eq 0 ]; then
    # --- verify the load landed; podman fully-qualifies registry-less images
    # as localhost/<name> — print the stored refs so the prefix is visible at
    # sync time (bare acore/... refs still resolve to them).
    echo "==> verifying on ${TARGET_IP}"
    MISSING_REMOTE=()
    for img in "${OK_IMAGES[@]}"; do
        stored="$(ssh -T -o ConnectTimeout=10 -p "${SSH_PORT}" ${SSH_ID_OPT} "${SSH_TARGET}" \
            "${REMOTE_CLI} image inspect -f '{{range .RepoTags}}{{.}} {{end}}' '${img}'" 2>/dev/null)" || stored=""
        if [ -n "${stored}" ]; then
            echo "  OK  ${img}  ->  ${stored}"
        else
            MISSING_REMOTE+=("${img}")
            echo "  MISSING  ${img}" >&2
        fi
    done
    if [ ${#MISSING_REMOTE[@]} -gt 0 ]; then
        echo "Load verification FAILED — not resolvable on ${TARGET_IP}:" >&2
        for img in "${MISSING_REMOTE[@]}"; do echo "  ${img}" >&2; done
        exit 1
    fi
    echo ""
    echo "Images loaded on ${TARGET_IP}. The PC stack uses them as-is with the same tag:"
    echo "  bash start-server.sh --image-tag ${TAG}"
    echo "(on podman hosts 'podman images' prints them with a localhost/ prefix —"
    echo " compose's bare acore/... references resolve to those; no retagging needed.)"
else
    echo "Image sync failed (exit ${RC}). The ssh target needs permission to ${REMOTE_CLI} load (root or rootless podman)." >&2
fi
exit ${RC}
