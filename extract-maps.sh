#!/bin/bash
CURRENT_DIR=$(cd `dirname $0`;pwd)

usage() {
    cat <<EOF
Usage: ${0##*/} --client-dir <dir> [OPTIONS]

Extract maps/dbc/Cameras/vmaps/mmaps from a WoW client into the runtime data
dir (<runtime-dir>/data — the dir bind-mounted into ac-worldserver), using
the azerothcore clone's tools image (acore/ac-wotlk-tools, defined by the
compose 'ac-tools' service / 'tools' profile):

    map_extractor -> vmap4_extractor -> vmap4_assembler -> mmaps_generator

Run this ON THE SERVER MACHINE (where the container engine, the clone and the
client live; docker or podman, auto-detected), e.g. after git pull.
Most setups don't need this at all: the first
start-server.sh run auto-downloads prebuilt enUS maps via ac-client-data-init.
Use this when the data must come from YOUR client (e.g. a zhCN client —
server and client data must match) or when the download is unreachable.

Recommended order: start the stack once (let ac-client-data-init finish),
stop it, extract, then 'docker restart ac-worldserver'.

The client dir must hold the client MPQs in the multi-locale layout the
extractors expect:
    <client-dir>/common.MPQ  patch.MPQ  patch-2.MPQ ...
    <client-dir>/enUS/locale-enUS.MPQ     (or zhCN/, zhTW/, ... subdirs)
Passing the client root (the folder with Wow.exe and Data/) also works —
the script descends into Data/ automatically.

Options:
  --client-dir <dir>        REQUIRED. Client data dir (layout above)
  --steps <list>            Comma-separated subset in pipeline order:
                            map,vmap,assemble,mmaps  (default: all four)
  --fresh                   Wipe maps/dbc/Cameras/vmaps/mmaps in the output
                            dir before extracting (clean replacement; keeps
                            data-version so the auto-download stays suppressed)
  --base-dir <dir>          Base directory                      (default: \$HOME/WotLK or \$WOTLK_BASE_DIR)
  --runtime-dir <dir>       Runtime directory                   (default: <base-dir>/runtime)
  --azerothcore-dir <dir>   azerothcore-wotlk clone directory   (default: <base-dir>/azerothcore-wotlk)
  --compose-file <file>     Custom base compose file            (default: <azerothcore-dir>/docker-compose.yml;
                            only used to rebuild the tools image when it is missing)
  --engine <name>           Container engine: docker | podman | auto
                            (default: auto; also \$WOTLK_CONTAINER_ENGINE)
  --image-tag <tag>         Docker image tag                    (default: master)
  --yes                     Skip the confirmation prompt
  --dry-run                 Print the plan + commands, run nothing
  -h, --help                Show this help and exit

Notes:
  - Runs the ac-tools compose service: the client dir is mounted by the base
    compose file (--client-dir -> DOCKER_AC_CLIENT_FOLDER), the output dir by
    this repo's docker-compose.override.yml (DOCKER_VOL_DATA = <runtime-dir>/data),
    which ac-worldserver reads from directly. The run is capped at
    DOCKER_TOOLS_MEM_LIMIT (default 4g) via the override's mem_limit.
  - Extraction is RAM/CPU-hungry and takes hours on typical hardware — run
    it while the host has free RAM headroom.
  - mmaps_generator's config yaml is not shipped in the tools image; the
    script stages the clone's copy into the output dir for the run and
    removes it afterwards.
  - The extractors overwrite maps/vmaps/mmaps in place but skip files that
    already exist in dbc/ and Cameras/, so stale data can linger. The script
    reports what it finds in the output dir before running; --fresh wipes the
    five subdirs first (keeping data-version, which stops ac-client-data-init
    from re-downloading the auto-download zip on next startup — deleting that
    marker is what makes a full-directory wipe re-mix the data).
  - With multiple locales in the client dir (e.g. enUS + zhTW + zhCN),
    map_extractor uses the first detected one (order: enGB, enUS, ..., zhCN,
    zhTW — printed as "Primary loc") for maps/, the base dbc/ and Cameras/;
    the other locales' DBCs go to dbc/<locale>/ subdirs, which the worldserver
    loads as per-locale string overlays at boot. Geometry comes from the shared
    common/patch MPQs, so one extraction serves all locales' clients as long
    as they are the same build.
  - worldserver loads map data at boot — restart it after extracting.
EOF
}

