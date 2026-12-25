# How to build server
## Prerequisite
As the container images are built from source in Linux environment, below tools are required:
- **Docker community edition** or **Podman** (+ a compose implementation — see [Running on podman](#running-on-podman))
- git
- **amd64 host** — the only supported architecture (the scripts abort early on anything else)


## Code Repositories
|Repo Name|Github Link|Branch Name|
|-|---|--|
|azerothcore-wotlk|https://github.com/mod-playerbots/azerothcore-wotlk|Playerbot|
|mod-playerbots|https://github.com/mod-playerbots/mod-playerbots|master|
|mod-autobalance|https://github.com/azerothcore/mod-autobalance|master|
|mod-individual-progression|https://github.com/ZhengPeiRu21/mod-individual-progression|master|
|mod-transmog|https://github.com/azerothcore/mod-transmog|master|
|mod-ale|https://github.com/azerothcore/mod-ale|master (kept, but disabled at runtime via `ALE.Enabled=false`)|
|mod-ah-bot|https://github.com/azerothcore/mod-ah-bot|master|
|mod-aoe-loot|https://github.com/azerothcore/mod-aoe-loot|main|

For exploring available modules, access [Azerothcore Catalogue](https://www.azerothcore.org/catalogue.html#/)

## (Optional) Proxy Setting
This helps a lot when pulling packages/code in container

Docker (daemon reads a systemd drop-in):
```bash
# Ubuntu 26.04
cat <<EOF | sudo tee /etc/systemd/system/docker.service.d/http-proxy.conf
[Service]
Environment="HTTP_PROXY=http://[PROXY_IP]:[PROXY_PORT]"
Environment="HTTPS_PROXY=http://[PROXY_IP]:[PROXY_PORT]"
Environment="NO_PROXY=localhost,127.0.0.1,192.168.0.0/16"
EOF
sudo systemctl daemon-reload
sudo systemctl restart docker
```

Podman (daemon-less — pass the proxy through the environment of the build, or
persist it in `containers.conf`, e.g. `~/.config/containers/containers.conf`):
```bash
export HTTP_PROXY=http://[PROXY_IP]:[PROXY_PORT]
export HTTPS_PROXY=http://[PROXY_IP]:[PROXY_PORT]
export NO_PROXY=localhost,127.0.0.1,192.168.0.0/16
# run the compose build in the same shell, or add the vars under [containers] env in containers.conf
```

## Clone code and Build images locally
Clone into the canonical base dir (default `$HOME/WotLK`, see `start-server.sh --base-dir`) so the launch flow finds both the clone (`<base-dir>/azerothcore-wotlk`) and the runtime (`<base-dir>/runtime`).
```bash
# Create the base dir first, put everything into the folder
mkdir -p $HOME/WotLK && cd $HOME/WotLK
git clone https://github.com/mod-playerbots/azerothcore-wotlk --branch Playerbot --depth 1
cd azerothcore-wotlk/modules
# Clone required modules from github one by one
git clone <MODULE_GITHUB_LINK>
# Once the code is downloaded, build images from source
cd ../
DOCKER_IMAGE_TAG=v20261113 docker compose build   # podman: DOCKER_IMAGE_TAG=v20261113 podman-compose build
# Check images after image building
docker images                                     # podman: podman images
```

## (Optional) Maps data
The server needs five data dirs — `maps/`, `dbc/`, `Cameras/`, `vmaps/`, `mmaps/` — under the runtime data dir (`<base-dir>/runtime/data`, bind-mounted read-only into `ac-worldserver` as `/azerothcore/env/dist/data`). Two ways to fill them:

### Auto-download (default, enUS only)
On first startup `ac-client-data-init` downloads a prebuilt `data.zip` from [wowgaming/client-data](https://github.com/wowgaming/client-data) and extracts it there. It is idempotent via a `data-version` marker inside the data dir (delete `runtime/data/data-version` to force a re-download). To speed things up you can also download the zip with any tool and extract it into the data dir yourself.

### Extract from a real client (`extract-maps.sh`)
Needed when the data must come from **your** client — e.g. a `zhCN` client — or when the download source is unreachable. The repo helper [`extract-maps.sh`](../extract-maps.sh) runs the compose `ac-tools` service (`acore/ac-wotlk-tools`, behind the `tools` profile — the base compose file lives inside the clone, so the image's build context resolves there) through the full pipeline — `map_extractor` → `vmap4_extractor` → `vmap4_assembler` → `mmaps_generator`. Both volumes come from the compose files: the client MPQ dir via the base file's `DOCKER_AC_CLIENT_FOLDER` mount, the output dir via this repo's `docker-compose.override.yml` (`DOCKER_VOL_DATA` → `/azerothcore/env/client`, the extractors' working dir) — i.e. straight into `<runtime-dir>/data`, which `ac-worldserver` already mounts read-only. No sudo needed; the container engine runs as the user (rootless podman works too).

Run it **on the server machine** (after `git pull`; the client files must live there too). Recommended order — start the stack once, stop it, extract, restart:

```bash
bash start-server.sh            # first boot: ac-db-import + auto-download fill runtime/data
bash stop-server.sh
bash extract-maps.sh --client-dir /path/to/client/Data --image-tag v20261113
docker restart ac-worldserver   # worldserver loads map data at boot; podman: podman restart ac-worldserver
```

The client dir must hold the MPQs in the multi-locale layout the extractors expect: `common.MPQ`, `patch*.MPQ` plus per-locale subdirs like `enUS/locale-enUS.MPQ`, `zhCN/locale-zhCN.MPQ` (this matches the multi-language packs in `docs/client.md`). Passing the client root (the folder with `Wow.exe` + `Data/`) also works — the script descends into `Data/` automatically.

Useful flags:
- `--steps map,vmap,assemble,mmaps` — run a subset; default is all four. Use it to resume/retry after a failure (e.g. `--steps assemble` after an interrupted `vmap`; `Buildings/` intermediate data is kept until `assemble` succeeds).
- `--fresh` — wipe `maps/dbc/Cameras/vmaps/mmaps` in the output dir before extracting (clean replacement; keeps `data-version`, see notes).
- `--dry-run` — print the plan + commands without running anything.
- `--base-dir` / `--runtime-dir` / `--azerothcore-dir` / `--image-tag` / `--engine` — same meanings as in `start-server.sh`.

Notes:
- The run is capped at `DOCKER_TOOLS_MEM_LIMIT` (default `4g`) via the override's `ac-tools` `mem_limit`, and takes hours on typical hardware — run it while the host has free RAM headroom. The script refuses to run while `ac-worldserver`/`ac-client-data-init` is up.
- If the tools image for your tag is missing, the script builds it first (`docker compose --profile tools build ac-tools` or `podman-compose --profile tools build ac-tools`, compiles from source).
- `mmaps_generator` needs a `mmaps-config.yaml` that the tools image does not ship; the script stages the clone's copy into the data dir for the run and removes it afterwards.
- **Existing data**: the extractors overwrite `maps/`, `vmaps/`, `mmaps/` in place, but **skip files that already exist** in `dbc/` and `Cameras/`, and refuse to run on a polluted `Buildings/` (the script auto-cleans that). Re-extracting over an auto-downloaded data dir would therefore keep the old DBCs/cameras — use `--fresh` for a clean replacement; it wipes the five subdirs first and deliberately keeps the `data-version` marker (deleting it — e.g. by wiping the whole data dir — would make `ac-client-data-init` re-download the zip on next startup and mix it back in). The script reports what it finds in the output dir before running.
- **Multiple locales**: with e.g. `enUS/` + `zhTW/` + `zhCN/` in the client dir, `map_extractor` uses the first detected locale (order: enGB, enUS, …, zhCN, zhTW — the script prints it) for `maps/`, the base `dbc/` and `Cameras/`, and extracts the other locales' DBCs into `dbc/<locale>/` subdirs. The worldserver loads those as per-locale string overlays at boot (locale-name features like auction-house name search), so **one extraction serves enUS and zhTW/zhCN clients at once**. Map/building geometry lives in the shared `common`/`patch` MPQs and is locale-independent — what must match the players' clients is the client **build**, not the locale. Per-player UI text (quests/items/creature dialogue/MOTD) is served from the DB `*_locale` tables keyed by `account.locale` — independent of this data.

**Principle**: Server and client data must match. If you want to use a `zhCN` client, the server **MUST** use the data extracted from the same client.


## (Optional) Locale data supplement for zhTW/zhCN
### The most of tables
For the tables `quest_template_locale quest_offer_reward_locale quest_request_items_locale creature_template_locale gameobject_template_locale points_of_interest_locale page_text_locale`, we can download the database sql from [TrinityCore Releases](https://github.com/TrinityCore/TrinityCore/releases), extract zhTW/zhCN from the file, and insert/merge data into Acore database.

```bash
export MYSQL_PWD=`cat /path/to/db_password`
SERVER_IP="THE_HOST_IP"
MYSQL_CMD="mysql -h${SERVER_IP} -P3306 -uroot"
TDB_FILE="/path/to/tdb/sql/file"
TABLES="quest_template_locale quest_offer_reward_locale quest_request_items_locale creature_template_locale gameobject_template_locale points_of_interest_locale page_text_locale"

# Extract and Import
grep -E "INSERT INTO \`(${TABLES// /|})\`" "$TDB_FILE" > tdb_locales_raw.sql

$MYSQL_CMD -e "DROP DATABASE IF EXISTS temp_tdb;"

$MYSQL_CMD -e "CREATE DATABASE IF NOT EXISTS temp_tdb CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;"
for tbl in $TABLES; do
  $MYSQL_CMD -e "CREATE TABLE temp_tdb.$tbl LIKE acore_world.$tbl;"
done

$MYSQL_CMD temp_tdb < tdb_locales_raw.sql

for tbl in $TABLES; do
  $MYSQL_CMD -e "INSERT IGNORE INTO acore_world.$tbl SELECT * FROM temp_tdb.$tbl WHERE locale = 'zhTW';"
  $MYSQL_CMD -e "INSERT IGNORE INTO acore_world.$tbl SELECT * FROM temp_tdb.$tbl WHERE locale = 'zhCN';"
done

# Clean up temporary database and file, remove DB password from env
$MYSQL_CMD -e "DROP DATABASE temp_tdb;"
rm -f tdb_locales_raw.sql
unset MYSQL_PWD
```

### The special table `npc_text_locale`
The [AC DB Chinese](https://github.com/gswxy/AC_db_chinese) has translated a lot of items for this table. It's the better option. But we still need to use `opencc` to generate a copy of `zhTW` from the `zhCN` items.

```bash
# Prerequisite: opencc.
sudo apt-get update && sudo apt-get install -y opencc

# Generate a copy of 'zhTW' from 'locales/world/10_locale_tables/09_npc_text_locale.sql'
# Import them to the Acore database.
git clone https://github.com/gswxy/AC_db_chinese && cd AC_db_chinese

opencc -c s2twp.json -i locales/world/10_locale_tables/09_npc_text_locale.sql | sed "s/'zhCN'/'zhTW'/g; s/INSERT INTO/INSERT IGNORE INTO/g" > locales/world/10_locale_tables/09_npc_text_locale_zhTW.sql

export MYSQL_PWD=`cat /path/to/db_password`
SERVER_IP="THE_HOST_IP"
MYSQL_CMD="mysql -h${SERVER_IP} -P3306 -uroot acore_world"

sed 's/INSERT INTO/INSERT IGNORE INTO/g' locales/world/10_locale_tables/09_npc_text_locale.sql | $MYSQL_CMD
sed 's/INSERT INTO/INSERT IGNORE INTO/g' locales/world/10_locale_tables/09_npc_text_locale_zhTW.sql | $MYSQL_CMD

unset MYSQL_PWD
```

### Automated pipeline (`tools/locale/`)
The steps above can be reproduced (and extended to every `*_locale` table) by the
repo tool in [`tools/locale/`](../tools/locale/README.md). It scans the live DB,
fills gaps from existing zhCN via OpenCC, and emits reviewable SQL — it never
overwrites a non-empty translation.

```bash
python3 -m venv .venv && .venv/bin/pip install -r tools/locale/requirements.txt
cp tools/locale/db.env.example ~/.config/wotlk/locale_db.env   # fill + chmod 600

.venv/bin/python tools/locale/locale_tool.py scan  --locale zhTW
.venv/bin/python tools/locale/locale_tool.py build --locale zhTW --limit 200
.venv/bin/python tools/locale/locale_tool.py emit  --locale zhTW --batch-size 1000
.venv/bin/python tools/locale/locale_tool.py apply --file tools/locale/out/zhTW/04_creature_text_locale.sql
```

Machine translation (for rows with no zhCN source) is **opt-in**: point the
tool at any OpenAI-compatible endpoint via `--llm-url` / `LOCALE_LLM_MODEL`
CLI args or `LOCALE_LLM_URL` / `LOCALE_LLM_MODEL` in the env file — local or
remote; the model service itself is started and maintained elsewhere (this
repo has no LLM launch scripts). Without an endpoint, `build` does OpenCC only
and lists the rest in `out/pending.csv`.

After import, `.reload <table>_locale` works for most tables; `quest_greeting_locale`,
`trainer_locale`, `acore_string_locale`, `module_string_locale` and
`broadcast_text_locale` need a worldserver restart.

### Pipeline results (2026-12-04)

| Locale | Initial missing | After pipeline | Remaining (design-skip) |
|---|---:|---:|---|
| zhTW | 12,692 | **2,243** | junk items 1,855 / Doodad_ 273 / HTML pages 30 / misc 100 |
| zhCN | 7,760 | **2,045** | junk items 1,793 / Doodad_ 234 / [UNUSED] 17 / other 1 |

Sources used: OpenCC s2twp + `terms.zhCN-zhTW.tsv` (zhTW), EN→zhCN LLM +
zhTW→zhCN OpenCC t2s (zhCN). Junk/test items (`NPC Equip *`, `Doodad_*`,
`<UNUSED>`, `test`) are auto-skipped by `guard.is_junk()`.

**Operational notes:**
- Run **one table at a time** with `--llm-workers 2` to avoid llama.cpp server
  degradation under sustained concurrent load.
- `failed.csv` accumulates guard-rejected rows (simplified-char leaks, no_cjk);
  resolved entries are auto-pruned on re-run.
- Backup before apply: the tool's `apply` is guarded upsert (only fills empties),
  but a full table dump is still recommended for rollback.

## Realm setting
```bash
# Use mysql client.
mysql -h <SERVER_IP> -u root -p

UPDATE acore_auth.realmlist 
SET 
    address = '<TAILSCALE_IP>',      -- Your server's Tailscale 100.x.y.z IP
    localAddress = '<LAN_IP>',       -- Your server's internal LAN IP
    localSubnetMask = '255.255.255.0' 
WHERE id = 1;
```

## Create first account
```bash
# Attach to the worldserver RAS console; detach with Ctrl-P then Ctrl-Q
docker compose attach ac-worldserver   # podman: podman attach ac-worldserver

account create ACCOUNT_NAME PASSWORD EMAIL
account set addon ACCOUNT_NAME 2
account set gmlevel ACCOUNT_NAME 3 -1
```

## Running on podman

All scripts (`start-server.sh`, `stop-server.sh`, `extract-maps.sh`) work with
podman. Engine auto-detection order: `docker compose` → `podman-compose` →
`podman compose`; pin one with `--engine docker|podman` or `WOTLK_CONTAINER_ENGINE`.
Prefer the **`podman-compose`** package (≥ 1.2): the fork's base compose uses
long-form `depends_on` conditions, which the old `podman compose` shim (it
delegates to docker-compose or buildah) does not handle.

### Install (tier-1 distros)
| Distro | Command |
|---|---|
| Arch | `sudo pacman -S podman podman-compose aardvark-dns fuse-overlayfs` |
| Fedora | `sudo dnf install podman podman-compose` (aardvark-dns preinstalled) |
| Ubuntu | `sudo apt install podman podman-compose` (if the packaged podman-compose is < 1.2: `pipx install podman-compose`) |

The scripts print these hints automatically when a needed tool is missing.

### Rootless setup checklist
1. **subuid/subgid ranges** (usually automatic; check with
   `cat /etc/subuid`): `sudo usermod --add-subuids 100000-165535
   --add-subgids 100000-165535 $USER`, then re-login.
2. **Service-name DNS** (`ac-worldserver` resolving `ac-database` on
   `ac-network`) needs `aardvark-dns` installed (Arch: it is a separate package).
3. **SELinux** (Fedora and friends): the repo ships `docker-compose.podman.yml`
   (`security_opt: label=disable` on every service that bind-mounts the runtime);
   the scripts append it to the compose chain automatically when engine=podman.
   Without it the containers cannot read `$RUNTIME_DIR`. No-op on Arch/Ubuntu.
4. **cgroup v2** is required for `mem_limit` to be enforced (all tier-1 distros
   default to it). On cgroup v1 podman silently ignores the limit.
5. **`restart: unless-stopped`** works rootless only through podman's restart
   service — enable both it and lingering, or the stack stays down after reboot:
   ```bash
   systemctl --user enable --now podman-restart.service
   loginctl enable-linger $USER
   ```

### podman-specific differences
- **Image names are fully qualified**: podman stores (and `podman images`
  prints) registry-less images with a `localhost/` prefix —
  `localhost/acore/ac-wotlk-worldserver:<tag>`. This is display/storage
  normalization only: the compose files' bare `acore/ac-wotlk-*:<tag>`
  references resolve to the stored copy without any network pull, and
  `sync-images-to-pc.sh` verifies exactly that after every load. No retagging.
- No daemon: proxy for image builds comes from your shell env or
  `containers.conf` (see "Proxy Setting" above), not a systemd drop-in.
- `podman-compose` has no `attach`: use `podman attach ac-worldserver` for the
  RAS console (container names are pinned by the base compose file). Likewise
  `podman logs -f ac-worldserver`, `podman exec -it ac-database mysql -p…`.
- OOM triage: `podman inspect --format '{{.State.OOMKilled}}' ac-worldserver`.
- `DOCKER_*` env var names are plain compose interpolation — keep using them
  unchanged under podman.

## Syncing images / runtime data to another host

Two one-way scripts, each with `--dry-run`; all take `--target-ip` / `--port`
and only need ssh + a container CLI on the sending side (repo files go the git
way — push `origin`, `git pull` on the target):

| Script | Moves | How |
|---|---|---|
| `sync-images-to-pc.sh` | the five `acore/ac-wotlk-*` images at `--tag` | `save \| gzip \| ssh \| load` (docker/podman on either side) + remote `image inspect` verification |
| `sync-runtime-to-pc.sh` | the MySQL data dir + `runtime/data` (maps/dbc/vmaps/mmaps) | cold copy: both stacks' world/auth/db stopped, datadir + `db.password` rsynced, then rsync of `runtime/data` |

Typical "move the whole server to a new host" order:

```bash
# on the sending host:
bash sync-images-to-pc.sh    --target-ip <IP> --tag <your-tag>
bash sync-runtime-to-pc.sh   --target-ip <IP>
# on the new host:
cd ~/Build-Own-WotLK-Server && git pull && bash start-server.sh --refresh-conf --image-tag <your-tag>
```

Notes: the runtime script REPLACES the remote databases and map data. It
copies the MySQL data dir cold — local and remote world/auth/db are stopped for
the transfer and the LOCAL stack is left stopped afterwards. The MySQL root
password travels inside the datadir, so the remote's `runtime/db.password` is
overwritten with the local one; if it differed, the remote stack is left down on
purpose and needs `bash start-server.sh` there to recreate its containers
against the new password (the script does this automatically when the password
is unchanged). It never sends conf templates (repo wins via `--refresh-conf`).
If the host's IP changed, update `acore_auth.realmlist` (see "Update realmlist"
above) and the clients' realmlist.

Datadir **ownership** across mixed engines: a bind-mounted MySQL datadir must
be owned by whatever the engine's mysql process runs as — rootful **docker**
needs `999:999`, rootless **podman** the login user (the mysql image does NOT
re-chown it for you). The runtime script handles both: the copy lands in a
`db.new` staging dir and is swapped in with two renames (only the parent dir
needs to be writable, so a root/999-owned incumbent never blocks it), then
`chown -R`s the target — `--db-owner auto` (default) takes the incumbent dir's
uid:gid, else the login user on rootless podman, else `999:999`; pin with
`--db-owner 999:999` or `--db-owner user`. sudo is asked only where
unavoidable — locally once to read a 999-owned source datadir, and on the
remote for the chown if the ssh user can't do it (or run with `--user root` /
NOPASSWD sudo).
