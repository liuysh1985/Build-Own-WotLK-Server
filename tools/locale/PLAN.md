# WotLK 私服 zhCN / zhTW 汉化补全 — 总方案

> 目标仓库（实现落地）：`/Users/victorliu/Workspace/Build-Own-WotLK-Server`
> 本地参考资料：`/Users/victorliu/Workspace/github-repos/azerothcore-wotlk`、`/Users/victorliu/Workspace/github-repos/AC_db_chinese`
> 文档位置：`tools/locale/`（`PLAN.md` / `STEPS.md` / `REFERENCE.md` / `README.md`）
> 状态：工具骨架已落地；zhCN/zhTW 基础数据已导入，先从导入后审计（P1.0b）继续

---

## 1. 背景与目标

服务器：AzerothCore（mod-playerbots 分支，fork 版本约 2026-11，镜像 tag `v20261113`）+ mod-playerbots。
客户端：zhCN / zhTW（见 `docs/client.md`）；服务端文本必须由数据库 `*_locale` 表提供。

现状：

- **zhCN** 已被社区包 `AC_db_chinese` 补到约 **95.9%**（225,488 / 235,051），剩余约 **9,500** 个实体。
- **zhTW** 官方基线只有约 17 万行，集中在 `broadcast_text` / `item_template` / `creature_template` / `gameobject_template` / `gossip_menu_option` / `quest_template` / `trainer`；其余表几乎为 0，**缺口约 6.4 万个实体**。

目标：

1. 以 **zhTW 为主、zhCN 补缺**，把两张 locale 的覆盖补到可用水平。
2. 不覆盖已有非空译文，可重复执行、可回滚。
3. 产出可审阅的 SQL 文件，而不是脚本直写数据库。
4. 工具代码放在本仓库 `tools/locale/`，流程写入 `docs/server.md`。

---

## 2. 核心策略：三层来源，按优先级叠加

| 层 | 来源 | 适用 | 说明 |
|---|---|---|---|
| **L1** | 已有官方/社区数据 | 全部 | 官方 base SQL + `AC_db_chinese`；**库里已有非空译文的一律跳过** |
| **L2** | zhCN → zhTW（OpenCC `s2twp` + 术语覆盖） | 有 zhCN 的行 | 专有名词沿用官方 zhCN 译名，比英译中稳定 |
| **L3** | EN → 中文（**外部** OpenAI 兼容 API），再转 zhTW | zhCN 也缺的行 | 只补最后缺口 |

关键判断：**zhTW 不应从英文直译**。zhCN 已有 96% 覆盖，且专有名词是暴雪官方译名；从 zhCN 繁化质量更高、成本更低。

---

## 3. 总体架构

```
活库 acore_world（只读）
        │
        ├─ scan ──► 缺口 / 可达性 / 伪翻译 / token 预估
        │
        ├─ L1 已有非空译文 ──► 跳过
        ├─ L2 zhCN ──opencc s2twp + terms.zhCN-zhTW──► zhTW
        └─ L3 仍缺 ──LLM──► zhCN ──opencc──► zhTW
        │
        ├─ emit ──► out/<locale>/*.sql（守卫式 upsert + provenance 记账）
        └─ apply ─► 事务导入 ─► .reload <表>_locale / 重启 worldserver
```

---

## 4. 工具设计（已实现）

目录（实现时创建）：

```text
tools/locale/
├── README.md
├── requirements.txt              # PyMySQL
├── locale_tool.py                # CLI: scan | build | emit | apply | report
├── config/
│   ├── tables.json               # 表映射 / 主键 / 可达性 / 长度 / kind
│   ├── glossary.en-zhCN.tsv      # 英文→简中术语（zhCN 机翻提示词）
│   ├── glossary.en-zhTW.tsv      # 英文→繁中术语（zhTW 机翻提示词）
│   └── terms.zhCN-zhTW.tsv       # 两岸用词差异（潜行者→盜賊 等）
├── lib/
│   ├── db.py                     # 连接、information_schema 自校验、env 文件解析
│   ├── opencc.py                 # s2twp + 术语覆盖
│   ├── llm.py                    # OpenAI 兼容端点、批量、重试、并发
│   ├── guard.py                  # 占位符 / 长度 / 换行校验
│   └── cache.py                  # SQLite 译文缓存（断点续跑）
└── out/                          # 生成物（gitignore）
```

CLI：

```bash
.venv/bin/python tools/locale/locale_tool.py scan   --locale zhTW
.venv/bin/python tools/locale/locale_tool.py build  --locale zhTW --limit 500
.venv/bin/python tools/locale/locale_tool.py emit   --locale zhTW --batch-size 1000
.venv/bin/python tools/locale/locale_tool.py apply  --file tools/locale/out/zhTW/03_creature_template_locale.sql --dry-run
.venv/bin/python tools/locale/locale_tool.py apply  --file tools/locale/out/zhTW/03_creature_template_locale.sql --verify
.venv/bin/python tools/locale/locale_tool.py report --locale zhTW
```

