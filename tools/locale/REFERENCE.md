# 参考数据与实现细节

> 所有映射均按本地源码核对，路径前缀：
> `/Users/victorliu/Workspace/github-repos/azerothcore-wotlk/`

---

## 1. 基线覆盖（官方 base SQL + AC_db_chinese）

数据来源：
- 官方：`data/sql/base/db_world/*_locale.sql`（按 locale 字符串出现次数统计）
- 社区：`/Users/victorliu/Workspace/github-repos/AC_db_chinese/reports/coverage.md`（zhCN 225,488 / 235,051 = 95.9%）

| locale 表 | 基数 | 基线 zhCN | 基线 zhTW | 缺 zhTW |
|---|---:|---:|---:|---:|
| achievement_reward_locale | 115 | 36 | 0 | 115 |
| broadcast_text_locale | 73,039 | 72,941 | 72,947 | ~92 |
| creature_template_locale | 29,947 | 23,953 | 26,522 | ~3,425 |
| creature_text_locale | 18,591 | 14,026 | 0 | 18,591 |
| gameobject_template_locale | 21,581 | 19,117 | 18,753 | ~2,828 |
| gossip_menu_option_locale | 4,677 | 4,556 | 4,277 | ~400 |
| item_set_names_locale | 2,481 | 2,481 | 0 | 2,481 |
| item_template_locale | 46,096 | 42,639 | 42,916 | ~3,180 |
| module_string_locale | 0 | 0 | 0 | 0 |
| npc_text_locale | 8,361 | 8,231 | 0 | 8,361 |
| page_text_locale | 1,951 | 1,946 | 30 | ~1,921 |
| pet_name_generation_locale | 312 | 0 | 0 | 312（默认跳过） |
| points_of_interest_locale | 463 | 453 | 0 | 463 |
| quest_greeting_locale | 206 | 0 | 0 | 206 |
| quest_offer_reward_locale | 8,660 | 9,089 | 0 | 8,660 |
| quest_request_items_locale | 7,757 | 7,437 | 0 | 7,757 |
| quest_template_locale | 9,464 | 9,459 | 4,543 | ~4,921 |
| trainer_locale | 126 | 125 | 125 | 1 |

**zhTW 合计缺口 ≈ 63,700 个实体**（基线口径；以活库 scan 为准）。

zhCN 缺口 ≈ **9,563**，集中在：
- `creature_text_locale`：4,241
- `item_template_locale`：3,030
- `creature_template_locale`：2,659
- `gameobject_template_locale`：1,546
- `achievement_reward_locale`：79
- `game_event`（主表直译）：110
- `quest_greeting_locale` / `trainer_locale` / `pet_name_generation_locale` / `module_string_locale`：官方无 zhCN

---

## 2. 表 / 列映射（源码核对）

| locale 表 | 主键 | 源表 → 目标列 |
|---|---|---|
| `creature_template_locale` | `entry` | `creature_template.name` → `Name`；`subname` → `Title` |
| `gameobject_template_locale` | `entry` | `gameobject_template.name` → `name`；`castBarCaption` → `castBarCaption` |
| `item_template_locale` | `ID` = `item_template.entry` | `name` → `Name`；`description` → `Description` |
| `item_set_names_locale` | `ID` = `item_set_names.entry` | `name` → `Name` |
| `broadcast_text_locale` | `ID` | `MaleText` / `FemaleText` |
| `npc_text_locale` | `ID` | `text0_0..text7_1` → `Text0_0..Text7_1`（8×2） |
| `page_text_locale` | `ID` | `page_text.Text` → `Text` |
| `points_of_interest_locale` | `ID` | `points_of_interest.Name` → `Name` |
| `gossip_menu_option_locale` | `MenuID, OptionID` | `OptionText`、`BoxText` |
| `creature_text_locale` | `CreatureID, GroupID, ID` | `creature_text.Text` → `Text` |
| `achievement_reward_locale` | `ID` | `achievement_reward.Subject` → `Subject`；**`Body` → `Text`** |
| `quest_offer_reward_locale` | `ID` | `quest_offer_reward.RewardText` → `RewardText` |
| `quest_request_items_locale` | `ID` | `quest_request_items.CompletionText` → `CompletionText` |
| `quest_greeting_locale` | `ID, type` | `quest_greeting.Greeting` → `Greeting` |
| `trainer_locale` | `Id` | `trainer.Greeting` → `Greeting_lang` |
| `acore_string_locale` | `entry, locale` | `acore_string.content_default` → `content` |
| `module_string_locale` | `module, id, locale` | `module_string.string` → `string` |
| `pet_name_generation_locale` | `ID, Locale` | `pet_name_generation.word` → `Word`（随机音节，默认跳过） |

### 2.1 `quest_template_locale` 的列名错位（重要）

`QuestDef.cpp:90` 的字段顺序 + `ObjectMgr.cpp:5911` 的 SELECT 列顺序：

