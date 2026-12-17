"""基础工具：路径、字数、hash、原子写、时间。"""
import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone, timedelta

# 本机时区（P2-10）：写死 +08:00 会让不在东八区的机器产出「未来/过去」的时间戳。
# 用当前本机偏移的 tzinfo；now_iso() 的输出仍然是带偏移的 ISO 8601，形态不变。
TZ = datetime.now().astimezone().tzinfo


class NovelError(Exception):
    """所有可读错误的基类。统一带错误码与中文说明。"""

    code = "E_UNKNOWN"

    def __init__(self, code: str = None, msg: str = ""):
        if code:
            self.code = code
        self.msg = msg
        super().__init__(msg)


def now_iso() -> str:
    """ISO 8601 带时区，精确到秒。"""
    return datetime.now(TZ).isoformat(timespec="seconds")


def count_words(text: str, mode: str = "no_whitespace") -> int:
    """字数。默认去空白计字符数（中文场景下最接近平台口径）。

    whitespace 模式（P2-6）：**汉字逐字计 + 连续 ASCII 字母数字串计 1**。
    原来是 len(text.split())——中文没空格，整段算 1 个「词」，数字全错。
    """
    if mode == "no_whitespace":
        return len(re.sub(r"\s", "", text))
    cjk = len(re.findall(r"[\u3400-\u4dbf\u4e00-\u9fff]", text))
    words = len(re.findall(r"[A-Za-z0-9]+", text))
    return cjk + words


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


class EncodingError(Exception):
    def __init__(self, path, pos):
        self.code = "E_ENCODING"
        self.msg = (f"✗ 文件不是 UTF-8 编码（在字节 {pos} 处解码失败）：`{path}`。"
                    f"请另存为 UTF-8 后重试")
        super().__init__(self.msg)


def read_text(path: str) -> str:
    try:
        with open(path, "r", encoding="utf-8-sig") as f:
            # utf-8-sig 自动剥 BOM。若用 utf-8，BOM 会留在开头，
            # 导致 strip_md_title 认不出 `#`，标题被算进正文。
            return f.read()
    except UnicodeDecodeError as e:
        raise EncodingError(path, e.start)


def read_json(path: str, default=None):
    """读 JSON。`utf-8-sig` 顺手吃掉 BOM（P2-9）：Windows 记事本存的 BOM 会让
    json.load 直接报 Unexpected UTF-8 BOM，看着像文件坏了、其实内容好好的。"""
    if not os.path.exists(path):
        return default
    with open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def atomic_write(path: str, content: str) -> None:
    """原子写：同目录临时文件 → fsync → os.replace。

    不跨目录，避免跨文件系统的 replace 退化成复制。
    """
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, prefix=".tmp-", suffix=".swp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def atomic_write_json(path: str, obj) -> None:
    atomic_write(path, json.dumps(obj, ensure_ascii=False, indent=2) + "\n")


def strip_md_title(text: str) -> str:
    """去掉首行 markdown 标题，只留正文。"""
    lines = text.split("\n")
    if lines and lines[0].startswith("#"):
        return "\n".join(lines[1:]).lstrip("\n")
    return text


def parse_paragraphs(body: str):
    """段落：一个或多个换行分隔的连续文块；空行不产生空段。"""
    return [p.strip() for p in re.split(r"\n\s*\n|\n", body) if p.strip()]
