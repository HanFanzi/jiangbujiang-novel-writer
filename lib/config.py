"""config 加载与校验。错误码见规格 §7.6。"""
import os
import re

from .util import NovelError, read_json

REQUIRED = [
    "book_id", "title", "status", "platform", "genre", "target_audience",
    "pov", "chapter_words", "word_count_mode", "batch_size",
    "chapters_per_volume", "target_words", "context_budget",
    "gate_mode", "path", "created_at",
]

ENUMS = {
    "status": {"planning", "writing", "paused", "completed"},
    "platform": {"tomato"},
    "target_audience": {"男频", "女频"},
    "pov": {"third_limited", "third_omniscient", "first"},
    "gate_mode": {"per_batch", "per_2batch"},
    "word_count_mode": {"no_whitespace", "whitespace"},
}

# book_id 是一段目录名：只允许中英文/数字/下划线/连字符。
# 用 fullmatch（P1-19）：`match` + `$` 会放过 `"abc\n"`（$ 匹配结尾换行之前），
# 带换行的 book_id 能通过校验、再拼进路径，等于给路径注入开了个口子。
BOOK_ID_RE = re.compile(r"[A-Za-z0-9\u4e00-\u9fa5_-]+")


class ConfigError(NovelError):
    """配置相关错误。"""


def load(root: str, book_id: str):
    """加载 novels/<book_id>/book.config.json。"""
    path = os.path.join(root, "novels", book_id, "book.config.json")
    if not os.path.exists(path):
        raise ConfigError("E_NOT_FOUND", f"✗ 找不到 {path}。请确认 book_id 是否正确")
    try:
        cfg = read_json(path)
    except Exception as e:
        raise ConfigError(
            "E_CONFIG_BROKEN",
            f"✗ `{path}` 读不了（{type(e).__name__}），文件可能写坏了。\n"
            f"  这本书的配置丢了，写章、检查、导出都用不了。从备份恢复或重新 init",
        )
    if cfg is None:
        raise ConfigError("E_CONFIG_BROKEN", f"✗ `{path}` 是空的。从备份恢复或重新 init")
    if not isinstance(cfg, dict):
        raise ConfigError(
            "E_CONFIG_BROKEN",
            f"✗ `{path}` 顶层应是对象，现在是 {type(cfg).__name__}。从备份恢复或重新 init",
        )
    validate(cfg, path)
    return cfg


def validate(cfg: dict, path: str = "book.config.json"):
    for k in REQUIRED:
        if k not in cfg:
            raise ConfigError(
                "E_SCHEMA_MISSING",
                f"✗ 缺少必填字段 `{k}`，在 `{path}`。请补一个对应类型的值",
            )
    for k, allowed in ENUMS.items():
        v = cfg.get(k)
        if v is not None and v not in allowed:
            raise ConfigError(
                "E_SCHEMA_RANGE",
                f"✗ `{k}` 取值 `{v}` 不在允许范围 {'/'.join(sorted(allowed))}，在 `{path}`。请改到范围内",
            )
    # ---- 类型校验（P2-6）----
    # 只判「在不在枚举/区间」不够：title 写成数字、batch_size 写成字符串，
    # 后面 len()/排序/算区间时才炸，而且炸出来是 TypeError 不是可读错误。
    if not isinstance(cfg["book_id"], str):
        raise ConfigError(
            "E_SCHEMA_RANGE",
            f"✗ `book_id` 应为字符串，现在是 {type(cfg['book_id']).__name__}，在 `{path}`。请改回字符串",
        )
    if not BOOK_ID_RE.fullmatch(cfg["book_id"]):
        raise ConfigError(
            "E_SCHEMA_RANGE",
            "✗ `book_id` 含非法字符，只允许中英文、数字、下划线、连字符。请改名",
        )
    if not isinstance(cfg["title"], str):
        raise ConfigError(
            "E_SCHEMA_RANGE",
            f"✗ `title` 应为字符串，现在是 {type(cfg['title']).__name__}，在 `{path}`。请改成书名文本",
        )
    if isinstance(cfg.get("batch_size"), bool) or not isinstance(cfg.get("batch_size"), int):
        raise ConfigError(
            "E_SCHEMA_RANGE",
            f"✗ `batch_size` 应为整数，现在是 {type(cfg.get('batch_size')).__name__}，"
            f"在 `{path}`。请填每批确认章数（如 10）",
        )
    cw = cfg.get("chapter_words") or {}
    if not isinstance(cw, dict) or "min" not in cw or "max" not in cw:
        raise ConfigError(
            "E_SCHEMA_MISSING",
            "✗ `chapter_words` 须含 min 与 max，在 `book.config.json`。请补全",
        )
    for ck in ("min", "max"):
        cv = cw[ck]
        if isinstance(cv, bool) or not isinstance(cv, int):
            raise ConfigError(
                "E_SCHEMA_RANGE",
                f"✗ `chapter_words.{ck}` 应为整数，现在是 {type(cv).__name__}（值 `{str(cv)[:20]}`），"
                f"在 `{path}`。请填字数（如 2500）",
            )
    if cw["min"] >= cw["max"]:
        raise ConfigError(
            "E_SCHEMA_RANGE",
            f"✗ `chapter_words.min`({cw['min']}) 须小于 max({cw['max']})。请改正",
        )
    if len(str(cfg["title"])) > 12:
        raise ConfigError(
            "E_SCHEMA_RANGE",
            "✗ `title` 超过 12 字，平台限制书名长度。请改短",
        )


def safe_join(root: str, *parts) -> str:
    """拼接路径并确保不越出 root（对应 E_PATH_ESCAPE）。

    P1-19：base 与结果都用 **realpath**——`abspath` 只做字符串规整，书目录里
    放一个指向 `/etc` 的符号链接（`novels/x/evil -> /etc`）就能让
    `abspath(root + "/novels/x/evil/passwd")` 看起来还在 root 里，实际写到 root 外。
    """
    base = os.path.realpath(root)
    p = os.path.realpath(os.path.join(base, *parts))
    if not (p == base or p.startswith(base + os.sep)):
        raise ConfigError(
            "E_PATH_ESCAPE",
            f"✗ 路径 `{os.path.abspath(p)}` 越出了工作根目录（可能是 `..`、绝对路径或指向外部的符号链接）。"
            f"请检查 config.path / 传入的路径",
        )
    return p