| locale 列 | 实际来源 |
|---|---|
| `Title` | `quest_template.LogTitle` |
| `Details` | `quest_template.QuestDescription` |
| `Objectives` | `quest_template.LogDescription` |
| `EndText` | `quest_template.AreaDescription` |
| `CompletedText` | `quest_template.QuestCompletionLog` |
| `ObjectiveText1..4` | `quest_template.ObjectiveText1..4` |

> 注意：不要按列名望文生义。`Details` 不是 `LogDescription`，`Objectives` 也不是 `QuestDescription`。

---

## 3. 源码位置索引

| 主题 | 位置 |
|---|---|
| creature_template_locale | `src/server/game/Globals/ObjectMgr.cpp:401` |
| gossip_menu_option_locale | `ObjectMgr.cpp:430` |
| pet_name_generation_locale | `ObjectMgr.cpp:459` |
| points_of_interest_locale | `ObjectMgr.cpp:501` |
| item_template_locale | `ObjectMgr.cpp:3269` |
| item_set_names_locale | `ObjectMgr.cpp:3945` |
| quest_template_locale | `ObjectMgr.cpp:5911` |
| page_text_locale | `ObjectMgr.cpp:6540` |
| npc_text_locale | `ObjectMgr.cpp:6795` |
| quest_greeting_locale | `ObjectMgr.cpp:6956` |
| quest_offer_reward_locale | `ObjectMgr.cpp:7019` |
| quest_request_items_locale | `ObjectMgr.cpp:7048` |
| gameobject_template_locale | `ObjectMgr.cpp:7710` |
| module_string_locale | `ObjectMgr.cpp:9523` |
| acore_string_locale | `ObjectMgr.cpp:9610` |
| trainer_locale | `ObjectMgr.cpp:10103` |
| broadcast_text_locale | `ObjectMgr.cpp:10671` |
| achievement_reward_locale | `src/server/game/Achievements/AchievementMgr.cpp:3128` |
| creature_text_locale | `src/server/game/Texts/CreatureTextMgr.cpp:176` |
| quest 字段顺序 | `src/server/game/Quests/QuestDef.cpp:90` |
| npc_text BroadcastTextID 优先 | `src/server/game/Handlers/QueryHandler.cpp:274` |
| creature_text BroadcastTextId 优先 | `src/server/game/Texts/CreatureTextMgr.cpp:475` |
| gossip BroadcastTextID 优先 | `src/server/game/Entities/Player/PlayerGossip.cpp:177` |
| 可 reload 的 locale 表 | `src/server/scripts/Commands/cs_reload.cpp:117` |

---

## 4. 可达性过滤（避免白翻译）

带 `BroadcastTextID` 的行，客户端优先使用 `broadcast_text`（其 zhTW 已有约 7.3 万行），此时 `*_locale` 不生效。

```sql
-- npc_text：8 个 BroadcastTextID 全为 0 才需要翻译
SELECT ID FROM acore_world.npc_text
WHERE BroadcastTextID0 = 0 AND BroadcastTextID1 = 0
  AND BroadcastTextID2 = 0 AND BroadcastTextID3 = 0
  AND BroadcastTextID4 = 0 AND BroadcastTextID5 = 0
  AND BroadcastTextID6 = 0 AND BroadcastTextID7 = 0;

-- creature_text
SELECT CreatureID, GroupID, ID FROM acore_world.creature_text
WHERE BroadcastTextId = 0;

-- gossip_menu_option
SELECT MenuID, OptionID FROM acore_world.gossip_menu_option
WHERE OptionBroadcastTextID = 0 AND BoxBroadcastTextID = 0;
```

---

## 5. 本 fork 特有的差异

### 5.1 `acore_string` 已迁移到 `acore_string_locale`

- `data/sql/updates/db_world/2026_10_25_00.sql`：新建 `acore_string_locale (entry, locale, content)`。
- `data/sql/updates/db_world/2026_10_31_00.sql`：把 `acore_string.locale_*` 列的数据迁移过去，然后 **DROP 掉这些列**。
- 后果：`AC_db_chinese`（2026-10-08 版本）的
  `locales/world/20_acore_string/acore_string_zhCN.sql` 使用
  `UPDATE acore_string SET locale_zhCN=...`，在本题服务器上 **会报未知列错误**。
- 处理：把它改写成写 `acore_string_locale`，或安装时跳过该文件。

### 5.2 `quest_offer_reward` / `quest_request_items` 是独立表

不是 `quest_template` 的列；locale 表分别对应这两张表。

### 5.3 `AC_db_chinese` 无 zhTW

它是纯 zhCN 包；zhTW 必须自行补全。

---

## 6. SQL 模板

### 6.1 守卫式 upsert（只填空）

```sql
SET NAMES utf8mb4;
START TRANSACTION;

INSERT INTO `acore_world`.`creature_template_locale`
  (`entry`,`locale`,`Name`,`Title`,`VerifiedBuild`)
VALUES
  (123,'zhTW','貴族','',0),
  (456,'zhTW','守衛','城鎮衛兵',0)
AS new
ON DUPLICATE KEY UPDATE
  `Name`  = IF(`Name`  IS NULL OR `Name`  = '', new.`Name`,  `Name`),
  `Title` = IF(`Title` IS NULL OR `Title` = '', new.`Title`, `Title`);

COMMIT;
```