详细映射、SQL 模板、护栏规则见 `REFERENCE.md`；执行顺序见 `STEPS.md`。

---

## 5. 凭据文件约定

```text
~/.config/wotlk/locale_db.env       # 只读账号：scan / build / emit / report
~/.config/wotlk/locale_db_rw.env    # 写账号：apply（可选，单独文件）
```

格式（工具自己解析，不 `source`）：

```dotenv
LOCALE_DB_HOST=192.168.1.50
LOCALE_DB_PORT=3306
LOCALE_DB_USER=locale_ro
LOCALE_DB_PASSWORD=xxxxxxxx
LOCALE_DB_NAME=acore_world
LOCALE_DB_CONNECT_TIMEOUT=10
```

规则：

- 密码只在内存中使用，日志打码；不通过命令行参数传递。
- `apply` 只读 `locale_db_rw.env`；若账号是 `locale_ro` 直接拒绝写入。
- 文件权限建议 `600`，目录 `700`。
- 支持 `--env-file` 覆盖，支持 `LOCALE_DB_PASSWORD_FILE`（复用 `$RUNTIME_DIR/db.password`）。
- 优先级：命令行 > 环境变量 > env 文件 > 默认值。

---

## 6. 安全与质量约束

1. **只补缺**：目标行已存在且非空 → 跳过。
2. **守卫式 upsert**：`ON DUPLICATE KEY UPDATE col = IF(col IS NULL OR col='', new.col, col)`。
3. **provenance 记账**：`zz_locale_provenance` 记录来源（official / opencc / mt）、源文本 hash、模型，便于以后用更好来源精确覆盖。
4. **占位符必须保留**：`$N $C $R $Gmale:female; $B %s %d |c..|r |H..|h |T..|t |n \n {}` 多重集比对。
5. **长度校验**：按 `information_schema` 的列定义（`char(100)` / `varchar(255)` 等）。
6. **分批**：每批 500–1000 行，单文件单事务；首批 `--limit 200` 先验收。
7. **导入前备份**：提示 `mysqldump acore_world`。
8. **导入后回读**：`apply --verify` 重跑 scan，缺口归零才算成功。

---

## 7. 阶段划分

| 阶段 | 内容 | 产出 |
|---|---|---|
| **P0** | 依赖、凭据、连通性、只读 scan | `out/report_live.md`、`schema_check.md`、`pseudo_zhCN.csv`、`env_probe.md` |
| **P1.0** | 基础数据导入（zhCN + TDB zhTW + OpenCC） | **已由用户完成** |
| **P1.0b** | 导入后审计：真实剩余缺口、zhTW 用词残留 | 审计报告（只读） |
| **P1** | 只对 scan 仍缺的表跑 OpenCC（不再是“大块”） | `out/zhTW/*.sql` |
| **P2** | MT 补 EN-only（先名字类，再短文本，最后长任务文本） | `out/zhTW/*.sql` + `failed.csv` |
| **P3** | zhCN 补缺（约 9,500），含 `acore_string_locale` 适配 | `out/zhCN/*.sql` |
| **P4** | 文档更新（`docs/server.md`）与工具 README | 仓库文档 |

验收标准与命令见 `STEPS.md`。

---

## 8. 已知风险 / 注意事项

- **客户端 locale 决定显示**：enUS 客户端看不到 DB 译文。
- **DBC 文本不在范围内**：法术名、区域名、成就名、UI 来自客户端 DBC。
- **fork 差异**：`acore_string` 已迁移到 `acore_string_locale`（见 `REFERENCE.md` §5），旧 `AC_db_chinese` 脚本会报错。
- **`INSERT IGNORE` 是一次性的**：不可用于增量补全。
- **列名语义错位**：`quest_template_locale` 的 `Details`/`Objectives`/`EndText` 与直觉不同，必须按源码映射。
- **BroadcastTextID 优先级**：设置了有效 BroadcastTextID 的 `npc_text` / `creature_text` / `gossip_menu_option` 行，翻译 locale 表**不生效**。
- **机翻端点显式配置**：`--llm-url` / `LOCALE_LLM_URL`（本机或远程 OpenAI 兼容服务均可），没有默认值；模型服务由别处启动，本仓库不含 LLM 启动脚本。
- 不配置 `LOCALE_LLM_URL` 时 `build` 只做 OpenCC，剩余写入 `out/pending.csv`，可后续补跑。
- **外部 API 吞吐/费用**：6 万实体 + 长文本按调用量估算；建议名字类先跑，长任务文本分批过夜。

---

## 9. 后续实现前置条件

1. 建好凭据文件（见 §5）。
2. 本机安装 `PyMySQL`：`python3 -m pip install --user PyMySQL`。
3. PC 端 MySQL 3306 可从本机访问（必要时 SSH 隧道）。
4. 切换出 Plan 模式后，按 `STEPS.md` 从 P0 开始。
