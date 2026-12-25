# 执行步骤（Runbook）

> 配合 `PLAN.md` 使用。按阶段勾选；每阶段完成后再进入下一阶段。
> 所有命令默认在 `/Users/victorliu/Workspace/Build-Own-WotLK-Server` 下执行。

---

## P0 — 准备与只读体检

### P0.1 环境准备

- [x] 安装依赖（venv 放 repo 根目录，已 gitignore）
  ```bash
  python3 -m venv .venv
  .venv/bin/pip install -r tools/locale/requirements.txt
  ```
- [x] （可选）安装 OpenCC（P1 需要）—— 笔记本已装 1.4.2，`s2twp` + 术语表端到端验证通过
  ```bash
  brew install opencc          # macOS
  # 或 PC 上：sudo apt-get install -y opencc
  ```
- [x] 建凭据文件 —— `~/.config/wotlk/locale_db.env` 已建好
  ```bash
  mkdir -p ~/.config/wotlk && chmod 700 ~/.config/wotlk
  cp /Users/victorliu/.opencode/plan/wotlk-locale/db.env.example \
     ~/.config/wotlk/locale_db.env
  chmod 600 ~/.config/wotlk/locale_db.env
  # 然后填入 host / port / user / password
  ```
  注：笔记本直连 PC 的 53306 被本机网络过滤拦截（python/mysql-CLI 均
  EHOSTUNREACH，nc 却通），env 文件里加了 `LOCALE_DB_PROXY=127.0.0.1:7897`
  走 Clash CONNECT 隧道；PC 本机跑不需要。
- [ ] 只读账号（在 MySQL 上执行）—— **当前用 root 直连，建议后续换成只读账号**
  ```sql
  CREATE USER 'locale_ro'@'%' IDENTIFIED BY '<临时密码>';
  GRANT SELECT ON acore_world.* TO 'locale_ro'@'%';
  ```

### P0.2 连通性

- [x] 端口可达（`192.168.34.66:53306`，nc 通；python 走代理通）
- [x] 账号可查（MySQL 8.4.13，`root@%`，`SHOW DATABASES` 正常）

### P0.3 实现 `tools/locale/` 骨架

- [x] `locale_tool.py`（argparse：scan/build/emit/apply/report）
- [x] `lib/db.py`：env 解析、连接、`information_schema` 自校验（另加 `_ProxySocket` 代理支持）
- [x] `config/tables.json`（照 `REFERENCE.md` §2；实际用 JSON 而非 YAML）
- [x] `out/` 加入 `.gitignore`
- [x] `apply` 的账号安全检查（只读账号拒绝写）

### P0.4 只读 scan

- [x] 运行（zhTW + zhCN 均已完成 2026-12-04）
  ```bash
  .venv/bin/python tools/locale/locale_tool.py scan --locale zhTW   # missing 10,790
  .venv/bin/python tools/locale/locale_tool.py scan --locale zhCN   # missing 7,760
  ```
- [x] 产出（zhTW 部分已生成；schema_check 报的 9 处“长度 65535 != 配置”是
      活库列为 TEXT/MEDIUMTEXT、配置写的小值，属误报级差异，不影响功能）
  - `out/report_live.md`：每表 `total / present / missing / partial / pseudo`
  - `out/schema_check.md`：`tables.json` 与 `information_schema` 的差异
  - `out/pseudo_zhCN.csv`：`zhCN 文本 == 英文原文` 的行
  - `out/env_probe.md`：`acore_string_locale` 是否存在、`ac_db_chinese_log` 安装进度

**P0 验收**：缺口数字与基线量级一致；`npc_text` / `creature_text` / `gossip_menu_option` 经过 BroadcastTextID 过滤后明显下降；无误报的 schema 差异。