CLIENT_DIR=""
STEPS_INPUT="map,vmap,assemble,mmaps"
BASE_DIR=""
RUNTIME_DIR=""
AZEROOTHCORE_DIR=""
BASE_COMPOSE_FILE=""
ENGINE_REQUEST="${WOTLK_CONTAINER_ENGINE:-auto}"
DOCKER_IMAGE_TAG=""
ASSUME_YES=0
DRY_RUN=0
FRESH=0

while [ $# -gt 0 ]; do
    case "$1" in
        --client-dir)
            CLIENT_DIR="$2"; shift 2 ;;
        --steps)
            STEPS_INPUT="$2"; shift 2 ;;
        --base-dir)
            BASE_DIR="$2"; shift 2 ;;
        --runtime-dir)
            RUNTIME_DIR="$2"; shift 2 ;;
        --azerothcore-dir)
            AZEROOTHCORE_DIR="$2"; shift 2 ;;
        --compose-file)
            BASE_COMPOSE_FILE="$2"; shift 2 ;;
        --engine)
            ENGINE_REQUEST="$2"; shift 2 ;;
        --image-tag)
            DOCKER_IMAGE_TAG="$2"; shift 2 ;;
        --yes)
            ASSUME_YES=1; shift ;;
        --dry-run)
            DRY_RUN=1; shift ;;
        --fresh)
            FRESH=1; shift ;;
        -h|--help)
            usage; exit 0 ;;
        *)
            echo "Unknown option: $1" >&2
            usage >&2
            exit 1 ;;
    esac
done

if [ -z "${CLIENT_DIR}" ]; then
    echo "Error: --client-dir is required." >&2
    usage >&2
    exit 1
fi

# Same resolution rules as start-server.sh: one base dir owns the clone and
# the runtime dir; explicit --runtime-dir/--azerothcore-dir win.
# Engine detection (docker vs podman) — see container-engine.sh; it also does
# the "engine reachable" preflight a plain command-exists check would miss.
# shellcheck source=container-engine.sh
. "${CURRENT_DIR}/container-engine.sh"
container_engine_init "${ENGINE_REQUEST}" || exit 1