> MySQL 8.4：`VALUES()` 已弃用但仍可用；优先使用 `AS new` 行别名。
> MariaDB 不支持 `AS new`，如需兼容则退回 `VALUES()`。

### 6.2 provenance 记账表

```sql
CREATE TABLE IF NOT EXISTS `acore_world`.`zz_locale_provenance` (
  `table_name` varchar(64) NOT NULL,
  `pk`         varchar(255) NOT NULL,
  `locale`     varchar(4) NOT NULL,
  `source`     enum('official','community','opencc','mt') NOT NULL,
  `src_hash`   char(64) NOT NULL,
  `model`      varchar(64) DEFAULT NULL,
  `updated_at` timestamp NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (`table_name`,`pk`,`locale`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
```

### 6.3 只读 scan 示例

```sql
SELECT
  COUNT(*)                                    AS base_rows,
  SUM(l.entry IS NOT NULL AND l.Name <> '')   AS filled,
  SUM(l.entry IS NULL)                        AS missing
FROM acore_world.creature_template c
LEFT JOIN acore_world.creature_template_locale l
  ON l.entry = c.entry AND l.locale = 'zhTW';
```

---

## 7. 占位符与格式校验

必须保持数量/顺序一致：

| 类型 | 示例 |
|---|---|
| 玩家信息 | `$N` `$C` `$R` `$Gmale:female;` |
| 换行 | `$B`、`\n` |
| printf | `%s` `%d` `%u` `%f` |
| 颜色 | `\|cffRRGGBB ... \|r` |
| 链接 | `\|Hquest:123\|h[名称]\|h` |
| 贴图 | `\|T...\|t` |
| 换行 | `\|n` |
| 系统字符串 | `{}`（`acore_string` / `acore_string_locale`） |

校验策略：

1. 用正则提取 token；
2. 对源文本和译文本做**多重集相等**比较；
3. 不等 → 重试 1 次（更严格的 prompt）；
4. 仍不等 → 回退英文并写入 `out/failed.csv`。

其他检查：

- 长度：从 `information_schema` 取列定义，按字符数校验（`char(100)` / `varchar(255)`）。
- 空译：prose 类译文若不含任何 CJK 字符 → 判定失败。
- 只翻译源文本非空的行（`name <> ''` 等）。

---

## 8. OpenCC 与术语表

```bash
opencc -c s2twp.json -i zhCN.txt -o zhTW.txt
```

### 8.1 三份术语文件

| 文件 | 用途 | 方向 |
|---|---|---|
| `glossary.en-zhCN.tsv` | zhCN 机翻提示词 | English → 简体（官方译名） |
| `glossary.en-zhTW.tsv` | zhTW 机翻提示词 | English → 台灣官方譯名 |
| `terms.zhCN-zhTW.tsv` | OpenCC 后处理 | 简体 → 台灣正體（**用語**差异） |

分工原则：`glossary.*` 只影响 LLM 提示词；`terms.*` 只影响 OpenCC 之后的替换。
zhTW 不给模型塞简中术语，避免简体字泄漏。

### 8.2 terms 文件覆盖范围

- 種族/職業：`潜行者→盜賊`、`巨魔→食人妖`、`暗夜精灵→夜精靈`、
  `侏儒→地精`、`地精→哥布林`、`亡灵→不死族`、`萨满祭司→薩滿`
- 地名/副本：`诺森德→北裂境`、`卡利姆多→卡林多`、`奥格瑞玛→奧格瑪`、
  `乌特加德→俄特加德`、`魔枢→奧核之心`、`奥杜尔→奧杜亞`、
  `冰冠堡垒→冰冠城塞`、`冬拥湖→冬握湖`
- 專業/屬性：`珠宝加工→珠寶設計`、`爆击→致命一擊`、`急速→加速`、
  `法术强度→法術能量`
- 系統/介面：`信息→資訊`、`界面→介面`、`文件→檔案`、`服务器→伺服器` 等

### 8.3 替换算法

单趟、最长优先（`lib/opencc.py::_apply_terms`），按首字建索引。
不能用连续 `str.replace`：`侏儒→地精` 与 `地精→哥布林` 会连环误转；
`亡灵天灾` 也会被 `亡灵→不死族` 截断。长词（`亡灵天灾→天譴軍團`）排前面即可。

### 8.4 回归测试

```bash
python3 -m unittest discover -s tools/locale/tests -v
```

覆盖：术语左右不同、键不重复、zhTW glossary 无简体字、单趟替换不连坐、
长词优先、tables.json 必填字段/主键列数。

---

## 9. 凭据文件模板

见同目录 `db.env.example`（数据库）与 `config/llm.env.example`（可选的外部机翻端点）。