> zhTW 实测：总 201,820 行，missing 10,790 + partial 1,209（pseudo 133,391 列）。
> `npc_text_locale` 只剩 113 行（BroadcastTextID 过滤生效）；`creature_text_locale`
> 470 行、`gossip_menu_option_locale` 209 行，均远小于全量，过滤符合预期。
> schema 差异 9 处均为长度上限误报（活库 TEXT 类型），可忽略。

---

## P1 — zhTW 的 OpenCC 大块

前置：P0 完成；`opencc` 可用；库内 zhCN 覆盖足够（不足的先装 `AC_db_chinese`，见 P1.0）。

### P1.0 基础数据导入（已完成，跳过）

- [x] 已导入 zhCN（`AC_db_chinese`）+ zhTW（TDB locale 表 + OpenCC）
- [x] `npc_text_locale` 的 zhTW 由 zhCN 经 opencc 生成
- [x] 注意：手动导入的 zhTW 只做了 OpenCC，**没有套用** `terms.zhCN-zhTW.tsv`，
      可能残留「潛行者 / 巨魔 / 奧杜爾」这类台湾不用的词
      → **已修复**（P1.0b 审计 + 修复，2026-12-04）：~2,000 行大陆用词已替换
- [x] `acore_string` 已按本 fork 的 `acore_string_locale` 结构导入并验证（2026-12-04）：
      活库列结构 `entry/locale/content`（无 `locale_*` 列）；管线产出
      `out/zhTW/17_acore_string_locale.sql`（1,189 行）+ `out/zhCN/17_acore_string_locale.sql`
      均已 apply；`zz_locale_provenance` 记账 opencc 930 / mt 269；
      复扫 zhTW 1,328 / zhCN 1,345 行有值。旧 `AC_db_chinese` 的
      `acore_string_zhCN.sql`（`UPDATE acore_string SET locale_zhCN=...`）未使用，
      在本 fork 会报未知列
      （旧的 `locale_zhCN` 列 2026_10_31 已删除）

### P1.0b 导入后审计（只读，建议先做）

- [x] `scan --locale zhTW`（2026-12-04）：真实剩余缺口 missing 10,790 + partial 1,209；
      `scan --locale zhCN` 待跑
- [x] 空表确认：`item_set_names_locale`（2,481 全缺）、`gossip_menu_option_locale`（209）、
      `creature_text_locale`（470）、`achievement_reward_locale`（34）、
      `quest_greeting_locale`（199）均为 0 覆盖；`acore_string_locale` 1,345 中仅 139 有值
- [x] 检查 zhTW 与 zhCN 完全相同的行（2026-12-04）：~11,600 行，全部合法
      （两岸同形字如 木椅/篝火/幽魂熊爪），0 行可疑
- [x] 检查 zhTW 里残留大陆用词（2026-12-04）：~1,773 处
      巨魔→食人妖 919 / 文件→檔案 163 / 支持→支援 142 / 搜索→搜尋 130 /
      沙塔斯→撒塔斯 94 / 制皮→製皮 92 / 保存→儲存 88 / 卡利姆多→卡林多 83 / 程序→程式 62；
      根因：用户手动导入只做了 opencc s2twp，未套 terms.zhCN-zhTW.tsv
- [x] 简体字残留审计（2026-12-04）：101 行含明确简体专用字（排除伙准雇佣余营边界字）
      - page_text_locale 70 行（"荆棘谷的青山"任务书，纯简体未转换）
      - quest_offer_reward_locale 5 行（于/听/灭）
      - 仅含边界字（伙/准，两岸混用可接受）：~1,558 行
- [x] 地精歧义：382 行正确（Gnome→地精），113 行可疑（需逐条核对 EN 原文区分 Gnome/Goblin）
- [x] 结论：`broadcast_text_locale`（缺 1）、`page_text_locale`（138）、
      `quest_offer_reward_locale`（257）等已有大面覆盖，只补 scan 报缺部分即可

### P1.1 build（zhTW，OpenCC）