[ -n "${DOCKER_IMAGE_TAG}" ] || DOCKER_IMAGE_TAG="master"
[ -n "${BASE_DIR}" ] || BASE_DIR="${WOTLK_BASE_DIR:-$HOME/WotLK}"
BASE_DIR="${BASE_DIR/#~/${HOME}}"
case "${BASE_DIR}" in
    /*) : ;;
    *)  BASE_DIR="$(cd "$(dirname "${BASE_DIR}")" 2>/dev/null && pwd)/$(basename "${BASE_DIR}")" ;;
esac
[ -n "${RUNTIME_DIR}" ] || RUNTIME_DIR="${BASE_DIR}/runtime"
[ -n "${AZEROOTHCORE_DIR}" ] || AZEROOTHCORE_DIR="${BASE_DIR}/azerothcore-wotlk"
case "${AZEROOTHCORE_DIR}" in
    /*) : ;;
    *)  AZEROOTHCORE_DIR="$(cd "$(dirname "${AZEROOTHCORE_DIR}")" 2>/dev/null && pwd)/$(basename "${AZEROOTHCORE_DIR}")" ;;
esac

if [ ! -f "${AZEROOTHCORE_DIR}/docker-compose.yml" ]; then
    echo "AzerothCore clone not found: ${AZEROOTHCORE_DIR}" >&2
    echo "Point at an existing clone with --azerothcore-dir <dir> (setup in docs/server.md)" >&2
    exit 1
fi

if [ -n "${BASE_COMPOSE_FILE}" ]; then
    if [ ! -f "${BASE_COMPOSE_FILE}" ]; then
        echo "Compose file not found: ${BASE_COMPOSE_FILE}" >&2
        exit 1
    fi
    # Normalize to an absolute path so the compose chain works from any cwd
    case "${BASE_COMPOSE_FILE}" in
        /*) : ;;
        *) BASE_COMPOSE_FILE="$(cd "$(dirname "${BASE_COMPOSE_FILE}")";pwd)/$(basename "${BASE_COMPOSE_FILE}")" ;;
    esac
fi

# The repo override carries the ac-tools output volume mount (the dir the
# extractors write to) and the mem_limit; without it the extraction would
# write into the container filesystem and vanish with --rm.
REPO_OVERRIDE="${CURRENT_DIR}/docker-compose.override.yml"
if [ ! -f "${REPO_OVERRIDE}" ]; then
    echo "docker-compose.override.yml not found in ${CURRENT_DIR}" >&2
    echo "It carries the ac-tools output volume the extraction writes to." >&2
    exit 1
fi
COMPOSE_FILES="${BASE_COMPOSE_FILE:-${AZEROOTHCORE_DIR}/docker-compose.yml}:${REPO_OVERRIDE}"
# ac-tools bind-mounts the client dir + runtime data — same SELinux caveat as
# the main stack, so podman runs load the label=disable layer too.
if [ "${ENGINE}" = "podman" ]; then
    if [ ! -f "${CURRENT_DIR}/docker-compose.podman.yml" ]; then
        echo "Podman compose layer not found: ${CURRENT_DIR}/docker-compose.podman.yml" >&2
        exit 1
    fi
    COMPOSE_FILES="${COMPOSE_FILES}:${CURRENT_DIR}/docker-compose.podman.yml"
fi

if [ ! -d "${CLIENT_DIR}" ]; then
    echo "Client dir not found: ${CLIENT_DIR}" >&2
    exit 1
fi
case "${CLIENT_DIR}" in
    /*) : ;;
    *)  CLIENT_DIR="$(cd "${CLIENT_DIR}" && pwd)" ;;
esac

# Steps: validate tokens, then keep canonical pipeline order regardless of
# the order given on the command line.
ALL_STEPS="map vmap assemble mmaps"
OLD_IFS="$IFS"; IFS=','
for token in ${STEPS_INPUT}; do
    case " ${ALL_STEPS} " in
        *" ${token} "*) : ;;
        *)
            echo "Invalid step: '${token}' (valid: map, vmap, assemble, mmaps)" >&2
            exit 1 ;;
    esac
done
IFS="$OLD_IFS"
SELECTED_STEPS=""
for s in ${ALL_STEPS}; do
    case ",${STEPS_INPUT}," in
        *,${s},*) SELECTED_STEPS="${SELECTED_STEPS} ${s}" ;;
    esac
done
SELECTED_STEPS="${SELECTED_STEPS# }"
if [ -z "${SELECTED_STEPS}" ]; then
    echo "No steps selected." >&2
    exit 1
fi
step_selected() {
    case " ${SELECTED_STEPS} " in
        *" $1 "*) return 0 ;;
        *) return 1 ;;
    esac
}
if step_selected assemble && ! step_selected vmap; then
    echo "note: 'assemble' reuses Buildings/ from a previous 'vmap' run"
fi
if step_selected mmaps && { ! step_selected map || ! step_selected vmap || ! step_selected assemble; }; then
    echo "note: 'mmaps' needs maps/ + vmaps/ from earlier steps"
fi

# The extractors read MPQs as <input>/Data/<locale>/locale-<locale>.MPQ, so
# the client dir needs per-locale subdirs (the multi-language pack layout
# from docs/client.md). Locale list = map_extractor's langs[].
CLIENT_LOCALES="enGB enUS deDE esES frFR koKR zhCN zhTW enCN enTW esMX ruRU"
detect_client_locales() {
    local dir="$1" loc found=""
    for loc in ${CLIENT_LOCALES}; do
        [ -f "${dir}/${loc}/locale-${loc}.MPQ" ] && found="${found} ${loc}"
    done
    echo "${found# }"
}
# Accept the client root (Wow.exe + Data/) too — descend into Data/
if [ -z "$(detect_client_locales "${CLIENT_DIR}")" ] && [ -d "${CLIENT_DIR}/Data" ]; then
    echo "note: using ${CLIENT_DIR}/Data as the client data dir"
    CLIENT_DIR="${CLIENT_DIR}/Data"
fi
DETECTED_LOCALES="$(detect_client_locales "${CLIENT_DIR}")"
if [ -z "${DETECTED_LOCALES}" ]; then
    echo "No client locale MPQs found in: ${CLIENT_DIR}" >&2
    echo "Expected the multi-locale layout, e.g.:" >&2
    echo "  ${CLIENT_DIR}/enUS/locale-enUS.MPQ   (or zhCN/, zhTW/, ... subdirs)" >&2
    echo "  ${CLIENT_DIR}/common.MPQ  patch.MPQ ..." >&2
    exit 1
fi
if [ ! -f "${CLIENT_DIR}/common.MPQ" ]; then
    echo "warning: common.MPQ not found in ${CLIENT_DIR} — extracted data may be incomplete" >&2
fi

# Guard: extraction writes into the same data dir the stack reads from.
# stderr suppressed: a dry-run on an engine-less host stays quiet (real runs
# already verified engine reachability in container_engine_host_checks).
RUNNING_CONTAINERS="$("${CONTAINER_CLI}" ps --format '{{.Names}}' 2>/dev/null)"
for c in ac-worldserver ac-client-data-init; do
    if echo "${RUNNING_CONTAINERS}" | grep -qx "${c}"; then
        echo "Error: ${c} is running — stop the stack first: bash stop-server.sh" >&2
        exit 1
    fi
done

TOOLS_IMAGE="acore/ac-wotlk-tools:${DOCKER_IMAGE_TAG}"
IMAGE_STATE="present"
if ! "${CONTAINER_CLI}" image inspect "${TOOLS_IMAGE}" >/dev/null 2>&1; then
    IMAGE_STATE="missing — would build it first (compiles from source)"
fi

# mmaps_generator needs its config yaml, which the tools image does NOT ship
# (the Dockerfile copies only the four binaries) — stage the clone's copy
# into the output dir before the run (see below).
MMAPS_CONFIG="${AZEROOTHCORE_DIR}/src/tools/mmaps_generator/mmaps-config.yaml"
if step_selected mmaps && [ ! -f "${MMAPS_CONFIG}" ]; then
    echo "mmaps-config.yaml not found in the clone: ${MMAPS_CONFIG}" >&2
    exit 1
fi

# Report what is already in the output dir. The extractors overwrite
# maps/dbc/vmaps/mmaps in place, but skip existing Cameras files and refuse
# to run on a polluted Buildings/ (the pipeline auto-cleans that), so stale
# files not covered by this run can linger. data-version is the auto-download
# marker: it is never wiped — deleting it would make ac-client-data-init
# re-download the zip on next startup and mix it back in.
DATA_SUBDIRS="maps dbc Cameras vmaps mmaps"
EXISTING_DATA=""
for d in ${DATA_SUBDIRS}; do
    if [ -d "${RUNTIME_DIR}/data/${d}" ] && [ -n "$(ls -A "${RUNTIME_DIR}/data/${d}" 2>/dev/null)" ]; then
        EXISTING_DATA="${EXISTING_DATA} ${d}/"
    fi
done
EXISTING_DATA="${EXISTING_DATA# }"
if [ -f "${RUNTIME_DIR}/data/data-version" ]; then
    DATA_VERSION_MARKER="yes"
else
    DATA_VERSION_MARKER="no"
fi

MEM_LIMIT="${DOCKER_TOOLS_MEM_LIMIT:-4g}"

echo ""
echo "Client data : ${CLIENT_DIR}   (locales: ${DETECTED_LOCALES})"
if [ "$(echo ${DETECTED_LOCALES} | wc -w)" -gt 1 ]; then
    echo "Primary loc : $(echo ${DETECTED_LOCALES} | awk '{print $1}') (base dbc/ + maps/ + Cameras; other locales -> dbc/<locale>/ overlays)"
fi
echo "Output dir  : ${RUNTIME_DIR}/data"
echo "Existing    : ${EXISTING_DATA:-<none>}   (data-version marker: ${DATA_VERSION_MARKER})"
if [ "${FRESH}" -eq 1 ]; then
    echo "Fresh mode  : will wipe ${DATA_SUBDIRS// /, } first (data-version kept)"
fi
echo "Tools image : ${TOOLS_IMAGE} (${IMAGE_STATE})"
echo "Steps       : $(echo ${SELECTED_STEPS} | tr ' ' ',')"
echo "Memory cap  : ${MEM_LIMIT} (override mem_limit)"

if [ -n "${EXISTING_DATA}" ] && [ "${FRESH}" -eq 0 ]; then
    echo ""
    echo "warning: the output dir already holds data: ${EXISTING_DATA}"
    echo "  maps/vmaps/mmaps are overwritten in place, but existing dbc/ and"
    echo "  Cameras/ files are skipped, so stale ones can linger. Use --fresh"
    echo "  for a clean replacement."
fi

if [ "${DRY_RUN}" -eq 1 ]; then
    echo ""
    echo "Dry run — would run:"
    echo ""
    if ! "${CONTAINER_CLI}" image inspect "${TOOLS_IMAGE}" >/dev/null 2>&1; then
        echo "  # tools image missing — build it first:"
        echo "  (cd ${AZEROOTHCORE_DIR} && DOCKER_IMAGE_TAG=${DOCKER_IMAGE_TAG} ${COMPOSE_CMD[*]} --profile tools build ac-tools)"
        echo ""
    fi
    echo "  export COMPOSE_PROJECT_NAME=\"wotlk\" \\"
    echo "         COMPOSE_FILE=\"${COMPOSE_FILES}\" \\"
    echo "         DOCKER_IMAGE_TAG=\"${DOCKER_IMAGE_TAG}\" \\"
    echo "         DOCKER_AC_CLIENT_FOLDER=\"${CLIENT_DIR}\" \\"
    echo "         DOCKER_VOL_DATA=\"${RUNTIME_DIR}/data\""
    if [ "${FRESH}" -eq 1 ]; then
        echo "  rm -rf ${RUNTIME_DIR}/data/{${DATA_SUBDIRS// /,}}   # --fresh (data-version kept)"
    fi
    if step_selected mmaps; then
        echo "  cp ${MMAPS_CONFIG} ${RUNTIME_DIR}/data/mmaps-config.yaml   # staged for the run, removed after"
    fi
    echo "  cd ${AZEROOTHCORE_DIR} && ${COMPOSE_CMD[*]} --profile tools run --rm ac-tools bash -c '<pipeline: ${SELECTED_STEPS}>'"
    exit 0
fi

if [ "${ASSUME_YES}" -ne 1 ]; then
    printf "Proceed? [Y/n] "
    read -r ANSWER || ANSWER="y"   # no TTY: default yes
    case "${ANSWER}" in
        [nN]*)
            echo "Aborted."
            exit 0 ;;
    esac
fi

# Compose env for this script's process only (inherited by the compose child):
# the ac-tools mounts interpolate from DOCKER_AC_CLIENT_FOLDER (base file) and
# DOCKER_VOL_DATA (this repo's override).
export COMPOSE_PROJECT_NAME="wotlk"
export COMPOSE_FILE="${COMPOSE_FILES}"
export DOCKER_IMAGE_TAG
export DOCKER_AC_CLIENT_FOLDER="${CLIENT_DIR}"
export DOCKER_VOL_DATA="${RUNTIME_DIR}/data"

if ! "${CONTAINER_CLI}" image inspect "${TOOLS_IMAGE}" >/dev/null 2>&1; then
    echo ""
    echo "==> tools image missing — building from the clone (takes a while)..."
    # Build via compose so the image gets tagged acore/ac-wotlk-tools:<tag>
    # exactly like the rest of the stack.
    ( cd "${AZEROOTHCORE_DIR}" && "${COMPOSE_CMD[@]}" --profile tools build ac-tools )
    STATUS=$?
    if [ "${STATUS}" -ne 0 ]; then
        echo "${COMPOSE_CMD[*]} build failed (exit ${STATUS})" >&2
        exit "${STATUS}"
    fi
fi

mkdir -p "${RUNTIME_DIR}/data"

if [ "${FRESH}" -eq 1 ]; then
    echo "==> --fresh: wiping ${RUNTIME_DIR}/data/{maps,dbc,Cameras,vmaps,mmaps} (data-version kept)"
    for d in ${DATA_SUBDIRS}; do
        rm -rf "${RUNTIME_DIR}/data/${d}"
    done
fi

# mmaps_generator needs its config yaml, which the tools image does not ship
# (the Dockerfile copies only the four binaries). Stage the clone's copy into
# the output dir — it is mounted at the extractor cwd — and remove it after.
if step_selected mmaps; then
    cp "${MMAPS_CONFIG}" "${RUNTIME_DIR}/data/mmaps-config.yaml"
fi

# Inner pipeline (runs in the container, cwd = the output dir).
# - map_extractor reads MPQs as <input>/Data/...; the client is mounted at
#   /azerothcore/env/dist/bin/Data, hence -i /azerothcore/env/dist/bin
# - vmap4_extractor -d points directly at the MPQ dir; writes ./Buildings
# - vmap4_assembler <raw dir> <dest dir>; Buildings is several GB of
#   intermediate data worldserver doesn't need, so it is removed after
# - mmaps_generator reads maps/ + vmaps/ from its config dataDir (= cwd)
PIPELINE='set -euo pipefail
cd /azerothcore/env/client
BIN=/azerothcore/env/dist/bin
'
if step_selected map; then
PIPELINE+='
echo "==> [map_extractor] ADT maps + DBC + Cameras from client MPQs"
"$BIN/map_extractor" -i "$BIN" -o .
'
fi
if step_selected vmap; then
PIPELINE+='
echo "==> [vmap4_extractor] building geometry from client MPQs into Buildings/"
rm -rf Buildings
"$BIN/vmap4_extractor" -d "$BIN/Data"
'
fi
if step_selected assemble; then
PIPELINE+='
echo "==> [vmap4_assembler] assembling Buildings/ into vmaps/"
"$BIN/vmap4_assembler" Buildings vmaps
rm -rf Buildings
'
fi
if step_selected mmaps; then
PIPELINE+='
echo "==> [mmaps_generator] navmeshes from maps/ + vmaps/ into mmaps/"
"$BIN/mmaps_generator" --config mmaps-config.yaml
'
fi

echo ""
echo "==> extracting into ${RUNTIME_DIR}/data — this can take hours; output streams below..."
cd "${AZEROOTHCORE_DIR}" || exit 1
"${COMPOSE_CMD[@]}" --profile tools run --rm ac-tools bash -c "${PIPELINE}"
STATUS=$?

if step_selected mmaps; then
    rm -f "${RUNTIME_DIR}/data/mmaps-config.yaml"
fi

if [ "${STATUS}" -ne 0 ]; then
    echo "" >&2
    echo "Extraction failed (exit ${STATUS})." >&2
    echo "Fix the cause, then retry just the failed step, e.g.:" >&2
    echo "  bash ${0##*/} --client-dir <dir> --image-tag ${DOCKER_IMAGE_TAG} --steps assemble" >&2
    exit "${STATUS}"
fi

echo ""
echo "==> done. Checking output in ${RUNTIME_DIR}/data:"
CHECK_DIRS=""
step_selected map      && CHECK_DIRS="${CHECK_DIRS} maps dbc Cameras"
step_selected assemble && CHECK_DIRS="${CHECK_DIRS} vmaps"
step_selected mmaps    && CHECK_DIRS="${CHECK_DIRS} mmaps"
step_selected vmap && ! step_selected assemble && CHECK_DIRS="${CHECK_DIRS} Buildings"
MISSING=0
for d in ${CHECK_DIRS}; do
    if [ -d "${RUNTIME_DIR}/data/${d}" ]; then
        echo "  ok    ${d}/"
    else
        echo "  MISS  ${d}/" >&2
        MISSING=1
    fi
done

echo ""
echo "Restart worldserver so it loads the new data:"
echo "  ${CONTAINER_CLI} restart ac-worldserver    # or: bash stop-server.sh && bash start-server.sh"
exit ${MISSING}