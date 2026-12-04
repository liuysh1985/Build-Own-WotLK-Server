"""翻译结果校验：占位符、长度、空译、换行。"""

from __future__ import annotations

import re
from collections import Counter

# 魔兽世界 3.3.5 文本里需要原样保留的标记
TOKEN_RE = re.compile(
    r"""
    (?:
        \$(?:N|C|R|B|n)            # 玩家/职业/种族/换行
      | \$G[^;]*;                  # 性别分支 $Gmale:female;
      | %[sduf]                    # printf
      | \|c[0-9a-fA-F]{8}          # |cffRRGGBB
      | \|r                        # 颜色结束
      | \|H[^|]*\|                 # |H...|
      | \|h                        # 链接文本结束
      | \|T[^|]*\|                 # |T...|
      | \|t                        # 贴图结束
      | \|n                        # 换行
      | \{\}                       # acore_string 参数
    )
    """,
    re.VERBOSE,
)

CJK_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
ASCII_WORD_RE = re.compile(r"[A-Za-z]{4,}")

# 简体专用字（繁中文本里绝不出现的字）：zhTW 译文里出现即视为泄漏。
# 集合经 s2twp 逐字校验：凡 s2twp 转换后不变的字符（两岸同形，如 色/年/道）已剔除，
# 避免 藏/西/著 这类同形字误报。注意「没」在繁中也作异体使用，不列。
SIMPLIFIED_ONLY_CHARS = set(
    "与业丛丝两严丧个临为丽举义乐习乡书买乱争于亏云亘亚产亲"
    "亿仅从仑仓仪们价众优伙会伞伟传伤体余佣侦侧侨俩俭债倾偿儿兑党"
    "兰关兴兹养兽冈册写军农冯冲决况冻净准凉减凑凤凯击凿刘则刚创删别刹"
    "医卖卫厂厅历厉压厌厕厢厨参双发叙叹吗听启呐呒呕呗员呛呜哑哒哗啰"
    "园国圣处头学宽开惊战户掺时显晓来气电纲绍经绒绕绘给绝统继绩续维缨缩"
    "罗罚罢羁羟联聪肃胁脉脑脸腾艰艺节苏药莱获营萧萨蓝蕴虚虫蚀蛮补装裤"
    "观规视览觉触计订认讨让训议讯记讲许论设访证评识诉词译试诗话询该详语误"
    "说请诸读课谁调谈谊谓贤账质购贵费贺贾赃资赋赌赎赏赔赖赚赛赞赠赢赵"
    "趋跃跄践跶车轨转轮软轻载较辅辈辉辑输辖辗辙边达迁过运还这迟逊递遗邓"
    "邮邻郑鉴钳长门闭问闻队阳阴阵阶际陆陈陕险随隐难雇顶项顺须顾顿颁颂预"
    "频颗颜额飞饭饰饱饲饼馆马驶驿验鱼鸟齐齿龄龙龟"
)
SIMPLIFIED_ONLY_RE = re.compile("[" + re.escape("".join(SIMPLIFIED_ONLY_CHARS)) + "]")


def tokens(text):
    return Counter(TOKEN_RE.findall(text or ""))


def validate(source, translated, max_len=None, require_cjk=True,
             no_simplified=False):
    """返回 (ok, reasons)。

    no_simplified=True 时（目标 zhTW），译文含简体专用字即判失败。
    """
    reasons = []
    if translated is None:
        return False, ["empty"]
    text = translated.strip()
    if not text:
        return False, ["empty"]

    src_tokens = tokens(source)
    dst_tokens = tokens(text)
    if src_tokens != dst_tokens:
        missing = src_tokens - dst_tokens
        extra = dst_tokens - src_tokens
        if missing:
            reasons.append("missing_tokens=%s" % dict(missing))
        if extra:
            reasons.append("extra_tokens=%s" % dict(extra))

    if max_len:
        # 去掉颜色/链接等标记后再算长度更接近客户端限制，这里保守按原文长度
        if len(text) > max_len:
            reasons.append("too_long=%d>%d" % (len(text), max_len))

    if require_cjk and ASCII_WORD_RE.search(source or "") and not CJK_RE.search(text):
        reasons.append("no_cjk")

    if (source or "").count("\n") != text.count("\n"):
        reasons.append("newline_count_mismatch")

    if no_simplified:
        hits = sorted(set(SIMPLIFIED_ONLY_RE.findall(text)))
        if hits:
            reasons.append("simplified_chars=%s" % "".join(hits))

    return (not reasons), reasons


def cjk_ratio(text):
    if not text:
        return 0.0
    hits = len(CJK_RE.findall(text))
    return hits / max(len(text), 1)


# 开发/测试遗留数据：暴雪留在数据库里、玩家永远看不到的条目（test 物品、
# NPC Equip 占位、Doodad_ 内部模型名等）。build 阶段直接跳过，不进 staging。
#
# 分两档：
# - JUNK_NAME_RE：名字类列（物品/生物/游戏对象名）用，匹配整个名字里的测试痕迹
# - JUNK_PROSE_RE：长文本列用，只匹配显式标记（<TEST>、<UNUSED>、NPC Equip 等），
#   避免把正文里出现 "test" 这个普通单词的任务文本误杀
JUNK_NAME_RE = re.compile(
    r"""
    (?:
        \btest\b              # Test / test / (Test)
      | \bzzOLD\b             # 已废弃的旧物品
      | \bNPC\s+Equip\s+\d+   # NPC 装备占位
      | ^Doodad_                # 内部模型名
      | ^AuctionNode$           # 内部节点
      | \bGM\s+(can|only)      # GM 专用提示
      | ^\s*<\s*(TEST|UNUSED)  # <TEST> / <UNUSED> 标题
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)

JUNK_PROSE_RE = re.compile(
    r"""
    (?:
        ^\s*<\s*(TEST|UNUSED)   # <TEST> / <UNUSED> 标题
      | \bNPC\s+Equip\s+\d+    # NPC 装备占位
      | ^Doodad_                  # 内部模型名
    )
    """,
    re.VERBOSE | re.IGNORECASE,
)


def is_junk(source, kind="name"):
    """源文本是否为开发/测试遗留（不应翻译导入）。

    kind: "name"/"short" 用严格档；"prose" 只认显式标记，避免误杀正文。
    """
    text = source or ""
    if kind == "prose":
        return bool(JUNK_PROSE_RE.search(text))
    return bool(JUNK_NAME_RE.search(text))


def looks_untranslated(source, translated):
    """粗略判断是否仍是英文。"""
    if not source or not translated:
        return False
    if not ASCII_WORD_RE.search(source):
        return False
    return not CJK_RE.search(translated)