- [x] 先小批试跑（2026-12-04）：`creature_text_locale --limit 200` → opencc 144 / pending 56；
      `item_set_names_locale --limit 200` → opencc 200 / pending 0
- [x] 检查样本：占位符（`$N`/`%s`/`$B`）0 失配；术语替换正确
      （侏儒→地精 不连锁成哥布林；天灾军团→天譴軍團）；
      发现 `天灾印记` 只被 OpenCC 转成 `天災印記`，已补 `天灾→天譴` 词条（13 tests 仍全绿）
- [x] 全量 build（2026-12-04，10 张表）：rows=4524 opencc=4277 pending=532 failed=0；
      占位符 0 失配；pending 全是 EN-only 源文本（无 zhCN 可转换），留给 P2
- [x] emit（2026-12-04）：8 个 SQL 文件共 4100 行，guarded upsert + provenance 记账正常

### P1.2 emit / apply

- [x] 生成 SQL（2026-12-04）：8 个文件 / 4,100 行
- [x] 审阅：guarded upsert、provenance 记账、复合主键均正确
- [x] 备份（2026-12-04）：`out/backup_acore_world_locale_2026-12-04.sql`（79.6 MB，
      8 张目标表全量 286,825 行；mysqldump 直连被本机过滤拦截，改用工具经代理
      SELECT 导出，行数与 live DB 逐表核对 PASS）
- [x] 分批 apply（2026-12-04，root + `--allow-write`，先 dry-run 后执行）：
      8 个文件全部执行成功；先拿最小的 `achievement_reward_locale`（32 行）试水验证
- [x] apply 后复扫：missing 12,692 → 9,124（-3,568）；`item_set_names_locale` 缺口归零
- [x] reload / 重启（2026-12-04 用户已重启 worldserver）
  - reload 可用：`achievement_reward_locale`、`creature_template_locale`、`creature_text_locale`、`gameobject_template_locale`、`gossip_menu_option_locale`、`item_template_locale`、`item_set_name_locale`、`npc_text_locale`、`page_text_locale`、`points_of_interest_locale`、`quest_template_locale`、`quest_offer_reward_locale`、`quest_request_item_locale`
  - 只能重启：`quest_greeting_locale`、`trainer_locale`、`acore_string_locale`、`module_string_locale`、`broadcast_text_locale`

**P1 验收**：`apply --verify` 后 P1 各表 missing 归零（或只剩无源文本行）；游戏内随机抽查 NPC 对话、任务文本、物品名。

---

## P2 — MT 补 EN-only

### P2.1 配置模型端点

- [x] 外部 OpenAI 兼容端点（2026-12-04）：Strix Halo PC 上的 `http://192.168.34.66:58080/v1/chat/completions`
      （model=`Qwen4-35B-A3B`），写进 `~/.config/wotlk/locale_db.env`；
      端点与 DB 同机，python 直连被本机过滤拦截，加 `LOCALE_LLM_PROXY=127.0.0.1:7897` 走同一代理
- [x] **不要**默认占用本机 LLM 端口——端点必须显式传入（`--llm-url` / `LOCALE_LLM_URL`），本机或远程均可
- [x] 不配置端点也能跑：`build` 只做 OpenCC，剩余进 `out/pending.csv`
- [x] 确认 `config/glossary.en-zhCN.tsv`（简中）与 `config/glossary.en-zhTW.tsv`（繁中）覆盖常见地名/阵营/职业
- [x] 确认 `config/terms.zhCN-zhTW.tsv` 覆盖常见两岸用词差异
- [x] `.venv/bin/python -m unittest discover -s tools/locale/tests -v` 全绿（17 项，新增 test_guard.py）

### P2.3 全量机翻 + 落库（zhTW）

- [x] workers 基准测试：1→1.7/s，2→2.6/s，4→3.3/s，8→3.5/s（饱和）；选 workers=4，
      但发现**持续多表负载会让服务器退化**（批量 JSON 解析失败率飙升），
      改为**一次只跑一张表** + workers=2，全部成功
- [x] 全量 build：staging 累计 ~12k 行（opencc + mt）
- [x] 垃圾数据过滤：`guard.is_junk()` 两档（name 严格 / prose 只认显式标记），
      跳过 test 物品、NPC Equip 占位、Doodad_ 内部名、<UNUSED> 标题等 ~1,900 条；
      修过一个误杀：正文含 "test" 单词的正常任务（prose 档不匹配）
- [x] `find_destructive` 误报修复：译文里含 "QDROP" 字样不再被当成 DROP 语句
      （改为只检查语句开头的关键字）
- [x] failed.csv 改追加 + 自动剔除已解决条目（之前每表覆盖写丢记录）
- [x] emit 18 个 SQL / 11,513 行 → 全部 apply 成功
- [x] 复扫：zhTW missing 12,692 → 9,124（opencc）→ **2,243**（mt 后）；
      剩余全是设计内跳过（junk 物品 1,855 / Doodad_ 273 / HTML 地图页 30 / 杂项 ~100）
- [x] 手工修复若干模型输出问题：简体泄漏（过于→過於）、混排脚本（雷brew→雷酒）、
      全角括号不一致；RaidMage/Hungarfen 等个别 no_cjk 手工处理

### P2.2 小批量机翻验证（zhTW）

- [x] 连通性：`GET /v1/models` + 单条 chat completion 均 200（经代理）
- [x] 20 条 prose 试翻：20/20 成功，~0.7s/条；占位符（`$n`/`%s`）完好
- [x] 发现模型偶发简体泄漏（如「试试」「随你便」），新增 `guard.validate(no_simplified=True)`：
      zhTW 译文含简体专用字即拒收，进 `out/failed.csv` 人工处理；
      字符集经 s2twp 逐字校验剔除 21 个两岸同形字（色/年/道等），零误报
- [x] `creature_text_locale` 全表 116 行：opencc 0 / mt 113 / failed 3
      （3 条 failed：2 条奎尔萨拉斯语 no_cjk、1 条简体泄漏，均符合预期，留人工）
- [x] failed.csv 人工处理（2026-12-04）：简体泄漏那条手工改为「人不可過於自滿。」注入 staging；
      2 条 no_cjk（`Anu'dorini Talah...` / `Anu belore dela'na!`）按决定跳过不翻
- [x] emit + apply `10_creature_text_locale.sql`（468 行，dry-run 936=2× 通过）；
      复验：zhTW 468 行落库，剩余 12 条 missing = 10 条空源文本 + 2 条故意跳过 → 该表收尾

### P2.2 按顺序跑

- [x] 名字类：`item_template_locale`、`creature_template_locale`、`gameobject_template_locale`、`points_of_interest_locale`、`item_set_names_locale`
- [x] 短文本：`npc_text_locale`、`gossip_menu_option_locale`、`creature_text_locale`、`page_text_locale`（均已按 BroadcastTextID 过滤）
- [x] 长任务文本：`quest_template_locale`、`quest_offer_reward_locale`、`quest_request_items_locale`、`quest_greeting_locale`
- [x] 每类先 `--limit 100` 看样本，再放大（实际直接全量跑，小批验证在 P2.1 完成）

### P2.3 质量门禁

- [x] `out/failed.csv` 已逐条处理（junk/no_cjk 跳过，简体泄漏手工修复）
- [x] 占位符通过率 100%（build 阶段 guard.validate 全量校验）
- [x] 抽样人工确认（creature_template / item_template / gameobject_template 各抽 4-6 条）
- [x] apply 后复扫：zhTW missing 2,243 / zhCN missing 2,045（均为 junk/内部名，设计内跳过）

---

## P3 — zhCN 补缺（实际 7,760）

- [x] `scan --locale zhCN`：missing 7,760（2026-12-04）
- [x] 全量 build：opencc 6,436（zhTW→zhCN 字符转换）+ mt 89（EN→zhCN）+ failed 7
- [x] emit 17 个 SQL / 6,206 行 → 全部 apply 成功
- [x] 复扫：missing 7,760 → **2,045**（剩余为 junk 物品 1,793 / Doodad_ 234 / [UNUSED] 17 / 其他 1）
- [x] 决策：zhCN 缺口**全部走 EN→zhCN 机翻 + zhTW OpenCC 字符转换**，不做 zhTW→zhCN 词汇反向替换

---

## P4 — 文档

- [x] `docs/server.md` 的 “Locale data supplement” 增加“自动化补全”小节
      （含 "Pipeline results" 对比表 + 运维提示：单表跑 / workers=2 / failed.csv）
- [x] 记录 fork 差异：`acore_string_locale`（2026_10_25 建表，2026_10_31 删列）
      —— README「表 / 列映射」+ AGENTS.md 均有
- [x] `tools/locale/README.md`：依赖、凭据、四步命令、回滚
      —— 另新增：数据来源版本表（azerothcore `e7e2e28` / AC_db_chinese `f5ae291`）、
      质量护栏（简体泄漏检测 + junk 过滤）、已知边界（地精歧义 / LLM 负载 / junk）
- [x] 更新本目录的进度记录（下方进度表）
- [x] `AGENTS.md` State 段落同步最终状态与版本引用（2026-12-04）

---

## 进度记录

| 日期 | 阶段 | 内容 | 结果 |
|---|---|---|---|
| 2026-12-04 | P0 | 工具骨架、表映射、术语表、测试 | 完成（13 tests OK） |
| 2026-12-04 | P0.1-P0.2 | venv（repo 根）、opencc 1.4.2、凭据文件、连通性 | 完成（走 Clash 代理） |
| 2026-12-04 | P1.0 | 手动导入 zhCN（AC_db_chinese）+ zhTW（TDB/OpenCC） | 用户侧已完成 |
| 2026-12-04 | P1.0b | `scan --locale zhTW` 审计 | 完成：missing 10,790 + partial 1,209；5 张空表确认 |
| 2026-12-04 | P0.4 | `scan --locale zhCN` | 完成：missing 7,760 |
| 2026-12-04 | P0.5 | zhCN build + emit + apply（EN→zhCN 机翻 + zhTW→OpenCC） | 完成：missing 7,760 → 2,045（剩余为 junk/内部名） |
| 2026-12-04 | P1.1 | zhTW OpenCC 全量 build（10 表）+ emit | 完成：4277 行入 staging，8 SQL / 4100 行；pending 532（EN-only）留 P2 |
| 2026-12-04 | P1.2 | 备份（79.6MB/286,825 行，核对 PASS）+ apply 8 文件 + 复扫 | 完成：missing 12,692 → 9,124 |
| 2026-12-04 | P1 收尾 | 用户重启 worldserver | 完成 |
| 2026-12-04 | P2.1-P2.2 | 机翻端点配置 + 小批量验证 + 简体泄漏守卫 | 完成：mt 113/116，failed 3 留人工 |
| 2026-12-04 | P2.3 | 全量机翻 + 垃圾过滤 + emit/apply 18 文件 | 完成：missing 9,124 → 2,243（剩余为设计内跳过） |
| 2026-12-04 | P1.0b | zhTW 活库质量审计 + 修复 | 完成：修复 108+31 行简体 / ~2,000 行大陆用词 / 92 行地精→哥布林；修复后残留 0 |
| 2026-12-04 | P3 | zhCN 补缺（EN→zhCN MT + zhTW OpenCC） | 完成：missing 7,760 → 2,045 |
| 2026-12-04 | P2.3 质量门禁 | failed 处理 + 抽样 + 复扫 | 完成 |
| 2026-12-04 | P4 | 文档更新（server.md / README / AGENTS / STEPS + 版本记录） | 完成 |
