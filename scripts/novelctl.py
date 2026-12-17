#!/usr/bin/env python3
"""novelctl — 网文写作技能 CLI（M0）。

子命令：init / view / check / archive / doctor
"""
import argparse
import copy
import json
import os
import re
import sys
import time
import subprocess
import shutil

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib import checker, config, render, state  # noqa: E402
from lib.util import EncodingError  # noqa: E402
from lib.util import (  # noqa: E402
    atomic_write, atomic_write_json, count_words, now_iso, read_json,
    read_text, sha256_file, strip_md_title,
)

EXIT_OK, EXIT_WARN, EXIT_BLOCK, EXIT_ERR = 0, 1, 2, 3

# 退出码单点表（P0-4）：每个 E_ 码对应哪个退出码，只在这里说一次。
#
# 语义（`--help` 的 epilog 也写了）：0 成 · 1 提示 · 2 拦（判据没过，整改后可以继续）·
# 3 错（命令、参数、数据不对，不改就还是错）。
# 之前三处漂移都是「同一个码前后说法不一」：E_ALREADY_ARCHIVED 返 1（把用错命令说成提示）、
# complete 的 E_FORESHADOW_OPEN / E_DIRTY 返 3（把闸门性质的拦说成错）。
# 新加 E_ 码先在这里登记——tools/audit.py 的「检查码总数」会核这张表齐不齐。
EXIT_OF = {
    "E_ALREADY_ARCHIVED": EXIT_ERR,             # 重复归档：用错命令，加 --force 或改状态
    "E_BLOCKED": EXIT_BLOCK,                    # 机检有阻断项，拒绝归档
    "E_BOOK_ID_MISMATCH": EXIT_ERR,             # config 的 book_id 与目录名不符
    "E_CHAPTER_VOID": EXIT_ERR,                 # 对 void 章做不能做的事
    "E_CHECK_BLOCKED": EXIT_BLOCK,              # 导出前机检不过
    "E_DIRTY": EXIT_BLOCK,                      # 有脏章 / 有章未归档
    "E_EVIDENCE_NOT_FOUND": EXIT_ERR,           # 证据补丁指向不存在的条目
    "E_EVIDENCE_RANGE": EXIT_ERR,               # 证据补丁字段越界
    "E_FACTS_MISSING": EXIT_BLOCK,              # 有章事实没抽，不能完结
    "E_FORESHADOW_MERGED_INTO_DEAD": EXIT_BLOCK,
    "E_FORESHADOW_NO_REASON": EXIT_BLOCK,
    "E_FORESHADOW_OPEN": EXIT_BLOCK,            # 还有伏笔没收，不能完结
    "E_FORESHADOW_UNREADABLE": EXIT_ERR,
    "E_GATE_UNCONFIRMED": EXIT_BLOCK,
    "E_HARD_LOCKED": EXIT_ERR,
    "E_IO": EXIT_ERR,
    # 以下是 lib/ 里的码（state.py / config.py / util.py 抛的）：也登记在同一张表，
    # 一张表管全部 E_ 码，不然「lib 抛的码算几」又变成各处各说（B4 尾巴）。
    "E_CONFIG_BROKEN": EXIT_ERR,
    "E_ENCODING": EXIT_ERR,
    "E_LOCKED": EXIT_ERR,
    "E_LOCK_REQUIRED": EXIT_ERR,                # 没持写锁就写 manifest（程序错误）
    "E_MANIFEST_BROKEN": EXIT_ERR,
    "E_SCHEMA_TOO_NEW": EXIT_ERR,
    "E_UNKNOWN": EXIT_ERR,
    "E_NOT_FOUND": EXIT_ERR,
    "E_NOT_IN_BIBLE": EXIT_ERR,
    "E_NOT_SUPPORTED": EXIT_ERR,
    "E_NO_EVIDENCE": EXIT_ERR,
    "E_PATH_ESCAPE": EXIT_ERR,
    "E_PREV_INCOMPLETE": EXIT_BLOCK,
    "E_REVIEW_NOT_CONCLUDED": EXIT_BLOCK,
    "E_REVIEW_SHALLOW": EXIT_ERR,
    "E_SCHEMA_JSON": EXIT_ERR,
    "E_SCHEMA_MISSING": EXIT_ERR,
    "E_SCHEMA_RANGE": EXIT_ERR,
    "E_VERSION_GAP": EXIT_ERR,
    "E_VOLUME_HAS_CHAPTERS": EXIT_ERR,
}


def _exit_of(code):
    """查退出码表（P0-4）。没登记的码按 EXIT_ERR 走，并由 audit 的码表项报出来。"""
    return EXIT_OF.get(code, EXIT_ERR)



def _parse_words(spec):
    """`2500:3000` → {min,max}；不传用默认。"""
    if not spec:
        return {"min": 2500, "max": 3000}
    parts = str(spec).replace("-", ":").split(":")
    try:
        lo, hi = int(parts[0]), int(parts[1])
    except (IndexError, ValueError):
        raise config.ConfigError(
            "E_SCHEMA_RANGE",
            f"✗ `--words` 格式应为 `最少:最多`（如 2500:3000），收到 `{spec}`。请改正",
        )
    if lo >= hi or lo < 500:
        raise config.ConfigError(
            "E_SCHEMA_RANGE",
            f"✗ `--words` 区间不合理（{lo}:{hi}）。下限须 ≥500 且小于上限",
        )
    return {"min": lo, "max": hi}


def _validate_book_id(book_id) -> None:
    """init 前先验 book_id，确定它只是一段目录名、不含路径成分。

    存在的意义：目录是这里建的，`--book ../x` 若先 makedirs 再校验，工作区外
    就会留下一个空目录。所以「先判后建」，判不过连目录都不出现。
    """
    bid = str(book_id or "")
    seps = {"/", "\\", os.sep, os.altsep}
    if (not bid.strip()) or (".." in bid) or any(s and s in bid for s in seps):
        raise config.ConfigError(
            "E_PATH_ESCAPE",
            f"✗ book_id `{book_id}` 不能含路径分隔符（/ \\）或 `..`，也不能为空。"
            f"改成纯书名或拼音，如 `doudou`",
        )
    # 字符集也提前判：config.validate 那关同样会在建完目录后才拦（如带空格的名字），
    # 提前到 makedirs 之前，失败就不留空目录。规则与 config 完全一致，不另立标准。
    if not config.BOOK_ID_RE.fullmatch(bid):   # fullmatch：match 会放过 "abc\n"（P1-19）
        raise config.ConfigError(
            "E_SCHEMA_RANGE",
            "✗ `book_id` 含非法字符，只允许中英文、数字、下划线、连字符。请改名",
        )


# ---- 入参护栏（P1-19）----
NOTE_MAX = 500                     # --note 上限：备注是一句话，不是正文
INPUT_MAX_BYTES = 2 * 1024 * 1024  # --import / --evidence-patch 文件上限 2MB


def _confine_path(ctx, raw, label):
    """把用户给的路径解析成绝对路径，并要求落在 --root 里（P1-19）。越界抛 ConfigError。

    `--src` / `--import` / `--evidence-patch` 虽然只是读，但读 root 外的路径等于
    把整台机器当素材库（`--src /etc/hosts` 这种）。相对路径按当前目录解析（与以前
    一致），绝对路径原样；两边都 realpath 之后比，符号链接也绕不过去。
    """
    p = os.path.realpath(os.path.abspath(str(raw)))
    base = os.path.realpath(ctx.root)
    if not (p == base or p.startswith(base + os.sep)):
        raise config.ConfigError(
            "E_PATH_ESCAPE",
            f"✗ {label} 的路径 `{raw}` 落在工作区根 `{base}` 之外（解析后 `{p}`）。"
            f"请把文件放进工作区再用相对路径（如 `--src 草稿.md`）；工作区范围由 `--root` 决定",
        )
    return p


def _check_input_size(path, label):
    """输入文件大小上限（P1-19）。超了抛 ConfigError(E_SCHEMA_RANGE)。"""
    try:
        sz = os.path.getsize(path)
    except OSError:
        return
    if sz > INPUT_MAX_BYTES:
        raise config.ConfigError(
            "E_SCHEMA_RANGE",
            f"✗ {label} 文件太大（{sz} 字节 > {INPUT_MAX_BYTES}，约 2MB）。请把它拆小后再喂",
        )


def _bad_note(note, where):
    """--note 上限（P1-19）。合法返回空串，超长返回可读文案。"""
    if note is None:
        return ""
    n = len(str(note))
    if n > NOTE_MAX:
        return (f"✗ `--note` 太长（{n} 字 > {NOTE_MAX}）。{where}的备注是回查用的一句话，"
                f"不是正文；请压到 {NOTE_MAX} 字以内")
    return ""


def create_default_config(root, book_id, args):
    """init 时 config 不存在则按默认值生成，避免「先有鸡还是先有蛋」。

    顺序是**先算、再校验、最后才落盘**：cfg 先在内存里拼好并过一遍
    `config.validate`，校验不过就抛错，连 `novels/<book_id>` 空目录都不建（P1-3）。
    """
    words = _parse_words(getattr(args, "words", None))   # 先校验，避免留下空目录
    _validate_book_id(book_id)                           # 再验 book_id，同样为了不留空目录
    d = config.safe_join(root, "novels", book_id)        # 真正拼接时再兜一次越界
    cfg = {
        "book_id": book_id,
        "title": getattr(args, "title", None) or book_id,
        "status": "planning",
        "platform": getattr(args, "platform", None) or "tomato",
        "genre": getattr(args, "genre", None) or "都市",
        "target_audience": getattr(args, "audience", None) or "男频",
        "pov": getattr(args, "pov", None) or "third_limited",
        "chapter_words": words,
        "word_count_mode": "no_whitespace",
        "batch_size": int(getattr(args, "batch", None) or 10),
        "chapters_per_volume": int(getattr(args, "cpv", None) or 30),
        "target_words": int(getattr(args, "target", None) or 900000),
        "context_budget": {"input_chars_max": 6000, "prev_summaries": 3,
                           "bible_index_chars_max": 8000},
        # 审阅模式字段已删（P1-18）：没有任何代码读它，留着只是让人以为能调
        "gate_mode": "per_batch",
        "user_profile_enabled": True,
        "path": f"novels/{book_id}",
        "created_at": now_iso()[:10],
    }
    # 题材档：把该题材的等级阶梯、卷均章数、单章字数落到 config。
    # 不落的话，等级相关的三个检查码永远没数据可判，题材档等于摆设。
    prof = load_genre_profile(cfg["genre"])
    if prof:
        if prof.get("level_ladder"):
            cfg["level_ladder"] = prof["level_ladder"]
        if prof.get("level_aliases"):
            cfg["level_aliases"] = prof["level_aliases"]
        if prof.get("chapters_per_volume"):
            cfg["chapters_per_volume"] = prof["chapters_per_volume"]
        if prof.get("chapter_words"):
            cfg["chapter_words"] = prof["chapter_words"]
        cfg["genre_profile"] = {"title": prof.get("title"), "source": prof.get("source")}
    # 校验在 makedirs 之前：title 超长、字段越界这类错误在这里就拦下，磁盘上什么都不留。
    config.validate(cfg, f"novels/{book_id}/book.config.json")
    os.makedirs(d, exist_ok=True)
    atomic_write_json(os.path.join(d, "book.config.json"), cfg)
    return cfg


def load_genre_profile(genre):
    """从 references/genre-<genre>.md 取该题材的硬参数。

    取三样：等级阶梯（`## 三、` 下第一个代码块）、卷均章数、单章字数。
    取不到就返回空，不报错——generic 题材本来就没有阶梯。
    """
    if not genre:
        return {}
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    fp = os.path.join(root, "references", f"genre-{genre}.md")
    if not os.path.exists(fp):
        return {}
    try:
        t = open(fp, encoding="utf-8").read()
    except OSError:
        return {}
    out = {"source": f"references/genre-{genre}.md", "title": genre}

    # 等级阶梯：## 三、... 标题之后第一个 ``` 块
    m = re.search(r"^## 三、[^\n]*\n(.*?)(?=^## |\Z)", t, re.S | re.M)
    if m:
        seg = m.group(1)
        cb = re.search(r"```[a-z]*\n(.*?)```", seg, re.S)
        if cb:
            raw = cb.group(1)
            ladder = []
            for line in raw.split("\n"):
                line = line.strip()
                if not line:
                    continue
                # 一行可能是一个等级（带括号说明），也可能是多个等级用空格隔开。
                # 按「名字 + 可选括号」整体取，别把括号里的空格当分隔。
                parts = re.findall(r"[^\s（(]+(?:[（(][^）)]*[）)])?", line)
                for p2 in parts:
                    p2 = re.sub(r"[（(](?:level_index\s*)?\d+[）)]\s*$", "", p2).strip()
                    if p2:
                        ladder.append(p2)
            if len(ladder) >= 3:
                out["level_ladder"] = ladder
        # 别名表
        ali = re.findall(r"^\|\s*([^|]+?)\s*\|\s*([^|]+?)\s*\|", seg, re.M)
        pairs = {a.strip(): b.strip() for a, b in ali
                 if a.strip() and b.strip() and not a.startswith("-")
                 and "原写" not in a and "映射" not in b}
        if pairs:
            out["level_aliases"] = pairs

    # 卷均章数 / 单章字数：结构惯例表格
    m2 = re.search(r"卷均章数\s*\|\s*(\d+)\s*[–\-~]\s*(\d+)", t)
    if m2:
        out["chapters_per_volume"] = int(m2.group(1))   # 取区间下限，首卷建议值
    m3 = re.search(r"单章字数\s*\|\s*(\d+)\s*[–\-~]\s*(\d+)", t)
    if m3:
        out["chapter_words"] = {"min": int(m3.group(1)), "max": int(m3.group(2))}
    return out


class Ctx:
    def __init__(self, root, book_id, as_json):
        self.root = os.path.abspath(root)
        self.book_id = book_id
        self.json = as_json
        # 以 book_id 为准定位目录。config.path 只做一致性校验，不再劫持路径——
        # 否则复制出来的书会静默操作到原书（复制后 path 还指向旧目录）。
        self.book_dir = config.safe_join(self.root, os.path.join("novels", book_id))
        if not os.path.isdir(self.book_dir):
            raise config.ConfigError(
                "E_NOT_FOUND",
                f"✗ 找不到目录 `novels/{book_id}`。请确认 book_id，或先 init 建书",
            )
        self.cfg = config.load(self.root, book_id)
        declared = self.cfg.get("book_id")
        if declared and declared != book_id:
            raise config.ConfigError(
                "E_BOOK_ID_MISMATCH",
                f"✗ `novels/{book_id}/book.config.json` 里写的 book_id 是 `{declared}`，与目录名不符。"
                f"复制或改过名的话，请把 config 里的 book_id 和 path 一起改成 `{book_id}`",
            )

    def rel(self, *p):
        return os.path.join(self.book_dir, *p)


def emit(ctx, payload, human, code=EXIT_OK):
    """唯一输出口：`--json` 出 payload，否则出人读文本；返回退出码。

    P2-8：payload 带 error 却没有 msg 的，自动把 human 首行（截 200 字）补成 msg。
    程序读 --json 时拿到 {"error":"E_X"} 却看不到一句人话，只能再跑一遍非 --json——
    错误面不该分两套。
    """
    if isinstance(payload, dict) and payload.get("error") and not payload.get("msg"):
        payload["msg"] = str(human or "").strip().split("\n")[0][:200]
    if ctx.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(human)
    return code


# ---------------- init ----------------

def _init_refuse_broken(ctx, mp, why):
    """init 撞上读不了的 manifest：给可读出路，不覆盖、不 Traceback（P2-2 L-5）。"""
    rel = os.path.relpath(mp, ctx.book_dir)
    return emit(ctx, {"error": "E_MANIFEST_BROKEN", "path": mp},
                f"✗ manifest 读不了（{why}），文件可能写坏了：{rel}\n"
                f"  init --force 不会在坏文件上重建——旧记录还在里面，先留证据、留恢复的可能。\n"
                f"  修法：先把它挪走（mv {rel} {rel}.broken），再跑 `init --force`；\n"
                f"  或从 archives/manifest.force-*.json 复制回来（没有就跑 rebuild 从正文重新登记）",
                EXIT_ERR)


def cmd_init(args, ctx):
    created_dirs = state.ensure_dirs(ctx.book_dir)
    mp = state.manifest_path(ctx.book_dir)
    # init 也写 manifest（新建 / --force 重建）：与 archive/set 同级，取写锁（P0-6c）。
    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    try:
        try:
            old_m = read_json(mp) or {}
        except (OSError, ValueError) as e:
            return _init_refuse_broken(ctx, mp, type(e).__name__)
        if not isinstance(old_m, dict):
            return _init_refuse_broken(ctx, mp, f"顶层是 {type(old_m).__name__}，应为对象")
        if os.path.exists(mp):
            # 已存在时不静默覆盖：先备份，再让用户确认
            n_ch = len(old_m.get("chapters") or [])
            if not args.force:
                hint = (f"，其中 {n_ch} 章记录" if n_ch else "")
                return emit(ctx, {"status": "exists", "path": mp, "chapters": n_ch},
                            f"! manifest 已存在{hint}，未改动。\n"
                            f"  init 只用于建新书。要重建会清空所有章节记录——确认要重建请加 --force",
                            EXIT_WARN)
            # --force：先备份，再重建
            bak = ctx.rel("archives", f"manifest.force-{now_iso().replace(':', '')}.json")
            atomic_write_json(bak, old_m)
            if n_ch:
                print(f"! 已把旧 manifest（{n_ch} 章记录）备份到 "
                      f"{os.path.relpath(bak, ctx.book_dir)}", file=sys.stderr)

        m = state.new_manifest(ctx.book_id)
        # --force 只重建结构，不丢数据：章节、卷、批次从旧 manifest 继承
        if args.force and old_m:
            m["volumes"] = old_m.get("volumes") or []
            m["chapters"] = old_m.get("chapters") or []
            m["batches"] = old_m.get("batches") or []
            m["meta"] = old_m.get("meta") or m["meta"]

        # 从 outline/volumes.json 同步规划字段
        vols = read_json(ctx.rel("outline", "volumes.json"), []) or []
        have = {v.get("volume_no") for v in m["volumes"]}   # 继承来的卷不重复追加
        for v in vols:
            if v.get("volume_no") in have:
                continue
            m["volumes"].append({
                "volume_no": v.get("volume_no"),
                "title": v.get("title", ""),
                "status": v.get("status", "planning"),
                "chapter_from": v.get("chapter_from"),
                "chapter_to": v.get("chapter_to"),
                "chapter_count": 0,
                "vol_goal": v.get("vol_goal", ""),
                "opening_conflict": v.get("opening_conflict", ""),
                "end_state": v.get("end_state", {"protagonist_level": "", "strongest_enemy": ""}),
                "key_events": v.get("key_events", []),
                "review_done_at": None,
            })
        if vols:
            m["meta"]["current_volume"] = vols[0].get("volume_no", 1)

        state.save(ctx.book_dir, m)
    finally:
        state.release(tok)

    payload = {
        "status": "completed",
        "files": ["chapters/.manifest.json"],
        "dirs_created": created_dirs,
        "volumes": len(m["volumes"]),
        "chapters": 0,
    }
    human = (
        "已完成 · init\n"
        f"建目录 {len(created_dirs)} 个；manifest 已写，卷 {len(m['volumes'])} 个\n"
        f"书籍目录：{ctx.book_dir}\n"
        "下一步：view 看结构，或 check --chapter 1 验正文"
    )
    return emit(ctx, payload, human)


# ---------------- view ----------------

def _materialize(ctx) -> str:
    """把章节正文与 outline 同步进 manifest（view 与 archive 共用）。"""
    m = state.load(ctx.book_dir)
    chs = read_json(ctx.rel("outline", "chapters.json"), []) or []
    known = {c["chapter"]: c for c in m["chapters"]}
    changed = False
    for c in chs:
        num = c.get("chapter")
        fname = os.path.join("chapters", f"CN-{num:03d}.md")
        fpath = os.path.join(ctx.book_dir, fname)
        if not os.path.exists(fpath):
            continue
        meta = known.get(num)
        if meta and meta.get("status") in ("ok", "dirty") and not c.get("void"):
            continue
        body = strip_md_title(read_text(fpath))
        words = count_words(body, ctx.cfg.get("word_count_mode"))
        entry = {
            "chapter": num,
            "volume_no": c.get("volume_no", 1),
            "display_index": num,
            "title_snapshot": c.get("title", ""),
            "version": (meta or {}).get("version", 1),
            "status": "draft",
            "chapter_file": {"sha256": sha256_file(fpath), "size": os.path.getsize(fpath), "words": words},
            "summary": {"based_on": None, "sha256": None, "size": 0, "dirty": True, "events_ok": False},
            "facts": {"delta_ok": False, "state_refs_ok": False, "sha256": None},
            "refs": {"sha256": None, "size": 0},
            "review": {"rounds": 0, "passed": False, "degraded": False, "disputed": False},
            "hook_type": c.get("hook_type"),
            "debt_ids": [],
            "published_version": None,
            "revised_at": None,
            "rebuilt": False,
            "archived_at": None,
            "void": bool(c.get("void")),
        }
        m["chapters"].append(entry) if not meta else None
        if meta:
            meta.update({"chapter_file": entry["chapter_file"],
                         "title_snapshot": entry["title_snapshot"]})
        changed = True
    if changed:
        m["chapters"].sort(key=lambda x: x["chapter"])
        state.save(ctx.book_dir, m)
    return m


def cmd_view(args, ctx):
    """生成 bible/view.md。视作**写**命令（P0-6c）。

    `_materialize` 会把 outline 里新出现的章补进 manifest（state.save），还写
    bible/view.md——两样都改盘。以前取读锁：两个 view 能同时改 manifest，也能在
    archive 写 manifest 的中途插进去。现在统一取写锁。
    """
    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    try:
        m = _materialize(ctx)
        text = render.render(ctx.book_dir, ctx.cfg, m)
        atomic_write(ctx.rel("bible", "view.md"), text)
    finally:
        state.release(tok)
    return emit(ctx, {"status": "completed", "file": "bible/view.md"},
                text, EXIT_OK)


# ---------------- check ----------------

def _run_check(ctx, body, chapter=None):
    """跑检查。带上本章 hook_type 与前三章钩子，用于 I_HOOK_REPEAT。"""
    extra = {
        "sensitive": checker.load_sensitive(),
        "ai": checker.load_ai_patterns(),
        "pov": checker.load_pov_patterns(),
    }
    if chapter is not None:
        m = state.load(ctx.book_dir)
        prev = [c.get("hook_type") for c in m["chapters"]
                if c.get("status") in ("ok", "dirty") and c["chapter"] < chapter]
        prev.sort(key=lambda x: x is None)
        planned = {c["chapter"]: c for c in (read_json(ctx.rel("outline", "chapters.json"), []) or [])}
        extra["hook_type"] = (planned.get(chapter) or {}).get("hook_type")
        extra["prev_hooks"] = [p for p in prev if p]
        # 等级体系：只对有 level_ladder 的书生效（玄幻），从本章 delta 取声明过的等级
        if (ctx.cfg.get("level_ladder") or []):
            ladder = ctx.cfg["level_ladder"]
            alias = ctx.cfg.get("level_aliases") or {}
            name2i = {n: i for i, n in enumerate(ladder)}
            for a, tg in alias.items():
                if tg in name2i:
                    name2i[a] = name2i[tg]
            dlt = read_json(ctx.rel("facts", "delta", f"CN-{chapter:03d}.json"), {}) or {}
            declared = set()
            for ch2 in (dlt.get("changes") or []):
                if ch2.get("field") == "level":
                    to = str(ch2.get("to") or "")
                    if to in name2i:
                        declared.add(name2i[to])
            extra["level_declared"] = sorted(declared)

        # 合同兑现：给 checker 具体关键词，它才判得了
        pch = planned.get(chapter) or {}
        _idx = read_json(ctx.rel("bible", "index.json"), []) or []
        idx_names = []
        for e in _idx:
            v = e.get("name") if isinstance(e, dict) else str(e)
            if v:
                idx_names.append(v)
        extra["entity_names"] = idx_names

        def _keys(entry):
            """只取引号里的具体内容。

            不取实体名——「不得让贺兰硎打赢」是「不许发生某事」，
            不是「不许出现贺兰硎」。按名字判会把正常叙事全判成泄露。
            提不出关键词就不判，交给六视角用语义判断。
            """
            txt = str(entry)
            return list(dict.fromkeys(
                re.findall(r"[「“\"]([^」”\"]{2,12})[」”\"]", txt)))[:4]

        extra["contract_deliver"] = [(str(d), _keys(d)) for d in (pch.get("deliver") or [])]
        # forbid 不进 extra（P2-6）：脚本判 forbid 泄露必误报，那段死分支已从 checker 删掉；
        # forbid 清单仍由 check 的「合同核对清单」原样列出来，交六视角用语义判。
    verdict, items, words = checker.check_text(
        body, ctx.cfg, chapter, checker.load_banned(), extra)

    # 依赖 state / foreshadow 的一致性检查（没数据就跳过）
    if chapter is not None:
        try:
            items = list(items) + checker.check_state_consistency(body, chapter, ctx.book_dir)
            items = list(items) + checker.check_data_codes(body, chapter, ctx.book_dir, state.load(ctx.book_dir))
        except Exception as e:
            # 不静默：一致性检查没跑成，用户有权知道本次结果不完整
            items = list(items) + [checker.item(
                "W_CHECK_SKIPPED", "warn", "script", {"para": None},
                f"! 一致性检查没跑成（{type(e).__name__}: {e}），本次只跑了机检部分。"
                f"state/foreshadow 数据可能有问题，先跑 doctor",
            )]
        if any(i.get("severity") == "block" for i in items):
            verdict = "fail"

    return verdict, items, words


def cmd_check(args, ctx):
    if not getattr(args, "all", False) and getattr(args, "chapter", None) is not None \
            and args.chapter < 1:
        return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                    f"✗ 章号从 1 开始，收到 `{args.chapter}`。章号是正整数，不是索引", EXIT_ERR)
    tok = state.acquire(ctx.book_dir, "read", blocking=True)
    try:
        if getattr(args, "all", False):
            m = state.load(ctx.book_dir)
            nums = [c["chapter"] for c in m["chapters"]
                    if c.get("status") in ("ok", "dirty", "draft") and not c.get("void")]
            nums.sort()
            if args.limit:
                nums = nums[:args.limit]
            if not nums:
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            "✗ 没有可检查的章。请先 init 建目录、再写正文到 chapters/CN-<号>.md", EXIT_ERR)
            results, skipped = [], []
            # 跳过的章要报出来（P2-3）：以前只查 ok/dirty/draft，其余状态静默略过——
            # 「共查 8 章」看不出还有 2 章被漏掉了。列进 skipped 并写清原因，不阻断。
            for c in m["chapters"]:
                st = c.get("status")
                if _is_void(c) or st in ("ok", "dirty", "draft"):
                    continue
                skipped.append({"chapter": c["chapter"], "status": st,
                                "reason": f"status={st}（--all 只机检 ok/dirty/draft）"})
            for n in nums:
                fp = ctx.rel("chapters", f"CN-{n:03d}.md")
                if not os.path.exists(fp):
                    skipped.append({"chapter": n,
                                    "status": next((c.get("status") for c in m["chapters"]
                                                    if c["chapter"] == n), None),
                                    "reason": f"正文文件缺失（chapters/CN-{n:03d}.md）"})
                    continue
                b = strip_md_title(read_text(fp))
                v, its, w = _run_check(ctx, b, n)
                results.append({"chapter": n, "verdict": v, "words": w,
                                "blocks": sum(1 for i in its if i["severity"] == "block")})
            bad = [r for r in results if r["verdict"] == "fail"]
            lines = [f"{'不通过' if bad else '通过'} · 共查 {len(results)} 章，"
                     f"{len(bad)} 章有阻断项"]
            for r in results:
                mark = "✗" if r["verdict"] == "fail" else "✓"
                lines.append(f"  {mark} 第 {r['chapter']} 章  {r['words']} 字  "
                             f"{'阻断 ' + str(r['blocks']) if r['blocks'] else '无阻断'}")
            if skipped:
                lines.append(f"  ! 跳过 {len(skipped)} 章（未机检，不阻断）：")
                for s in skipped:
                    lines.append(f"      · 第 {s['chapter']} 章：{s['reason']}")
            return emit(ctx, {"verdict": "fail" if bad else "pass", "chapters": results,
                              "skipped": skipped},
                        "\n".join(lines), EXIT_BLOCK if bad else EXIT_OK)

        if args.src:
            path = _confine_path(ctx, args.src, "--src")
            if not os.path.exists(path):
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            f"✗ 找不到 {path}。请确认路径", EXIT_ERR)
            body = strip_md_title(read_text(path))
            chapter = None
        else:
            if args.chapter is None:
                return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                            "✗ 需要 --chapter N 或 --src FILE。请指定要检查的对象", EXIT_ERR)
            chapter = args.chapter
            fpath = ctx.rel("chapters", f"CN-{chapter:03d}.md")
            if not os.path.exists(fpath):
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            f"✗ 找不到第 {chapter} 章正文（{fpath}）。请确认章号", EXIT_ERR)
            body = strip_md_title(read_text(fpath))
        verdict, items, words = _run_check(ctx, body, chapter)

        # 章节状态异常时给出提示（不影响机检结果本身）
        chap_status = None
        if chapter is not None:
            try:
                mm = state.load(ctx.book_dir)
                cc = next((x for x in mm["chapters"] if x["chapter"] == chapter), None)
                chap_status = cc.get("status") if cc else None
            except state.StateError:
                chap_status = None
    finally:
        state.release(tok)

    # 合同核对清单：语义兑现无法机器判定（硬规则 53 禁关键词匹配），
    # 但必须强制摆出来，否则会像第 1 章那样漏掉 forbid。
    contract = None
    if chapter is not None:
        planned = {c["chapter"]: c for c in (read_json(ctx.rel("outline", "chapters.json"), []) or [])}
        pc = planned.get(chapter) or {}
        if pc.get("deliver") or pc.get("forbid"):
            contract = {"deliver": pc.get("deliver") or [], "forbid": pc.get("forbid") or []}

    payload = {
        "chapter": chapter,
        "by": "script",
        "verdict": verdict,
        "words": words,
        "items": items,
        "contract": contract,
    }

    def contract_block():
        if not contract:
            return []
        out = ["", "合同核对清单（机器判不了语义，必须逐条自己过）"]
        for d in contract["deliver"]:
            out.append(f"  [ ] deliver  必须兑现：{d}")
        for f in contract["forbid"]:
            out.append(f"  [ ] forbid   不得出现：{f}")
        return out

    if chap_status and chap_status not in ("ok", "draft", "dirty"):
        status_warn = [f"! 本章状态是 `{chap_status}`，不是正常写作态。"
                       f"检查结果仅供参考，先用 doctor 查原因"]
    else:
        status_warn = []

    if not items:
        human = f"通过 · 第 {chapter if chapter else args.src} 章 · {words} 字 · 0 项"
        return emit(ctx, payload, "\n".join([human] + status_warn + contract_block()), EXIT_OK)

    lines = [f"{'不通过' if verdict=='fail' else '通过（有提示）'} · "
             f"第 {chapter if chapter else '样例'} · {words} 字 · {len(items)} 项"]
    for it in items:
        lines.append(f"  [{it['severity']}] {it['code']}  {it['msg']}")
    lines.extend(status_warn)
    lines.extend(contract_block())
    code = EXIT_BLOCK if verdict == "fail" else EXIT_WARN
    return emit(ctx, payload, "\n".join(lines), code)


# ---------------- 闸门与硬锁（铁律的落地处） ----------------
#
# 三条设计口径，写在这里免得后来者再问一遍：
# 1. 闸门判据的校验发生在「确认」动作上（set --gate ... --confirm），
#    archive 只判「确认过没有」。唯一例外是硬锁——它的判据随每次 delta 内容变化，
#    必须在两个写点（archive、facts --merge）实时判。
# 2. 闸门判定只读 manifest / config / bible / outline，不持写锁；放在写锁之前，
#    避免持锁做无效工作。
# 3. 拦下来的也是「发生过的事」，硬锁拦截同样写日志（allowed=false），
#    便于回查哪条硬设定最常被撞。

HARD_FIELDS = ("level", "alive", "known", "relations")

GATE_NAMES = {"g0": "g0（选型）", "g1": "g1（设定）",
              "g2": "g2（大纲）", "g3": "g3（每批验收）"}

# 回退时连带清哪些键（契约 §3.6）。清完不影响已有章。
GATE_DOWNSTREAM = {"g0": ("g0", "g1", "g2", "g3"),
                   "g1": ("g1", "g2", "g3"),
                   "g2": ("g2", "g3"),
                   "g3": ("g3",)}

# 判据编号 → 人读说明。确认失败时逐条列出来，用户才知道该补什么。
CRITERIA_LABEL = {
    "G0-1": "config 的 genre / target_audience / platform 齐全且在枚举内",
    "G0-2": "genre_profile 有 title 与 source",
    "G0-3": "references/genre-<genre>.md 存在（题材档可读）",
    "G0-4": "level_ladder 是非空数组且至少 2 级",
    "G1-1": "bible/index.json 是非空数组",
    "G1-2": "index 每条都有 id / name / type / lock",
    "G1-3": "每条 lock=hard 的实体在 bible/detail.json 有记录",
    "G1-4": "lock 取值都在 hard / soft / free 里",
    "G2-1": "outline/volumes.json 有覆盖下一章的卷记录",
    "G2-2": "该卷 vol_goal / opening_conflict / end_state 三者非空",
    "G2-3": "该卷每个非 void 章都有 title 与 goal",
    "G2-4": "下一卷骨架存在（volume_no=本卷+1 且有 vol_goal）",
    "G2-5": "第 1 章 must_happen 至少 3 条",
    "G2-6": "foreshadow 有 thread_type=ultimate、planted_chapter=1 的条目",
    "G3-4": "from–to 区间全部章 status=ok、未 void、已结论审核通过（review.passed=true）",
}

# 六视角审核结论的六段标题（review6.md 里必须都在，否则算没审完）
REVIEW_SECTIONS = ("连续性", "人物", "节奏", "文风", "剧情逻辑", "读者视角")

# review.passed 是三态：None=未结论，True=结论 pass，False=结论 fail/degraded。
# legacy 只记账（doctor 的账），不进任何闸门判据：存量章迁移前 passed 本来就是 true，
# 把 legacy 写进判据会让同一份正文因数据状态不同给出不同结论。
def _passed(rec) -> bool:
    """严格同一性：只有 True 算通过；1、"true"、truthy 都不算。"""
    return isinstance(rec, dict) and rec.get("passed") is True


def _review_fresh(ctx, c):
    """审核结论是否还对得上「现在这版正文 / 现在这份 review6」（P1-9）。返回 (ok, 原因列表)。

    `review --conclude` 会把 review6.md 与正文文件的 sha256 写进 review.review6_sha /
    review.chapter_sha。之后这两份文件任一被改，结论就是给旧版本下的，不能算数。
    旧数据没有这两个字段 → 按通过（legacy 兼容，不追溯）。
    """
    rev = c.get("review") if isinstance(c.get("review"), dict) else {}
    n = _int_or(c.get("chapter"))
    flags = []
    want = rev.get("review6_sha")
    if want:
        r6 = ctx.rel("reviews", f"CN-{n:03d}.review6.md")
        cur = sha256_file(r6) if os.path.exists(r6) else ""
        if cur != want:
            flags.append("review6.md 改过")
    wantc = rev.get("chapter_sha")
    if wantc:
        fp = ctx.rel("chapters", f"CN-{n:03d}.md")
        if os.path.exists(fp):
            cur = sha256_file(fp)
        else:
            cur = (c.get("chapter_file") or {}).get("sha256") or ""
        if cur != wantc:
            flags.append("正文改过")
    return (not flags), flags


def _is_void(c) -> bool:
    """一章是否作废（void）。唯一判法：`void is True` 或 `status == "void"`。

    作废有双源（set --status void 同时写 status 与 void 两键），老数据可能只写了
    其中一个。所有读点都走这里，别再各写各的 `c.get("void")`（P1-2）。
    """
    if not isinstance(c, dict):
        return False
    return c.get("void") is True or c.get("status") == "void"


def _legacy(rec) -> bool:
    """缺键 / null / 0 一律不算 legacy。"""
    return isinstance(rec, dict) and rec.get("legacy") is True


def _nonempty(v) -> bool:
    """「有内容」的统一判法：字符串去空白、容器看是否空、其余看是否非 None。"""
    if isinstance(v, str):
        return bool(v.strip())
    if isinstance(v, (list, dict)):
        return bool(v)
    return v is not None


def _fmt_val(v, limit: int = 40) -> str:
    """报错里展示 from/to：容器压成一行 JSON，太长就截断。"""
    if v is None:
        return "—"
    s = json.dumps(v, ensure_ascii=False) if isinstance(v, (list, dict)) else str(v)
    return s if len(s) <= limit else s[:limit - 1] + "…"


def _bible_index_list(ctx):
    """读 bible/index.json → (条目数组, 错误说明)。文件不存在算空，读坏了要报。"""
    p = ctx.rel("bible", "index.json")
    if not os.path.exists(p):
        return [], ""
    try:
        idx = read_json(p, [])
    except (OSError, ValueError) as e:
        return [], f"{type(e).__name__}: {e}"
    if not isinstance(idx, list):
        return [], f"顶层应是数组，现在是 {type(idx).__name__}"
    return idx, ""


def _bible_index_map(ctx):
    """bible/index.json → ({id: 条目}, 错误说明)。"""
    idx, err = _bible_index_list(ctx)
    if err:
        return {}, err
    out = {}
    for e in idx:
        if isinstance(e, dict) and e.get("id") is not None:
            out[str(e["id"])] = e
    return out, err


def _detail_map(ctx):
    """bible/detail.json → ({id: 记录}, 错误说明)。结构是 {"entities": [...]}。"""
    p = ctx.rel("bible", "detail.json")
    if not os.path.exists(p):
        return {}, ""
    try:
        d = read_json(p, {})
    except (OSError, ValueError) as e:
        return {}, f"{type(e).__name__}: {e}"
    ents = d.get("entities") if isinstance(d, dict) else d
    if not isinstance(ents, list):
        return {}, f"实体清单应是数组，现在是 {type(ents).__name__}"
    out = {}
    for e in ents:
        if isinstance(e, dict) and e.get("id") is not None:
            out[str(e["id"])] = e
    return out, ""


def _hard_entities(ctx):
    """lock=hard 的实体集合。返回 (set, 错误说明)。

    真源是 bible/index.json（detail 里存在 lock 为 null 的残缺条目，以它为真源
    会让这些条目变成「锁级未知」而无法判定）。读不到就返回错误说明，调用方
    必须据此拒绝写入——不能当成「没有硬设定」静默放行。
    """
    idx, err = _bible_index_map(ctx)
    if err:
        return set(), err
    return {i for i, e in idx.items() if e.get("lock") == "hard"}, ""


def _hard_locked_msg(hits) -> str:
    """硬锁拦截文案。第一行逐字沿用规格，后面逐条列命中（最多 10 条）。"""
    first = hits[0]
    lines = [f"✗ 实体 {first['entity']} 是 lock=hard 设定，改动须你确认。"
             f"请先确认这次改动是修正还是推翻原设定"]
    lines.append(f"  命中 {len(hits)} 条：")
    for h in hits[:10]:
        tail = f"  ｜{h['why']}" if h.get("why") else ""
        lines.append(f"  第{h.get('chapter')}章 {h['entity']}.{h['field']}："
                     f"{_fmt_val(h.get('from'))} → {_fmt_val(h.get('to'))}{tail}")
    if len(hits) > 10:
        lines.append(f"  另有 {len(hits) - 10} 条")
    lines.append("  确认改法（逐条列举，不许通配）：")
    lines.append("    --confirm-hard ENTITY.field --confirm-reason \"修正 / 推翻原设定\"")
    return "\n".join(lines)


def _state_snapshot(ctx):
    """facts/state.json → (entities 映射, deltas 行, 错误说明)。

    只取硬锁判定要用的两样：实体当前值、已经合并过的行。读坏了返回空 + 说明，
    调用方按「取不到当前值」处理（退回逐条判定，保守），不在这里抛——state 的
    可用性由 state.load 在别处把关，硬锁不该越权改变它的处置。
    """
    p = ctx.rel("facts", "state.json")
    if not os.path.exists(p):
        return {}, [], ""
    try:
        st = read_json(p, {})
    except (OSError, ValueError) as e:
        return {}, [], f"{type(e).__name__}: {e}"
    if not isinstance(st, dict):
        return {}, [], f"顶层应是对象，现在是 {type(st).__name__}"
    ents = st.get("entities")
    dlt = st.get("deltas")
    return (ents if isinstance(ents, dict) else {},
            dlt if isinstance(dlt, list) else [],
            "")


def _current_value(state_ents, detail, ent, fld):
    """取实体某字段的「当前值」。返回 (是否有值, 值)。

    顺序固定：facts/state.json 的已合并值 → bible/detail.json 的设定值。state 是
    「故事走到哪」的真源，detail 是「设定怎么写」，state 有就以它为准。
    两处都没有 → 取不到：调用方不许把它当成「没变」放行，要落到第二层逐条判。
    """
    se = state_ents.get(ent)
    if isinstance(se, dict) and fld in se:
        return True, se.get(fld)
    de = detail.get(ent)
    if isinstance(de, dict) and fld in de:
        return True, de.get(fld)
    return False, None


def _known_set(v):
    """known 的集合形态：条目转字符串、去首尾空格。元素顺序与重复不算信息。"""
    return {str(x).strip() for x in v}


def _same_value(a, b):
    """标量等价。布尔与数字不互认——alive 是「死没死」，True 不该等于 1。"""
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    return a == b


def _value_equiv(fld, a, b):
    """两个字段值算不算「同一个值」。

    known 比集合（条目去首尾空格、不看顺序）：同一批条目重复归档不该判成变更。
    relations 比键值（字典相等）：键少一个、值改一个字都算变。
    其余标量按值比。类型对不上一律「不相等」——宁可多判一条，不可漏放。
    """
    if fld == "known":
        if not isinstance(a, list) or not isinstance(b, list):
            return False
        return _known_set(a) == _known_set(b)
    if fld == "relations":
        if not isinstance(a, dict) or not isinstance(b, dict):
            return False
        return a == b
    return _same_value(a, b)


def _type_problem(fld, frm, to):
    """字段值的类型是否符合语义。返回说明串，没问题返回空串。

    known 必须是数组、relations 必须是映射。类型写错不是「要不要确认」的问题，
    是 delta 本身坏了——报 E_SCHEMA_RANGE 让用户改 delta，补确认也没用。
    """
    want = {"known": (list, "数组"), "relations": (dict, "映射")}.get(fld)
    if not want:
        return ""
    typ, label = want
    if frm is not None and not isinstance(frm, typ):
        return f"`from` 应为{label}，现在是 {type(frm).__name__}"
    if not isinstance(to, typ):
        return f"`to` 应为{label}，现在是 {type(to).__name__}"
    return ""


def _append_only(fld, frm, to):
    """第二层判据：只判**尚未生效**的变更。返回 (是否放行, 拦截理由)。

    known / relations 是追加型字段——一本书里主角每章都涨「知道的事」，把它当
    「改设定」逐章要人确认，等于每章一道人工关卡，工具就没法用了。判据只有一条：
    旧的东西原样留着吗。留着 = 只是新知道了几件事，放行；少一条/改一个字 = 改设定。

    alive / level 是状态型——一改就是设定变了（人物死了、等级掉了），没有「顺手
    改」这回事，除非第一层已经判过它已生效，否则一律要确认。
    """
    if fld == "known":
        if not frm:
            return True, ""
        lost = _known_set(frm) - _known_set(to)
        if not lost:
            return True, ""
        return False, (f"改动/删掉了 {len(lost)} 条已有条目"
                       f"（如 {sorted(lost)[0][:20]}…）")
    if fld == "relations":
        if not frm:
            return True, ""
        changed = [k for k, v in frm.items()
                   if k not in to or not _same_value(v, to.get(k))]
        if not changed:
            return True, ""
        return False, f"改了/删了 {len(changed)} 个已有关系：{'、'.join(sorted(changed)[:3])}"
    return False, f"{fld} 是状态型字段，任何变化都要确认"


def _already_merged(merged_rows, chapter, ent, fld, to):
    """这一条是否已作为「同章同实体同字段同 to」合并进 state。

    重归档旧章时，那条事实当时已经进过 state，再问一遍毫无信息量；口径与
    _pending_changes 的「已合并」一致（那边只用它排除，这里用它跳过）。
    """
    for x in (merged_rows or []):
        if not isinstance(x, dict):
            continue
        if x.get("chapter") != chapter or x.get("entity_id") != ent:
            continue
        if x.get("field") != fld:
            continue
        if _value_equiv(fld, x.get("to"), to):
            return True
    return False


def _hard_type_msg(hits) -> str:
    """硬设定字段类型错的文案。逐条列出，最多 10 条。"""
    lines = ["✗ 硬设定字段类型不对，本次拒绝写入："]
    for h in hits[:10]:
        lines.append(f"  第{h.get('chapter')}章 {h['entity']}.{h['field']}：{h.get('type_error')}")
    if len(hits) > 10:
        lines.append(f"  另有 {len(hits) - 10} 条")
    lines.append("  这是 delta 写法错了（known 写数组、relations 写对象），"
                 "补 --confirm-hard 也过不去，先改 delta")
    return "\n".join(lines)


def _check_hard_lock(ctx, changes, confirms, reason):
    """判定 lock=hard 改动是否有凭据。返回 (hits, err_code, msg)。

    判据两层，archive 与 facts --merge 共用这一处（不许各写一份）：
    第一层「已生效的不再判」——当前值已经等于 to（或已作为同一条合并过）就是
    已经发生的事，跳过、不进命中、不记日志。第二层「只判尚未生效的」按字段语义
    分开：known / relations 追加型（旧条目原样留着即放行），alive / level 状态型
    （任何变化都要确认）。类型写错单独报 E_SCHEMA_RANGE。

    hits 里每条带 allowed 标记，调用方据此写 logs/hard_lock.jsonl（拦截与显式
    确认的放行都写；追加型自动放行不写，否则每章一行噪声）。
    err_code 为 None 表示全部命中都有凭据；否则是拦下来的错误码。
    """
    hard, herr = _hard_entities(ctx)
    if herr:
        return [], "E_IO", (f"✗ 读不了 bible/index.json（{herr}），无法判定 lock=hard 设定，"
                            f"本次拒绝写入。请先修好这个文件（多半是 JSON 写坏了，"
                            f"`view` 能看到它在哪）")
    detail, derr = _detail_map(ctx)
    if derr:
        return [], "E_IO", (f"✗ 读不了 bible/detail.json（{derr}），无法判断硬设定字段是否存在，"
                            f"本次拒绝写入。请先修好这个文件")

    confirms = [str(c).strip() for c in (confirms or [])]
    reason = str(reason or "").strip()
    if confirms and not reason:
        return [], "E_SCHEMA_MISSING", (
            "✗ 给了 --confirm-hard 但没给 --confirm-reason，理由不能空。\n"
            "  放行硬设定必须写清是「修正」还是「推翻原设定」，回查时才知道当时为什么放行\n"
            "  例如：--confirm-reason \"修正笔误：本卷等级应为开脉三层\"")
    # 凭据本身先校验：格式、实体、字段。写错凭据比不写更危险——它看起来像确认过了。
    idx, ierr = _bible_index_map(ctx)
    if ierr:
        return [], "E_IO", (f"✗ 读不了 bible/index.json（{ierr}），无法核对 --confirm-hard，"
                            f"本次拒绝写入。请先修好这个文件")
    for c in confirms:
        ent, _, fld = c.partition(".")
        if not ent or not fld:
            return [], "E_SCHEMA_RANGE", (
                f"✗ `--confirm-hard {c}` 格式不对，应为 `ENTITY.field`（如 CHAR-001.level）。"
                f"请改正")
        if fld == "*" or c.lower() == "all":
            return [], "E_SCHEMA_RANGE", (
                "✗ 不许用 `ENTITY.*` 或 `all` 通配放行——通配等于放弃逐条确认。"
                "请一条一条列出来，每条的改法都看一眼")
        if ent not in idx:
            cand = "、".join(sorted(hard)[:6]) or "（这本书没有 lock=hard 实体）"
            return [], "E_SCHEMA_RANGE", (
                f"✗ bible 里没有实体 `{ent}`，`--confirm-hard {c}` 无处可落。\n"
                f"  现有 lock=hard 实体：{cand}\n"
                f"  请从这里面挑，写法 `ENTITY.field`（字段限 {'/'.join(HARD_FIELDS)}）")
        if ent not in hard:
            return [], "E_SCHEMA_RANGE", (
                f"✗ 实体 `{ent}` 不是 lock=hard（现在是 `{idx[ent].get('lock')}`），不需要确认。\n"
                f"  无需 --confirm-hard 直接写入即可；要改成 hard 请先改 bible/index.json 的 lock")
        avail = [f for f in HARD_FIELDS if f in (detail.get(ent) or {})]
        if fld not in HARD_FIELDS:
            return [], "E_SCHEMA_RANGE", (
                f"✗ 字段 `{fld}` 不在硬锁范围（只有 {'/'.join(HARD_FIELDS)} 四个）。"
                f"`{ent}` 里可选：{('、'.join(avail) or '无')}")
        if fld not in avail:
            return [], "E_SCHEMA_RANGE", (
                f"✗ 实体 `{ent}` 的 bible/detail.json 里没有 `{fld}` 字段，补不上确认。\n"
                f"  该实体实际可确认的字段：{('、'.join(avail) or '无')}。"
                f"写这个字段属数据错误，请改 delta 或先补 detail.json")

    keys = set(confirms)
    state_ents, merged_rows, _st_err = _state_snapshot(ctx)
    hits = []
    for ch in (changes or []):
        if not isinstance(ch, dict):
            continue
        ent = ch.get("entity")
        fld = ch.get("field")
        if ent not in hard or fld not in HARD_FIELDS:
            continue
        # 字段在该实体 detail 里不存在 → 不触发硬锁，交给 _validate_delta 按越界拒
        if fld not in (detail.get(ent) or {}):
            continue
        chap = ch.get("chapter") or 0
        frm, to = ch.get("from"), ch.get("to")
        confirmed = f"{ent}.{fld}" in keys

        # 第一层：已生效的变更不再判。
        have_cur, cur = _current_value(state_ents, detail, ent, fld)
        if have_cur and _value_equiv(fld, to, cur):
            continue
        # 已作为同一条合并过（同章同实体同字段、to 相同）也是已生效：重归档旧章
        # 不该把当时进过 state 的事实再问一遍。
        if _already_merged(merged_rows, chap, ent, fld, to):
            continue

        # 类型错是 delta 坏了，单独归类，不混进硬锁命中。
        tp = _type_problem(fld, frm, to)
        if tp:
            hits.append({"chapter": chap, "entity": ent, "field": fld,
                         "from": frm, "to": to, "allowed": False, "type_error": tp})
            continue

        # 第二层：只判尚未生效的，按字段语义分。
        append_ok, why = _append_only(fld, frm, to)
        if append_ok and not confirmed:
            continue   # 追加型自动放行，不记日志
        hits.append({"chapter": chap, "entity": ent, "field": fld,
                     "from": frm, "to": to, "allowed": confirmed,
                     "why": why})

    bad_type = [h for h in hits if h.get("type_error")]
    if bad_type:
        return hits, "E_SCHEMA_RANGE", _hard_type_msg(bad_type)
    missing = [h for h in hits if not h["allowed"]]
    if missing:
        return hits, "E_HARD_LOCKED", _hard_locked_msg(missing)
    return hits, None, ""


def _append_log(ctx, name, obj):
    """写 logs/<name>（append-only jsonl）。成功返回空串，失败返回说明。

    日志写失败不在这里吞掉：调用方按「主结果照旧、输出里报警」降级。
    """
    try:
        state.append_jsonl(ctx.book_dir, os.path.join("logs", name), obj)
        return ""
    except (OSError, TypeError, ValueError) as e:
        return f"{type(e).__name__}: {e}"


def _hard_hit_logs(ctx, hits, reason, cmd):
    """把硬锁命中逐条写进 logs/hard_lock.jsonl。返回失败说明列表。
    字段严格按契约 §2.4，一个不多一个不少。
    """
    errs = []
    at = now_iso()
    for h in (hits or []):
        e = _append_log(ctx, "hard_lock.jsonl", {
            "at": at,
            "chapter": h.get("chapter") or 0,
            "entity": h["entity"],
            "field": h["field"],
            "from": h.get("from"),
            "to": h.get("to"),
            "reason": str(reason or ""),
            "cmd": cmd,
            "allowed": bool(h.get("allowed")),
            "book_id": ctx.book_id,
        })
        if e:
            errs.append(e)
    return errs


def _mark_confirmed_files(ctx, allowed_keys, reason, only_chapter=None):
    """把本次放行的硬设定变更在 delta 上留快照（confirmed / confirmed_at / confirmed_reason）。

    判定不读这三个字段——它们只是「谁在什么时候放行过」的回查凭据。
    """
    if not allowed_keys:
        return []
    ddir = ctx.rel("facts", "delta")
    if not os.path.isdir(ddir):
        return []
    errs, at_txt = [], now_iso()
    for f in sorted(os.listdir(ddir)):
        if not re.fullmatch(r"CN-\d{3}\.json", f):
            continue
        n = int(f[3:6])
        if only_chapter is not None and n != only_chapter:
            continue
        p = os.path.join(ddir, f)
        try:
            d = read_json(p, None)
        except (OSError, ValueError) as e:
            errs.append(f"{f}: {type(e).__name__}")
            continue
        if not isinstance(d, dict):
            continue
        touched = False
        for c in (d.get("changes") or []):
            if not isinstance(c, dict):
                continue
            if f"{c.get('entity')}.{c.get('field')}" in allowed_keys:
                c["confirmed"] = True
                c["confirmed_at"] = at_txt
                c["confirmed_reason"] = str(reason or "")
                touched = True
        if touched:
            try:
                atomic_write_json(p, d)
            except OSError as e:
                errs.append(f"{f}: {type(e).__name__}")
    return errs


def _pending_changes(ctx, only_chapter=None):
    """扫 facts/delta/CN-*.json 里**真正待合并**的 changes[]，每条补 chapter。
    返回 (列表, 错误说明)。

    「待合并」= 还没进 state.deltas 的行。已经合并过的行再扫一遍没有意义，而且
    会出事：四本存量书里那 39/11/14/21 条历史硬改早已合并完，把历史行也算进来
    等于要求用户为一次零写入的合并补 39 个确认——工具直接不可用，而安全性一点没多。
    _merge_deltas 跳过已合并行的判据也是 (chapter, entity, field)，这里用同一套，
    两边口径一致。新导入的行一条不少，后门（先 --import 再 --merge）照样堵着。

    merge 侧必须前置全扫：_merge_deltas 是边循环边写盘（timeline / foreshadow /
    canon / state），后置判定等于「已经写进去了才说不许」。
    """
    ddir = ctx.rel("facts", "delta")
    if not os.path.isdir(ddir):
        return [], ""
    applied = set()
    try:
        st = read_json(ctx.rel("facts", "state.json"), {}) or {}
        for x in (st.get("deltas") or []):
            if isinstance(x, dict):
                applied.add((x.get("chapter"), x.get("entity_id"), x.get("field")))
    except (OSError, ValueError):
        # state 读不了时宁可把全部行当待合并（保守：多拦不漏）
        applied = set()
    out, errs = [], []
    for f in sorted(os.listdir(ddir)):
        if not re.fullmatch(r"CN-\d{3}\.json", f):
            continue
        n = int(f[3:6])
        if only_chapter is not None and n != only_chapter:
            continue
        try:
            d = read_json(os.path.join(ddir, f), {})
        except (OSError, ValueError) as e:
            errs.append(f"{f}: {type(e).__name__}")
            continue
        if not isinstance(d, dict):
            continue
        for c in (d.get("changes") or []):
            if not isinstance(c, dict):
                continue
            if (n, c.get("entity"), c.get("field")) in applied:
                continue
            cc = dict(c)
            cc.setdefault("chapter", n)
            out.append(cc)
    return out, ("；".join(errs) if errs else "")


# ---------------- 结论证据（evidence） ----------------
#
# 依据：网文写作技能证据与版本契约 V1.0 第 2 节。
# 结论条目（resolved_foreshadow / revealed_canon）的 evidence 与 changes[].evidence
# 同名不同构：后者是「这条字段变更在第几段」的自由文本定位，前者是可机检的引文。
# 两者不得合一，也不得因同名复用校验。

EVIDENCE_QUOTE_MIN = 10   # quote.strip() 的字符数下限（EV-2）
EVIDENCE_QUOTE_MAX = 30   # 上限
EVIDENCE_NOTE_MAX = 60    # evidence_note 上限（契约 2.6）
EVIDENCE_KINDS = ("foreshadow", "canon")
EVIDENCE_LEDGER = {"foreshadow": "foreshadow.json", "canon": "canon.json"}


def _ev_id(x):
    """结论条目的 ID：对象写法取 id，存量裸串原样。取不到返回 None。"""
    if isinstance(x, str):
        return x
    if isinstance(x, dict):
        v = x.get("id")
        if isinstance(v, str) and v.strip():
            return v
    return None


def _norm_conclusion_items(d):
    """把 resolved_foreshadow / revealed_canon 归一化成 {id, evidence, evidence_note}。

    三种写法（契约 2.2）：裸串 = 无证据；对象带 evidence；对象 evidence:null + note。
    **只改内存、不回写 delta 文件**：delta 是模型产出、归档那一版的输入凭据，import 时
    静默改写会让「当时的 delta 长什么样」消失；归一化结果随 merge 落到台账即可。
    认不出的形态（数字 / 数组 / 无 id 的对象）留原样，交给 _evidence_item_problems 拒。
    """
    if not isinstance(d, dict):
        return d
    for key in ("resolved_foreshadow", "revealed_canon"):
        raw = d.get(key)
        if not isinstance(raw, list):
            continue
        out = []
        for x in raw:
            if isinstance(x, str):
                out.append({"id": x, "evidence": None, "evidence_note": None})
            elif isinstance(x, dict) and _ev_id(x):
                y = dict(x)
                y.setdefault("evidence", None)
                y.setdefault("evidence_note", None)
                out.append(y)
            else:
                out.append(x)
        d[key] = out
    return d


def _chapter_text(ctx, chapter):
    """取某章正文（去首行 markdown 标题）。返回 (正文, 错误说明)。"""
    fp = ctx.rel("chapters", f"CN-{chapter:03d}.md")
    if not os.path.exists(fp):
        return None, f"chapters/CN-{chapter:03d}.md 不存在"
    try:
        return strip_md_title(read_text(fp)), ""
    except EncodingError as e:
        return None, e.msg
    except OSError as e:
        return None, f"{type(e).__name__}: {e.strerror or e}"


def _evidence_bodies(ctx, chapter):
    """引文可搜索的正文：本章正文 +（改过稿时）该版本的冷备。返回 (正文列表, 错误说明)。

    merge 常在本章改稿之后才跑（set --chapter N --status dirty → 改稿 → facts --merge），
    此时 chapters/CN-NNN.md 已是新稿，而 delta 描述的是归档那一版。本章 version>1 或
    正文 sha 与 manifest 不符时必须并搜 archives/cold/CN-NNN.v{version}.md，否则
    「引文出自已归档版本」的合法 delta 会被误拒。
    """
    cur, err = _chapter_text(ctx, chapter)
    if cur is None:
        return [], err or f"第 {chapter} 章正文读不了"
    bodies = [cur]
    fp = ctx.rel("chapters", f"CN-{chapter:03d}.md")
    try:
        m = state.load(ctx.book_dir)
    except (state.StateError, OSError, ValueError):
        # manifest 读不了时只搜现稿：宁严不宽，仍给出可操作的拒绝理由
        return bodies, ""
    rec = next((c for c in (m.get("chapters") or [])
                if isinstance(c, dict) and c.get("chapter") == chapter), None) or {}
    ver = rec.get("version") or 1
    want = (rec.get("chapter_file") or {}).get("sha256")
    try:
        dirty = bool(want) and sha256_file(fp) != want
    except OSError:
        dirty = False
    if isinstance(ver, int) and not isinstance(ver, bool) and (ver > 1 or dirty):
        cp = ctx.rel("archives", "cold", f"CN-{chapter:03d}.v{ver}.md")
        if os.path.exists(cp):
            try:
                bodies.append(strip_md_title(read_text(cp)))
            except (OSError, EncodingError):
                pass   # 冷备读不了就当没有，不影响现稿判定
    return bodies, ""


def _evidence_item_problems(ctx, entry, kind, max_chapter, tag):
    """单条结论证据的校验：EV-1 / EV-2 / EV-3 / EV-4 + evidence_note（契约 2.3 / 2.6）。

    返回问题列表，每项 {"code", "detail", "id"}。「没有证据」（裸串 / evidence:null）
    **不算结构问题**——它是新结论还是存量已生效，要对着台账才知道，由调用方判
    （import 放行、merge 拒成 E_NO_EVIDENCE）。
    """
    probs = []

    def bad(code, detail):
        probs.append({"code": code, "detail": detail, "id": _ev_id(entry) or "?"})

    if not isinstance(entry, dict):
        if isinstance(entry, str):
            return probs        # 存量裸串写法：合法，只是没证据（由调用方判）
        bad("E_EVIDENCE_RANGE",
            f"{tag} 的写法不认识（{type(entry).__name__}）：结论条目要么写字符串 ID，"
            f"要么写 {{\"id\": \"FS-010\", \"evidence\": {{\"chapter\": N, \"quote\": \"…\"}}}}")
        return probs
    eid = _ev_id(entry)
    if not eid:
        bad("E_EVIDENCE_RANGE", f"{tag} 缺 `id`（应是字符串，如 \"FS-010\"）")
        return probs
    ev = entry.get("evidence")
    note = entry.get("evidence_note")
    if ev is None:
        if note is None:
            return probs        # 无证据：交给调用方按台账判 E_NO_EVIDENCE
        if not isinstance(note, str) or not note.strip():
            bad("E_EVIDENCE_RANGE",
                f"{eid} 的 `evidence_note` 是空的。拿不到原句就写一句为什么（≤{EVIDENCE_NOTE_MAX} 字，"
                f"如「旧 delta 的正文已改过一稿」）")
        elif "\n" in note.strip() or len(note.strip()) > EVIDENCE_NOTE_MAX:
            bad("E_EVIDENCE_RANGE",
                f"{eid} 的 `evidence_note` 含换行或超过 {EVIDENCE_NOTE_MAX} 字"
                f"（现有 {len(note.strip())} 字）。写成一句不分行的理由")
        return probs
    # EV-1：必须是恰含 chapter 与 quote 两键的对象
    if not isinstance(ev, dict):
        bad("E_EVIDENCE_RANGE",
            f"{eid} 的 `evidence` 应是 {{\"chapter\": N, \"quote\": \"…\"}} 对象或 null，"
            f"现在是 {type(ev).__name__}")
        return probs
    keys = set(ev.keys())
    if keys != {"chapter", "quote"}:
        extra = sorted(keys - {"chapter", "quote"})
        lost = sorted({"chapter", "quote"} - keys)
        bad("E_EVIDENCE_RANGE",
            f"{eid} 的 `evidence` 必须恰含 chapter 与 quote 两个键"
            + (f"，多出 {extra}" if extra else "")
            + (f"，缺 {lost}" if lost else ""))
        return probs
    ch, quote = ev.get("chapter"), ev.get("quote")
    if isinstance(ch, bool) or not isinstance(ch, int):
        bad("E_EVIDENCE_RANGE",
            f"{eid} 的 `evidence.chapter` 应是整数章号（第几章），现在是 `{ch}`")
        return probs
    if not isinstance(quote, str):
        bad("E_EVIDENCE_RANGE", f"{eid} 的 `evidence.quote` 应是字符串（正文原句）")
        return probs
    # EV-2：长度 10–30（去首尾空白）
    q = quote.strip()
    # EV-2b：不许跨段。带换行的片段在终端与报告里会被截成两行，回查时反而定位不到；
    # 而且跨段说明它本来就不是一个「原句」。放在长度之前判，报错才说得清是哪种不合法。
    if "\n" in q or "\r" in q:
        bad("E_EVIDENCE_RANGE",
            f"{eid} 的引文含换行：「{q.splitlines()[0][:20]}…」。"
            f"引文不能跨段：抄正文里连续的一句，不要带换行")
        return probs
    if not (EVIDENCE_QUOTE_MIN <= len(q) <= EVIDENCE_QUOTE_MAX):
        bad("E_EVIDENCE_RANGE",
            f"{eid} 的引文 {len(q)} 字，不在 {EVIDENCE_QUOTE_MIN}–{EVIDENCE_QUOTE_MAX} 之内："
            f"「{q[:20]}」。要摘正文里连续的一段，别缩成关键词，也别抄整段")
        return probs
    # EV-3：章号区间合法且该章文件存在（允许引更早章，不许引未来章）
    if not (1 <= ch <= max_chapter):
        bad("E_EVIDENCE_RANGE",
            f"{eid} 的 `evidence.chapter={ch}` 越界（合法区间 1..{max_chapter}）："
            f"只能引本章或更早的章，不许引还没写的章")
        return probs
    bodies, berr = _evidence_bodies(ctx, ch)
    if not bodies:
        bad("E_EVIDENCE_RANGE",
            f"{eid} 的 `evidence.chapter={ch}` 找不到正文：{berr}。"
            f"引文只能摘自 chapters/CN-NNN.md")
        return probs
    # EV-4：逐字 find()。不做模糊、不做关键词——「差不多对」的句子回查时仍然找不到，
    # 等于证据失效（规格 V3.9.md:576-578 明确禁止关键词匹配替代判据）。
    if not any(q in b for b in bodies):
        bad("E_EVIDENCE_NOT_FOUND",
            f"第 {ch} 章的引文找不到：{eid}「{q[:20]}」。这段必须是正文里连续 "
            f"{EVIDENCE_QUOTE_MIN}–{EVIDENCE_QUOTE_MAX} 个字，逐字照抄（标点也算）。"
            f"要引已归档的旧稿，把 evidence.chapter 写成那一章")
    return probs


def _ledger_evidence(item):
    """结论条目 → 落台账的 (evidence, evidence_note)，两处都做 strip。

    两条写盘路径必须落出同一形态（facts --merge 与 facts --evidence-patch）：
    同一条引文经 merge 落成 `'  沈砚把袖口里那枚铜扣  '`、经 --evidence-patch 落成
    `'沈砚把袖口里那枚铜扣'`，台账里就有两种「同一份证据」，回查与后续比对都要各写一套。
    chapter 原样，只动文本。
    """
    if not isinstance(item, dict):
        return None, None
    ev = item.get("evidence")
    # 结构非法（多键 / 缺键）的条目走不到这里（merge 预扫先拒），
    # 万一被内部直调绕过，也按原样传下去，不在落盘时静默「修」结构
    if isinstance(ev, dict) and set(ev.keys()) == {"chapter", "quote"}:
        q = ev.get("quote")
        ev = {"chapter": ev.get("chapter"),
              "quote": q.strip() if isinstance(q, str) else q}
    note = item.get("evidence_note")
    if isinstance(note, str):
        note = note.strip()
    return ev, note


def _ledger_state(ctx):
    """读两份台账，产出 id → 条目 的映射。返回 (fs_by_id, cn_by_id, 错误说明)。"""
    out = {"foreshadow": {}, "canon": {}}
    errs = []
    for kind in EVIDENCE_KINDS:
        fname = EVIDENCE_LEDGER[kind]
        try:
            obj = read_json(ctx.rel("facts", fname), None)
        except (OSError, ValueError) as e:
            errs.append(f"facts/{fname} 读不了（{type(e).__name__}）")
            continue
        if obj is None:
            continue
        items = obj.get("items") if isinstance(obj, dict) else None
        if not isinstance(items, list):
            errs.append(f"facts/{fname} 的 items 不是数组")
            continue
        for x in items:
            if isinstance(x, dict) and isinstance(x.get("id"), str):
                out[kind][x["id"]] = x
    return out["foreshadow"], out["canon"], ("；".join(errs) if errs else "")


def _effective(kind, item):
    """台账条目是否已生效（已收 / 已揭示）。已生效的不追溯证据。"""
    if not isinstance(item, dict):
        return False
    if kind == "foreshadow":
        return item.get("status") == "resolved"
    return bool(item.get("revealed"))


def _delta_evidence_problems(ctx, d, chapter):
    """一份 delta 里**所有带证据的**结论条目：EV-1～EV-4 + note（import 侧用）。

    没证据的条目这里不判——import 阶段只保证「写下来的东西是合法的」，
    「新结论必须带证据」是 merge 侧对着台账判的事（见 _pending_evidence）。
    """
    probs = []
    for key in ("resolved_foreshadow", "revealed_canon"):
        kind = "foreshadow" if key == "resolved_foreshadow" else "canon"
        for i, x in enumerate(d.get(key) or []):
            pid = _ev_id(x)
            # 非 CAN- 前缀不进 canon 台账，本就不产生 evidence
            if kind == "canon" and pid and not pid.startswith("CAN-"):
                continue
            for p in _evidence_item_problems(ctx, x, kind, chapter, f"{key}[{i}]"):
                probs.append({"code": p["code"], "detail": p["detail"],
                              "id": p.get("id"), "kind": kind, "chapter": chapter})
    return probs


def _pending_evidence(ctx, only_chapter=None):
    """扫 delta 里**本次将新标**为已收/已揭示的结论条目，判它们有没有正文依据。

    返回 (问题列表, 错误说明)。问题项形状：{code, kind, id, chapter, detail}。
    形状照 _pending_changes：merge 侧必须前置全扫。_merge_deltas 是边循环边写盘的
    （timeline / foreshadow / canon / state），进循环才判等于「已经写进去了才说不许」——
    磁盘就不再是「这次合并一个字都没动」。

    「已生效」按台账判、不看 delta 年龄（契约 2.5）：台账里已是 resolved / revealed 的
    历史行幂等跳过（与 _merge_deltas 里的 continue 同口径）；只有本次第一次标上的
    才算「新结论」，裸串或 evidence:null 一律拒。
    """
    ddir = ctx.rel("facts", "delta")
    if not os.path.isdir(ddir):
        return [], ""
    fs_by_id, cn_by_id, lerr = _ledger_state(ctx)
    if lerr:
        return [], lerr
    try:
        m = state.load(ctx.book_dir)
    except (state.StateError, OSError, ValueError) as e:
        return [], f"manifest 读不了（{type(e).__name__}）"
    out = []
    ledger = {"foreshadow": fs_by_id, "canon": cn_by_id}
    for f in sorted(os.listdir(ddir)):
        if not re.fullmatch(r"CN-\d{3}\.json", f):
            continue
        n = int(f[3:6])
        if only_chapter is not None and n != only_chapter:
            continue
        try:
            d = read_json(os.path.join(ddir, f), None)
        except (OSError, ValueError):
            continue      # 读不了的由 _pending_changes 报 E_IO，这里不重复
        if not isinstance(d, dict):
            continue
        _norm_conclusion_items(d)     # 只改内存，不回写 delta 文件
        for key, kind in (("resolved_foreshadow", "foreshadow"),
                          ("revealed_canon", "canon")):
            for i, x in enumerate(d.get(key) or []):
                pid = _ev_id(x)
                if kind == "canon" and pid and not pid.startswith("CAN-"):
                    continue
                tag = f"第 {n} 章 {key}[{i}]"
                if pid:
                    item = ledger[kind].get(pid)
                    if item is None:
                        # 台账里没这条：_merge_deltas 会报「不存在」并跳过，不会新标
                        continue
                    if _effective(kind, item):
                        continue      # 已生效：不追溯（存量 60 条靠这条路保住可用性）
                    if kind == "foreshadow":
                        plan2 = item.get("plan_resolve")
                        if isinstance(plan2, int) and plan2 > n:
                            # 计划章被改到本章之后：merge 会跳过这条（不新标），
                            # 那就不是「本次将新标」，不能为它要证据
                            continue
                probs = _evidence_item_problems(ctx, x, kind, n, tag)
                if not probs and isinstance(x, dict) and x.get("evidence") is None:
                    # 新结论不许为 null（契约 2.6）：新章正文就在磁盘上、刚归档、未改稿，
                    # 引文只可能是「不想抄」而不是「抄不到」；允许 null 等于给新结论留
                    # 一个万能后门，E_NO_EVIDENCE 会立刻退化成装饰。
                    probs = [{"code": "E_NO_EVIDENCE", "id": pid or "?",
                              "detail": (f"{pid or tag} 是本次新标的结论，但没有正文依据"
                                         + ("（写了 evidence_note 也不行——note 只给存量迁移用）"
                                            if x.get("evidence_note") else ""))}]
                for p in probs:
                    out.append({"code": p["code"], "detail": p["detail"],
                                "id": p.get("id") or pid, "kind": kind, "chapter": n})
    return out, ""


def _no_evidence_msg(probs):
    """E_NO_EVIDENCE 的文案（契约 2.5）。按章分组，每章最多列 5 个 ID。"""
    by_ch = {}
    for p in probs:
        by_ch.setdefault(p.get("chapter") or 0, []).append(p)
    lines = []
    for n in sorted(by_ch):
        ps = by_ch[n]
        ids = [str(p.get("id") or "?") for p in ps][:5]
        tail = "…" if len(ps) > 5 else ""
        lines.append(f"✗ 第 {n} 章的结论缺正文依据：{len(ps)} 条（{'、'.join(ids)}{tail}）。")
        lines.append("  这些条目一旦合并，台账就记下「这章收了/揭了」，而回查时找不到是哪句话写的。")
        lines.append("  先补证据再 merge：给 delta 里每条的写法改成")
        lines.append(f"    {{\"id\": \"{ids[0]}\", \"evidence\": {{\"chapter\": {n}, "
                     f"\"quote\": \"正文里连续 10–30 个字，逐字照抄\"}}}}")
    lines.append("  补完重跑 `facts --merge`。存量已生效的历史条目不追溯，不受这条影响。")
    return "\n".join(lines)


def _evidence_range_msg(probs):
    lines = [f"✗ 证据写法有 {len(probs)} 处不合法："]
    lines += [f"  · {p['detail']}" for p in probs[:10]]
    if len(probs) > 10:
        lines.append(f"  … 另有 {len(probs) - 10} 处")
    lines.append(f"  合法写法：{{\"id\": \"FS-010\", \"evidence\": {{\"chapter\": 3, "
                 f"\"quote\": \"正文里连续 {EVIDENCE_QUOTE_MIN}–{EVIDENCE_QUOTE_MAX} 个字\"}}}}，"
                 f"`evidence` 恰含 chapter 与 quote 两个键")
    return "\n".join(lines)


def _evidence_not_found_msg(probs):
    lines = [f"✗ {len(probs)} 条引文在正文里找不到："]
    lines += [f"  · {p['detail']}" for p in probs[:10]]
    if len(probs) > 10:
        lines.append(f"  … 另有 {len(probs) - 10} 条")
    return "\n".join(lines)


def _evidence_fail(probs):
    """选一个主错误码并把**全部**问题一次列出。返回 (code, 人读文案)。

    主码按优先级取：缺证据 > 结构与区间 > 引文搜不到。三类混着给时，用户先要做的是
    「把裸串改成带引文的对象」，那是 E_NO_EVIDENCE 给出的写法。
    """
    order = ("E_NO_EVIDENCE", "E_EVIDENCE_RANGE", "E_EVIDENCE_NOT_FOUND")
    groups = {c: [p for p in probs if p.get("code") == c] for c in order}
    main = next((c for c in order if groups[c]), "E_EVIDENCE_RANGE")
    parts = []
    if groups["E_NO_EVIDENCE"]:
        parts.append(_no_evidence_msg(groups["E_NO_EVIDENCE"]))
    if groups["E_EVIDENCE_RANGE"]:
        parts.append(_evidence_range_msg(groups["E_EVIDENCE_RANGE"]))
    if groups["E_EVIDENCE_NOT_FOUND"]:
        parts.append(_evidence_not_found_msg(groups["E_EVIDENCE_NOT_FOUND"]))
    return main, "\n".join(parts)


# ---------------- 版本与冷备（version） ----------------

def _cold_path(ctx, num, ver):
    """archives/cold/CN-NNN.vN.md 的路径（与 cmd_archive 写冷备同一处）。"""
    return ctx.rel("archives", "cold", f"CN-{num:03d}.v{ver}.md")


def _ref_sha(rec):
    """上次归档写下的参照 sha：facts ?? refs ?? summary.based_on ?? chapter_file。

    不能单用 chapter_file.sha256：rebuild 发现正文被改时会把 chapter_file.sha256
    直接换成新稿的 sha，而 facts / refs / summary.based_on 三个字段不动。用
    chapter_file 做参照会把「正文改过但没重归档」判成「正文没变」——版本不涨、冷备
    被新稿覆盖，首版永久丢失。三件套与冷备内容一致，所以以它为准。
    """
    for key in ("facts", "refs"):
        sub = rec.get(key)
        v = sub.get("sha256") if isinstance(sub, dict) else None
        if isinstance(v, str) and v:
            return v
    sub = rec.get("summary")
    v = sub.get("based_on") if isinstance(sub, dict) else None
    if isinstance(v, str) and v:
        return v
    sub = rec.get("chapter_file")
    v = sub.get("sha256") if isinstance(sub, dict) else None
    return v if isinstance(v, str) else ""


def _version_gap(ctx, num, ref_sha, digest, is_revision, prev_ver):
    """涨/重写版本前的 V-1 / V-2 / V-3 核对。通过返回 None，不过返回原因 dict。

    调用点固定在写 .staging 之前，所以任一条不过都满足契约 §4.3 的「不写盘」边界：
    manifest.updated_at 不变、无 .staging/archive-tx-<pid>/、archives/cold 无新文件、
    无新 archives/manifest.NNN.json 快照。唯一写入是 logs/version.jsonl 一行。
    """
    prev_ver = int(prev_ver or 1)
    cold_prev = _cold_path(ctx, num, prev_ver)
    if prev_ver < 1 or not os.path.exists(cold_prev):          # V-1
        return {"reason": "missing", "prev_ver": prev_ver, "actual": "",
                "what": f"archives/cold/CN-{num:03d}.v{max(prev_ver, 1)}.md 不存在"}
    actual = sha256_file(cold_prev)
    if ref_sha and actual != ref_sha:                          # V-2
        return {"reason": "sha", "prev_ver": prev_ver, "actual": actual,
                "what": f"archives/cold/CN-{num:03d}.v{prev_ver}.md 的 sha 与上次归档记录不符"}
    if is_revision:                                            # V-3（只在涨版本时判）
        nxt = _cold_path(ctx, num, prev_ver + 1)
        if os.path.exists(nxt):
            nsha = sha256_file(nxt)
            if nsha != digest:
                return {"reason": "fork", "prev_ver": prev_ver, "actual": nsha,
                        "what": (f"archives/cold/CN-{num:03d}.v{prev_ver + 1}.md 已存在"
                                 f"且内容与新稿不同（版本链已分叉）")}
    return None


def _version_gap_msg(num, gap, ref_sha, is_revision):
    """E_VERSION_GAP 的文案（契约第 5 节）。两个变体：涨版本 / 同版本重写。"""
    prev_ver = gap["prev_ver"]
    if is_revision:
        head = f"✗ 第 {num} 章要涨到 v{prev_ver + 1}，但 {gap['what']}。"
    else:
        head = f"✗ 第 {num} 章要同版本重写 v{prev_ver}，但 {gap['what']}。"
    want = (ref_sha or "")[:12]
    return (head
            + "没有这一版就无法回滚，本次归档已拒绝，磁盘未改。"
            + f"先找回该版正文放回原位（manifest 记的 sha 是 {want or '（无记录）'}），"
            + "或确认要放弃历史后手工处理")


def _batch_step(cfg) -> int:
    """一批的章数。per_2batch 时两批才算一次验收，步长翻倍。"""
    step = int((cfg or {}).get("batch_size") or 10)
    if (cfg or {}).get("gate_mode") == "per_2batch":
        step *= 2
    return max(step, 1)


def _next_chapter(m) -> int:
    """下一个要归档的章号（= 已写到的最后一章 + 1）。确认卷纲时用它定位卷。"""
    live = (m.get("meta") or {}).get("last_live_chapter") or 0
    try:
        return int(live) + 1
    except (TypeError, ValueError):
        return 1


def _is_first_book(m) -> bool:
    """是否还没归档过任何一章。g0/g1 只在第一次归档时判。"""
    return not any(c.get("status") == "ok" and not c.get("void")
                   for c in (m.get("chapters") or []) if isinstance(c, dict))


def _outline_volumes(ctx, m):
    """卷清单：outline/volumes.json 为准，manifest 里有而它没有的卷补在后面。

    两个来源都可能缺：outline 是计划层（人写），manifest 是追踪层（init 同步、
    archive 维护）。判定「新卷第 1 章」时谁有这一卷就用谁，缺一边不至于让闸门
    变成不可达。
    """
    out, seen = [], set()
    try:
        raw = read_json(ctx.rel("outline", "volumes.json"), []) or []
    except (OSError, ValueError):
        raw = []
    if isinstance(raw, list):
        for v in raw:
            if isinstance(v, dict) and v.get("volume_no") is not None:
                out.append(v)
                seen.add(v.get("volume_no"))
    mv = m.get("volumes") or []
    if isinstance(mv, list):
        for v in mv:
            if isinstance(v, dict) and v.get("volume_no") is not None \
                    and v.get("volume_no") not in seen:
                out.append(v)
                seen.add(v.get("volume_no"))
    return out


def _int_or(v, default=0) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return default


def _volume_covering(vols, num):
    """覆盖 num 的卷记录；没有返回 None。"""
    for v in vols:
        lo = _int_or(v.get("chapter_from"))
        hi = _int_or(v.get("chapter_to"), lo)
        if lo <= num <= hi:
            return v
    return None


def _chapters_outline(ctx):
    """outline/chapters.json → (数组, 错误说明)。读坏了返回空数组 + 说明。"""
    try:
        chs = read_json(ctx.rel("outline", "chapters.json"), []) or []
    except (OSError, ValueError) as e:
        return [], f"{type(e).__name__}: {e}"
    if not isinstance(chs, list):
        return [], f"顶层应是数组，现在是 {type(chs).__name__}"
    return [c for c in chs if isinstance(c, dict)], ""


def _foreshadow_items(ctx):
    """facts/foreshadow.json 的 items。读不到返回空数组（判据自然不满足）。"""
    try:
        fs = read_json(ctx.rel("facts", "foreshadow.json"), {"items": []}) or {}
    except (OSError, ValueError):
        return []
    items = fs.get("items") if isinstance(fs, dict) else None
    return [x for x in items if isinstance(x, dict)] if isinstance(items, list) else []


def _unconfirmed_msg(gate) -> str:
    """未确认文案，逐字沿用规格 V3.9.md:981。"""
    return f"✗ 闸门 {GATE_NAMES[gate]} 未确认，不能进入下一阶段。请先完成当前阶段的确认"


def _gate_hint(gate) -> str:
    return {
        "g0": "  选型定完就跑：set --gate g0 --confirm（判据见 references/genre-<genre>.md）",
        "g1": "  设定写完、锁级核对过就跑：set --gate g1 --confirm",
        "g2": "  卷纲（当前卷全章目标 + 下一卷骨架）齐了就跑：set --gate g2 --confirm",
        "g3": "  上一批全部归档且无脏章就跑：set --gate g3 --confirm",
    }.get(gate, "")


def _check_gates(ctx, m, cfg, num):
    """四道闸门判定。返回 (err_code, gate_name, msg)。

    按 g0 → g1 → g2 → g3 顺序，命中第一道即返回，不继续判后面的——
    一次只让用户处理一件事，四道一起报只会让人挑最省事的那道关掉。

    g3 的批末判定是「覆盖」而非「等于」：`g3.to >= b`（b = num - 1）即算已验收。
    g3 的确认区间自 1 起累积（from = 上一 to + 1，reset 回 1），`to=41` 表示 1–41
    已验收（除 void），重归档第 41 章只需 1–40 ⊆ 已验收——原先要求 `to == b`
    会让默认 `--to=last_live` 打出的 `to=41` 永远挡住第 41 章（且提示的
    `--gate g3 --confirm` 也过不了：prev_to=41→frm=42>to）。与 `_diag_gate_unreachable`
    的 covered 同口径。
    """
    first = _is_first_book(m)
    gates = m.get("gates") if isinstance(m.get("gates"), dict) else {}
    vols = _outline_volumes(ctx, m)

    if first:
        for key in ("g0", "g1"):
            v = gates.get(key)
            if not (isinstance(v, dict) and v.get("confirmed_at")):
                return "E_GATE_UNCONFIRMED", GATE_NAMES[key], \
                    _unconfirmed_msg(key) + "\n" + _gate_hint(key)

    vol = _volume_covering(vols, num)
    new_volume = (vol is not None and _int_or(vol.get("chapter_from")) == num
                  and _int_or(vol.get("chapter_from")) > 1)
    if first or new_volume:
        g2 = gates.get("g2")
        if not (isinstance(g2, dict) and g2.get("confirmed_at")):
            return "E_GATE_UNCONFIRMED", GATE_NAMES["g2"], \
                _unconfirmed_msg("g2") + "\n" + _gate_hint("g2")
        if new_volume and g2.get("volume") != vol.get("volume_no"):
            return ("E_GATE_UNCONFIRMED", GATE_NAMES["g2"],
                    _unconfirmed_msg("g2") +
                    f"\n  第 {num} 章是第 {vol.get('volume_no')} 卷的开头，"
                    f"上次确认的 g2 覆盖的是第 {g2.get('volume')} 卷。"
                    f"新卷要重新过一遍：set --gate g2 --confirm")

    if num != 1:
        step = _batch_step(cfg)
        b = num - 1
        if b % step == 0 and b >= step:
            g3 = gates.get("g3")
            got = g3.get("to") if isinstance(g3, dict) else None
            # 覆盖判定（>=）：已验收区间到 b 或更后即放行；`_diag_gate_unreachable` 同口径
            covered = (isinstance(g3, dict) and bool(g3.get("confirmed_at"))
                       and _int_or(got) >= b)
            if not covered:
                return ("E_GATE_UNCONFIRMED", GATE_NAMES["g3"],
                        _unconfirmed_msg("g3") +
                        f"\n  第 1–{b} 章的批次还没验收（g3.to={got}，应 ≥ {b}）。"
                        f"确认完再写第 {num} 章：set --gate g3 --confirm")
    return None, "", ""


def _checks_g0(ctx, cfg):
    """G0-1..4。返回 {编号: bool}。"""
    c = {"G0-1": False, "G0-2": False, "G0-3": False, "G0-4": False}
    genre = str(cfg.get("genre") or "").strip()
    c["G0-1"] = (bool(genre)
                 and cfg.get("target_audience") in config.ENUMS["target_audience"]
                 and cfg.get("platform") in config.ENUMS["platform"])
    prof = cfg.get("genre_profile") if isinstance(cfg.get("genre_profile"), dict) else {}
    c["G0-2"] = _nonempty(prof.get("title")) and _nonempty(prof.get("source"))
    if genre:
        gdir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            "references")
        c["G0-3"] = os.path.exists(os.path.join(gdir, f"genre-{os.path.basename(genre)}.md"))
    ladder = cfg.get("level_ladder")
    c["G0-4"] = isinstance(ladder, list) and len(ladder) >= 2
    return c


def _checks_g1(ctx, m):
    """G1-1..4。返回 {编号: bool}。"""
    c = {"G1-1": False, "G1-2": False, "G1-3": False, "G1-4": False}
    idx, ierr = _bible_index_list(ctx)
    det, derr = _detail_map(ctx)
    entries = [e for e in idx if isinstance(e, dict)]
    c["G1-1"] = (not ierr) and bool(idx) and len(entries) == len(idx)
    c["G1-2"] = bool(entries) and all(
        _nonempty(e.get(k)) for e in entries for k in ("id", "name", "type", "lock"))
    hard_ids = [str(e.get("id")) for e in entries if e.get("lock") == "hard" and e.get("id")]
    c["G1-3"] = (not derr) and all(h in det for h in hard_ids)
    c["G1-4"] = bool(entries) and all(e.get("lock") in ("hard", "soft", "free") for e in entries)
    return c


def _checks_g2(ctx, m):
    """G2-1..6。返回 (checks, volume_no, soft_note)。

    G2-6 分力度：新书（manifest.chapters 为空）是硬判据，存量书是软判据——
    存量书第 1 章早已定稿，补登 ultimate 等于伪造台账，所以只留事实、不拦。
    soft_note 非空时由调用方写进 g2.note。
    """
    c = {"G2-%d" % i: False for i in range(1, 7)}
    vols = _outline_volumes(ctx, m)
    nxt = _next_chapter(m)
    vol = _volume_covering(vols, nxt)
    c["G2-1"] = vol is not None
    if vol is not None:
        c["G2-2"] = all(_nonempty(vol.get(k))
                        for k in ("vol_goal", "opening_conflict", "end_state"))
        lo = _int_or(vol.get("chapter_from"))
        hi = _int_or(vol.get("chapter_to"), lo)
        chs, cherr = _chapters_outline(ctx)
        inr = [x for x in chs
               if lo <= _int_or(x.get("chapter")) <= hi and not x.get("void")]
        c["G2-3"] = (not cherr) and bool(inr) and all(
            _nonempty(x.get("title")) and _nonempty(x.get("goal")) for x in inr)
        vno = _int_or(vol.get("volume_no"))
        nxt_vol = next((v for v in vols if _int_or(v.get("volume_no")) == vno + 1), None)
        c["G2-4"] = nxt_vol is not None and _nonempty(nxt_vol.get("vol_goal"))
        if nxt == 1:
            ch1 = next((x for x in chs if _int_or(x.get("chapter")) == 1), None)
            mh = (ch1 or {}).get("must_happen")
            c["G2-5"] = isinstance(mh, list) and len(mh) >= 3
        else:
            # 非首章不适用这条；记 True 免得快照里出现一个永远过不了的 false。
            c["G2-5"] = True
    has_ult = any(x.get("thread_type") == "ultimate" and _int_or(x.get("planted_chapter")) == 1
                  for x in _foreshadow_items(ctx))
    c["G2-6"] = has_ult
    soft_note = ""
    if not has_ult and not _is_first_book(m):
        soft_note = ("终极悬念未落账：facts/foreshadow.json 里没有 thread_type=ultimate、"
                     "planted_chapter=1 的条目。属存量书软判据，本次放行，后续需补。")
    return c, _int_or(vol.get("volume_no")) if vol is not None else 0, soft_note


def _g3_bad(ctx, m, frm, to):
    """g3 区间 [frm, to] 的「不合格章」与「作废章」。返回 (bad, void_set)。

    唯一口径，`_checks_g3`（确认）与 `_diag_gate_unreachable`（诊断）都走这里，
    免得诊断说「能过」而确认说「过不了」（P1-1）。

    - void 章不进 bad：作废章本来就不交作业，把它算成脏章会让 g3 永久确认不了（P0-1）。
    - 其余章：status 必须 ok，review.passed 严格为 True，且结论得对得上现在这版
      正文/review6（`_review_fresh`，P1-9——改过正文或 review6 没重下结论 = 不算过）。
    """
    bad, void_set = [], set()
    for x in (m.get("chapters") or []):
        if not isinstance(x, dict):
            continue
        n = _int_or(x.get("chapter"))
        if not (frm <= n <= to):
            continue
        if _is_void(x):
            void_set.add(n)
            continue
        if (x.get("status") != "ok" or not _passed(x.get("review"))
                or not _review_fresh(ctx, x)[0]):
            bad.append(n)
    return sorted(bad), void_set


def _checks_g3(ctx, cfg, m, to_hint=None):
    """G3-4。返回 (checks, from, to, batch, bad_chapters, skipped)。

    to 默认取 manifest.meta.last_live_chapter（每次归档刷新），--to 只用于补登历史批。

    判据只看三样：章状态、void、审核结论。`summary.dirty`（正文改过未重建）与
    `facts.delta_ok`（事实未抽）都不进 bad——前者已由 status 表达，后者不是验收项，
    写进 bad 会让「事实还没抽」的存量书永远确认不了 g3（P0-1 死锁）。

    void 章：不参与验收（不作废别人），但也不算「缺章」——complete 按区间内的
    非 void 章号集合比，skipped 把区间内的 void 章号报给调用方记账。

    全 void 的批次不算通过（`bool(expected)`）：整段作废就是「没有可验收的章」，
    空集等于空过，g3 会退化成「全删一遍就过关」。
    """
    step = _batch_step(cfg)
    live = _int_or((m.get("meta") or {}).get("last_live_chapter"))
    to = _int_or(to_hint, live) if to_hint is not None else live
    prev = (m.get("gates") or {}).get("g3") if isinstance(m.get("gates"), dict) else None
    prev_to = _int_or(prev.get("to")) if isinstance(prev, dict) else 0
    frm = prev_to + 1
    batch = ((to + step - 1) // step) if to > 0 else 0
    chs = [x for x in (m.get("chapters") or []) if isinstance(x, dict)]
    bad, void_set = _g3_bad(ctx, m, frm, to)
    skipped = sorted(void_set)
    if to < 1:
        # 还没有任何已归档章 → 没有可验收的批次。这里不能空过：
        # 空过等于给新书发一张「第 1–0 章验收通过」的章，g3 退化成盖章机。
        return {"G3-4": False}, frm, to, batch, bad, skipped
    present = {_int_or(x.get("chapter")) for x in chs
               if frm <= _int_or(x.get("chapter")) <= to and not _is_void(x)}
    expected = {n for n in range(frm, to + 1) if n not in void_set}
    # expected 为空 = 整批全 void：没有可验收的章，不能拿空集换一张「验收通过」。
    complete = bool(expected) and to >= frm and present == expected
    return {"G3-4": bool(complete) and not bad}, frm, to, batch, bad, skipped


def _stamp_batches(m, frm, to, at):
    """g3 确认时回填 `manifest.batches[].confirmed_at`（P0-3b）。

    只认整段落在本次验收区间 [frm, to] 里的批次（from >= frm 且 to <= to）——
    跨出区间的条目不动：那批的另一半还没验收，提前盖章就是假账。
    区间内一条批记录都没有时补一条 {volume_no, from, to, after_blocked}：
    台账上「验收了却没有这一批」比缺个时间戳更糟。
    返回 (本次回填的 [(from, to)], 是否新补了一条)；`--backfill` 与它无关。
    """
    bs = m.get("batches")
    if not isinstance(bs, list):
        bs = []
        m["batches"] = bs
    hit = []
    for b in bs:
        if not isinstance(b, dict):
            continue
        bf, bt = _int_or(b.get("from")), _int_or(b.get("to"))
        if bf <= bt and bf >= frm and bt <= to:
            b["confirmed_at"] = at
            hit.append((bf, bt))
    if hit:
        return hit, False
    bs.append({"volume_no": _volume_of(m, frm), "from": frm, "to": to,
               "confirmed_at": at, "after_blocked": False})
    return [(frm, to)], True


def _upsert_batch(m, volume_no, frm, to, after_blocked):
    """批末台帐：同一 from/to 只保留一条（重复归档不重复追加）。"""
    bs = m.get("batches")
    if not isinstance(bs, list):
        bs = m["batches"] = []
    for b in bs:
        if isinstance(b, dict) and b.get("from") == frm and b.get("to") == to:
            b["volume_no"] = volume_no
            if after_blocked:
                b["after_blocked"] = True
            b.setdefault("confirmed_at", None)
            return b
    rec = {"volume_no": volume_no, "from": frm, "to": to,
           "confirmed_at": None, "after_blocked": bool(after_blocked)}
    bs.append(rec)
    return rec


# ---------------- archive ----------------

TX_STEPS = ["staging", "summaries.md", "summaries.json", "delta", "refs",
            "state", "manifest", "review.md", "cold"]


def _cleanup_stale_tx(ctx):
    """清掉上一次没走完的 archive 事务目录（P2-2）。返回清掉的清单。

    只在 archive 拿到**写锁之后**调：此时没有别的写者在跑，别人的 archive-tx-* 里带
    journal.json 的就一定是残留（崩了 / 被 kill）。清掉并记 logs/gates.jsonl
    action=tx_cleanup（留痕），另外打一行 stderr 告诉人「上次那章没走完，我收拾了」。
    自己的 pid 目录不动（可能正在用）；没有 journal 的老式空目录也不动（不是事务）。
    """
    st = ctx.rel(".staging")
    cleaned = []
    if not os.path.isdir(st):
        return cleaned
    try:
        names = sorted(os.listdir(st))
    except OSError:
        return cleaned
    for name in names:
        if not name.startswith("archive-tx-"):
            continue
        d = os.path.join(st, name)
        jp = os.path.join(d, "journal.json")
        if not os.path.isfile(jp):
            continue
        try:
            j = read_json(jp, {}) or {}
        except (OSError, ValueError):
            j = {}
        if j.get("pid") == os.getpid():
            continue
        for f in os.listdir(d):
            try:
                os.unlink(os.path.join(d, f))
            except OSError:
                pass
        try:
            os.rmdir(d)
        except OSError:
            pass
        cleaned.append({"dir": name, "chapter": j.get("chapter"), "pid": j.get("pid")})
    if cleaned:
        _append_log(ctx, "gates.jsonl", {
            "at": now_iso(), "gate": "g3", "action": "tx_cleanup", "by": "auto",
            "note": f"清理了 {len(cleaned)} 个上次没走完的 archive 事务目录",
            "chapters": [c.get("chapter") for c in cleaned],
            "dirs": [c["dir"] for c in cleaned],
        })
        print(f"! 上次 archive 没走完：已清掉 {len(cleaned)} 个事务残留 "
              f"{[c['dir'] for c in cleaned][:6]}（留痕 logs/gates.jsonl action=tx_cleanup）",
              file=sys.stderr)
    return cleaned


def _prev_gate_block(ctx, m, num):
    """上章完整性闸门：上一章没做完不许归档下一章。返回 None 或 {payload, human}。

    抽成函数是为了「锁外预检 + 锁内复判」两处用同一份判据（P0-6d）——两处各写一遍
    迟早判得不一样。批量写作最容易从这里滑过去：一口气写完十章，回头只剩机检，
    事实和六视角全缺。
    """
    prev_ok = [c for c in m["chapters"]
               if c["chapter"] < num and c.get("status") in ("ok", "dirty") and not _is_void(c)]
    if not prev_ok:
        return None
    pv = max(prev_ok, key=lambda c: c["chapter"])
    pnum = pv["chapter"]
    r6_prev = ctx.rel("reviews", f"CN-{pnum:03d}.review6.md")
    has_r6 = os.path.exists(r6_prev)
    review_state = "missing"      # 没有 review6
    rev_prev = pv.get("review") if isinstance(pv.get("review"), dict) else {}
    stale_flags = []
    if has_r6:
        # 有 review6 要分两种：还没下结论（passed=null）与已审未过（passed=false）。
        # 判定都是「没过」，但修法完全不同——混成一句会把「已审未过」的人骗去
        # 重跑一次 --conclude（重跑还是 false，白跑）。
        # 第三种：结论在，但 review6/正文在 conclude 之后被改过（P1-9）→ 过期。
        if _passed(rev_prev):
            fresh_ok, stale_flags = _review_fresh(ctx, pv)
            review_state = "passed" if fresh_ok else "stale"
        else:
            review_state = "pending" if rev_prev.get("passed") is None else "failed"
    gaps = []
    # delta 判「有内容」而不是「文件在」：空壳 `{"changes":[]}` 等于没抽（P1-15）。
    # 读坏了也算没抽——宁可拦下来让人看一眼，也别拿坏文件放行。
    try:
        delta_ok_prev = _has_delta(ctx, pnum)
    except (OSError, ValueError, TypeError):
        delta_ok_prev = False
    if not delta_ok_prev:
        gaps.append("事实没抽（缺 delta）")
    if review_state == "missing":
        gaps.append("六视角没审（缺 review6）")
    elif review_state == "pending":
        # 有 review6 却没下结论：闸门必须在这里拦。否则模型可以永远不跑 --conclude，
        # passed 永远不是 True，g3 与上章闸门一起把书卡死（P0-2）。legacy 不豁免。
        gaps.append("六视角没下结论（review6 已有，没跑 `review --conclude`）")
    elif review_state == "failed":
        gaps.append("六视角审了没过（passed=false）")
    elif review_state == "stale":
        gaps.append("六视角结论过期（" + "、".join(stale_flags) + "，结论是对旧版本下的）")
    if pv.get("status") == "dirty":
        gaps.append("正文改过没重归档")
    if not gaps:
        return None
    not_concluded = review_state in ("pending", "failed", "stale")
    code = "E_REVIEW_NOT_CONCLUDED" if not_concluded else "E_PREV_INCOMPLETE"
    if review_state == "pending":
        fix = (f"  review6 已经有了，只差一句结论："
               f"review --chapter {pnum} --conclude pass|fail --note \"一句\"\n")
    elif review_state == "failed":
        fix = (f"  上一版审的是没过：先按 reviews/CN-{pnum:03d}.review6.md 列的问题改正文，"
               f"归档后重审，再 review --chapter {pnum} --conclude pass --note \"一句\"\n")
    elif review_state == "stale":
        fix = (f"  上一版结论是对旧版本下的（{'、'.join(stale_flags)}）：重看 review6.md，再跑 "
               f"`review --chapter {pnum} --conclude pass|fail --note \"一句\"` 重下一遍结论\n")
    else:
        fix = ""
    return {
        "payload": {"error": code, "prev": pnum, "gaps": gaps, "review_state": review_state},
        "human": (f"✗ 第 {pnum} 章还没做完，不能归档第 {num} 章：{'；'.join(gaps)}\n"
                  + fix
                  + f"  一章做完再写下一章。批量写省的时间，回头要一章一章补，"
                    f"而且补的时候已经记不清当时怎么想的\n"
                    f"  先把第 {pnum} 章补齐，再回来归档第 {num} 章"),
    }


def cmd_archive(args, ctx):
    """归档一章：机检 → 硬锁 → 版本核对 → 事务写盘 → 留痕。

    编排者（P2-12）：各阶段在 `_archive_*` 里，本函数只管锁的获取/释放与顺序。
    顺序就是安全边界（机检/硬锁/版本核对都必须在写 .staging 之前），别调换。
    """
    num = args.chapter
    if num < 1:
        return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                    f"✗ 章号从 1 开始，收到 `{num}`。章号是正整数，不是索引", EXIT_ERR)
    fpath = ctx.rel("chapters", f"CN-{num:03d}.md")
    if not os.path.exists(fpath):
        return emit(ctx, {"error": "E_NOT_FOUND"},
                    f"✗ 找不到第 {num} 章正文。请确认章号", EXIT_ERR)

    # 锁外预检（快速失败）：不占锁先看一眼，能拦就早拦，省得白排一次队。
    # 锁内还会再判一遍（P0-6d）——这里只为省时间，结论一律以锁内为准。
    _m0 = state.load(ctx.book_dir)
    pre = _prev_gate_block(ctx, _m0, num)
    if pre:
        return emit(ctx, pre["payload"], pre["human"], EXIT_BLOCK)

    # 四道闸门。只读 manifest / config / outline，不持写锁——闸门判不过就不该占锁。
    # 顺序 g0 → g1 → g2 → g3，命中第一道即返回；--force 也越不过这里（它的语义
    # 只是「已归档章重来一次」，与「能不能进下一阶段」是两回事）。
    g_err, g_gate, g_msg = _check_gates(ctx, _m0, ctx.cfg, num)
    if g_err:
        return emit(ctx, {"error": g_err, "gate": g_gate}, g_msg, EXIT_BLOCK)
    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    done = []
    log_errs = []      # 日志写失败的原因；主结果照旧，但要在输出里报警
    ok = False   # 提前 return 时 finally 还要用，先初始化
    tx_cleaned = []
    try:
        stop, m, tx_cleaned = _archive_relock(ctx, num)
        if stop is not None:
            return stop
        stop, items, words, allowed_blocked_codes = _archive_body_and_hardlock(
            args, ctx, num, fpath, log_errs)
        if stop is not None:
            return stop

        # m 用的是进锁后重判时 load 的那份（持写锁期间没人能改 manifest），不再重复读。
        old = [c for c in m["chapters"] if c["chapter"] == num]
        if old and old[0].get("status") == "ok" and not args.force:
            # 退出码查 EXIT_OF（P0-4）：重复归档是「用错命令」，不是「提示」。
            return emit(ctx, {"error": "E_ALREADY_ARCHIVED"},
                        f"✗ 第 {num} 章已归档且状态正常，重复归档无意义。\n"
                        f"  要强制重来加 `--force`；只重建派生可先 `set --chapter {num} --status dirty`",
                        _exit_of("E_ALREADY_ARCHIVED"))
        digest = sha256_file(fpath)
        stop, version, prev_rec, archived_before = _archive_version_gate(
            ctx, num, old, digest, log_errs)
        if stop is not None:
            return stop
        staging = _archive_stage(ctx, num, fpath, digest, words, done)
        entry, planned = _archive_build_entry(ctx, m, num, fpath, digest, old, prev_rec,
                                             archived_before, version, items, words, done)
        _archive_commit_manifest(ctx, num, m, old, entry, allowed_blocked_codes,
                                 items, words, planned, done, log_errs)
        _archive_clear_staging(staging)
        ok = True
    finally:
        state.release(tok)
        # 事务收尾（P2-2）：**成功**才清自己的 staging 目录（含 journal.json）；
        # 半途异常/被 kill 就把它留在盘上——那是「这一章没走完」的证据，doctor 的
        # D_TX_LEFTOVER 会指着 journal 报出来，下一次 archive 也会自动清理并留痕。
        # 早退（E_BLOCKED / E_VERSION_GAP / E_ALREADY_ARCHIVED 等）发生在建 staging
        # 之前，ok 也是 False，但那时目录还不存在，不会误留。
        if ok:
            _archive_drop_staging_dir(ctx)

    return _archive_report(ctx, num, digest, words, items, done, m, entry,
                           log_errs, tx_cleaned)


def _archive_relock(ctx, num):
    """锁内重判（P0-6d）：拿锁后重新 load，上章闸门 + 四道闸门按锁内这份重判。

    返回 (stop, m, tx_cleaned)：stop 非 None 直接 return 它（emit 的退出码）。
    """
    m = state.load(ctx.book_dir)
    pre = _prev_gate_block(ctx, m, num)
    if pre:
        return emit(ctx, pre["payload"], pre["human"], EXIT_BLOCK), None, []
    g_err, g_gate, g_msg = _check_gates(ctx, m, ctx.cfg, num)
    if g_err:
        return emit(ctx, {"error": g_err, "gate": g_gate}, g_msg, EXIT_BLOCK), None, []

    # 上一轮没走完的归档事务：我们已独占写锁，所以别人的 journal 一定是残留。
    # 清掉并留痕（P2-2），免得 .staging 越堆越乱，也免得 doctor 一直报。
    tx_cleaned = _cleanup_stale_tx(ctx)
    return None, m, tx_cleaned


def _archive_body_and_hardlock(args, ctx, num, fpath, log_errs):
    """机检阻断 + 硬锁（P2-12 从 cmd_archive 拆出）。

    返回 (stop, items, words, allowed_blocked_codes)：stop 非 None 直接 return 它。
    留痕失败原因追加进传入的 log_errs（同一个 list）。
    """
    body = strip_md_title(read_text(fpath))
    verdict, items, words = _run_check(ctx, body, num)
    blocked = [i for i in items if i["severity"] == "block"]
    if verdict == "fail" and not args.allow_blocked:
        return emit(ctx, {"error": "E_BLOCKED", "items": blocked},
                    f"✗ 第 {num} 章存在 {len(blocked)} 个阻断项，拒绝归档。\n  先跑 `check --chapter {num}` 看具体哪几项，改到清零再归档"
                    f"请先按 check 报告逐条修正\n"
                    + "\n".join(f"  {b['code']}: {b['msg']}" for b in blocked),
                    EXIT_BLOCK), None, None, None
    # 放行留痕用：这批阻断项是被 --allow-blocked 跳过去的，必须记账
    allowed_blocked_codes = ([b["code"] for b in blocked] if verdict == "fail" else [])

    # 硬锁：扫本章已导入的 delta。必须在写 .staging 之前——
    # 判不过就一个字都不落盘（除 logs/ 里那一行拦截记录）。
    d_now = read_json(ctx.rel("facts", "delta", f"CN-{num:03d}.json"), None)
    changes = []
    if isinstance(d_now, dict) and isinstance(d_now.get("changes"), list):
        for c in d_now["changes"]:
            if isinstance(c, dict):
                cc = dict(c)
                cc.setdefault("chapter", num)
                changes.append(cc)
    confirm_hard = getattr(args, "confirm_hard", None)
    confirm_reason = getattr(args, "confirm_reason", None)
    hits, h_err, h_msg = _check_hard_lock(ctx, changes, confirm_hard, confirm_reason)
    log_errs += _hard_hit_logs(ctx, hits, confirm_reason, "archive")
    if h_err:
        payload = {"error": h_err,
                   "hits": [{k: h[k] for k in ("chapter", "entity", "field")} for h in hits]}
        human = h_msg
        if log_errs:
            payload["log_error"] = "；".join(log_errs)
            human += f"\n! 留痕失败：{'；'.join(log_errs)}，本次拦截未记账"
        return emit(ctx, payload, human, EXIT_ERR), None, None, None
    # 放行了：在 delta 上留「谁在什么时候为什么放行」的快照（判定不读它）
    if hits:
        log_errs += _mark_confirmed_files(
            ctx, {f"{h['entity']}.{h['field']}" for h in hits}, confirm_reason,
            only_chapter=num)
    return None, items, words, allowed_blocked_codes


def _archive_version_gate(ctx, num, old, digest, log_errs):
    """版本核对（契约 §4.2 / §4.6 第 7~12 步）。返回 (stop, version, prev_rec, archived_before)。

    全部在写 .staging 之前：任一条不过就整次归档不写盘。判定只读，不修——冷备与
    manifest 记录不一致只可能是手改、磁盘损坏或改名，静默重写会把「曾经被改坏」
    这件事抹掉，用户永远不会知道自己那版 v1 曾经不是原稿。
    """
    # ---- 版本核对（契约 §4.2 / §4.6 第 7~12 步）----
    # 全部在写 .staging 之前：任一条不过就整次归档不写盘。判定只读，不修——冷备与
    # manifest 记录不一致只可能是手改、磁盘损坏或改名，静默重写会把「曾经被改坏」
    # 这件事抹掉，用户永远不会知道自己那版 v1 曾经不是原稿。
    prev_rec = old[0] if old else {}
    # view 物化出来的 draft 条目从没归档过：按「首次归档」处理（version=1，不涨版本、
    # 不查冷备），不能当成已归档章去撞 V-1/V-2/V-3。只有已归档（非 draft）才算有前版。
    archived_before = bool(old) and old[0].get("status") != "draft"
    try:
        prev_ver = int(prev_rec.get("version") or 1) if archived_before else 0
    except (TypeError, ValueError):
        prev_ver = 1      # 版本号被手改成非数字：按 v1 处理，交给 V-1/V-2 判
    ref_sha = _ref_sha(prev_rec) if archived_before else ""
    is_revision = bool(ref_sha and ref_sha != digest)
    version = (prev_ver + 1) if is_revision else (prev_ver or 1)
    if archived_before:
        gap = _version_gap(ctx, num, ref_sha, digest, is_revision, prev_ver)
        if gap:
            e = _append_log(ctx, "version.jsonl", {
                "at": now_iso(), "action": "blocked", "cmd": "archive",
                "book_id": ctx.book_id, "chapter": num,
                "prev_ver": gap["prev_ver"], "new_ver": version,
                "ref_sha": ref_sha, "actual": gap.get("actual") or "",
                "reason": gap["reason"],
            })
            if e:
                log_errs.append(e)
            payload = {"error": "E_VERSION_GAP", "chapter": num,
                       "prev_ver": gap["prev_ver"], "new_ver": version,
                       "ref_sha": ref_sha[:12], "actual": (gap.get("actual") or "")[:12],
                       "reason": gap["reason"]}
            human = _version_gap_msg(num, gap, ref_sha, is_revision)
            if e:
                payload["log_error"] = e
                human += f"\n! 留痕失败：{e}，本次拦截未记账"
            return emit(ctx, payload, human, EXIT_ERR), None, None, None
    return None, version, prev_rec, archived_before


def _archive_stage(ctx, num, fpath, digest, words, done):
    """写 staging + 事务日志（P2-2）+ 派生物空壳。返回 staging 路径。"""
    # 1. 写 staging（+ 事务日志 journal.json，P2-2）
    staging = ctx.rel(".staging", f"archive-tx-{os.getpid()}")
    os.makedirs(staging, exist_ok=True)
    atomic_write_json(os.path.join(staging, "chapter.json"), {
        "chapter": num, "sha256": digest, "words": words, "at": now_iso(),
    })
    # 极简事务日志：这一章归档到哪一步、本该走哪几步。成功时随目录一起删；
    # 中途异常/被 kill 时留下 → doctor 的 D_TX_LEFTOVER 能指着它说「哪一章没走完」。
    atomic_write_json(os.path.join(staging, "journal.json"), {
        "chapter": num, "pid": os.getpid(), "steps": list(TX_STEPS),
        "started_at": now_iso(),
    })
    done.append("staging")

    # 2-3. 逐个 replace 派生物（M0：summary 占位，如实标 dirty）
    sum_md = os.path.join(staging, "summary.md")
    atomic_write(sum_md, f"# 第 {num} 章摘要\n\n（M0 阶段未生成摘要，仅占位）\n")
    os.replace(sum_md, ctx.rel("summaries", f"CN-{num:03d}.md"))
    done.append("summaries.md")

    sum_js = os.path.join(staging, "summary.json")
    atomic_write_json(sum_js, {
        "chapter": num, "based_on": digest, "sha256": None,
        "size": 0, "dirty": True, "events": [],
    })
    os.replace(sum_js, ctx.rel("summaries", f"CN-{num:03d}.json"))
    done.append("summaries.json")

    # delta / refs / state：M0 建空壳，标记未同步
    delta = ctx.rel("facts", "delta", f"CN-{num:03d}.json")
    exist = read_json(delta, None)
    if exist and exist.get("changes"):
        # 已经抽过事实就别覆盖——覆盖等于把模型抽的东西抹掉
        done.append("delta(保留已有)")
    else:
        atomic_write_json(delta, {"chapter": num, "changes": [], "note": "未提取事实"})
        done.append("delta")

    refs_p = ctx.rel("facts", "refs.json")
    refs = read_json(refs_p, {}) or {}
    refs.setdefault("refs", {})
    refs["refs"][f"ch-{num}"] = {"sha256": digest, "size": os.path.getsize(fpath)}
    atomic_write_json(refs_p, refs)
    done.append("refs")

    state_p = ctx.rel("facts", "state.json")
    st = read_json(state_p, {}) or {}
    st.setdefault("entities", {})
    st.setdefault("chapters_done", [])
    if num not in st["chapters_done"]:
        st["chapters_done"].append(num)
    atomic_write_json(state_p, st)
    done.append("state")
    return staging


def _archive_build_entry(ctx, m, num, fpath, digest, old, prev_rec, archived_before,
                       version, items, words, done):
    """算本章 manifest 条目 + 备份旧 manifest + 冷备 vN。返回 (entry, planned)。"""
    # 4. 备份旧 manifest → 写新 manifest
    if old:
        atomic_write_json(ctx.rel("archives", f"manifest.{num:03d}.json"),
                          {"chapter": num, "snapshot": old[0], "at": now_iso()})

    entry = (old[0] if old else {
        "chapter": num, "volume_no": _volume_of(m, num), "display_index": num,
        "title_snapshot": "", "version": 1, "status": "ok",
        "chapter_file": {}, "summary": {}, "facts": {}, "refs": {},
        "review": {"rounds": 0, "passed": None, "legacy": False,
                   "degraded": False, "disputed": False},
        "hook_type": None, "debt_ids": [], "published_version": None,
        "revised_at": None, "rebuilt": False, "archived_at": None, "void": False,
    })
    # 标题与钩子以 outline/chapters.json 为准（展示层真源）
    planned = {c["chapter"]: c for c in (read_json(ctx.rel("outline", "chapters.json"), []) or [])}
    pc = planned.get(num) or {}
    entry["title_snapshot"] = pc.get("title") or entry.get("title_snapshot") or f"第{num}章"
    entry["hook_type"] = pc.get("hook_type") or entry.get("hook_type")
    # 版本号已在上面的版本核对里定好（涨/不涨都必须过 V-1/V-2），这里只落值
    entry["version"] = version

    # 审核结论：新条目一律是「未结论」（passed=null），真结论只能由
    # `review --conclude` 写。重归档时区分两种情形——
    #   正文没变（同 sha）：上一版结论仍然成立，保留（否则跑一次 `archive --force`
    #     修派生，就把已审过的章打回未结论，g3 与上章闸门一起卡死）；
    #   正文变了：旧结论针对的是旧正文，作废回 null，逼一次重审。
    prev_rev = prev_rec.get("review") if isinstance(prev_rec.get("review"), dict) else None
    # 只有已归档（非 draft）的同文重归档才保留旧结论：view 物化出的 draft 条目
    # 带的 review={passed:false,...} 不是审核结论，不能顺着「同文保留」落进新条目。
    same_text = archived_before and ((prev_rec.get("chapter_file") or {}).get("sha256") == digest)
    if prev_rev is not None and same_text:
        review_entry = dict(prev_rev)
        review_entry.setdefault("rounds", 0)
        review_entry.setdefault("passed", None)
        review_entry.setdefault("legacy", False)
        review_entry.setdefault("degraded", False)
        review_entry.setdefault("disputed", False)
    else:
        review_entry = {"rounds": 0, "passed": None, "legacy": False,
                        "degraded": False, "disputed": False}

    entry.update({
        "status": "ok",
        "chapter_file": {"sha256": digest, "size": os.path.getsize(fpath), "words": words},
        # 当前 version 对应的冷备文件 sha，与 chapter_file.sha256 同源。
        # 历史条目缺这个键按「未记录」处理，不补（契约 §4.4）
        "cold_sha256": digest,
        "summary": {"based_on": digest,
                    "sha256": (sha256_file(ctx.rel("summaries", f"CN-{num:03d}.md"))
                               if os.path.exists(ctx.rel("summaries", f"CN-{num:03d}.md")) else None),
                    "size": (os.path.getsize(ctx.rel("summaries", f"CN-{num:03d}.md"))
                             if os.path.exists(ctx.rel("summaries", f"CN-{num:03d}.md")) else 0),
                    # 刚归档：正文与记录一致，summary.dirty 只表示「正文改过未重建」，
                    # 所以这里是 False；事实抽没抽由 facts.delta_ok 单独表达（P0-1）。
                    "dirty": False, "events_ok": False},
        "facts": {"delta_ok": _has_delta(ctx, num), "state_refs_ok": True, "sha256": digest},
        "refs": {"sha256": digest, "size": os.path.getsize(fpath)},
        "review": review_entry,
        # 本次机检的码（P1-18 收尾）：`I_REPEAT_ERROR` 的数源——checker 读最近 3 章的
        # last_check.codes 找「同一个毛病反复出现」。只由 archive 写：check 是只读命令，
        # 不落盘；其它命令也不碰这个字段。
        "last_check": {"codes": sorted({it["code"] for it in items}), "at": now_iso()},
        "archived_at": now_iso(),
    })
    # 每版正文留档：cold/CN-NNN.vN.md，改坏了能翻回去
    cold_dir = ctx.rel("archives", "cold")
    os.makedirs(cold_dir, exist_ok=True)
    atomic_write(os.path.join(cold_dir, f"CN-{num:03d}.v{entry['version']}.md"),
                 read_text(fpath))
    done.append(f"cold.v{entry['version']}")
    return entry, planned


def _archive_commit_manifest(ctx, num, m, old, entry, allowed_blocked_codes,
                         items, words, planned, done, log_errs):
    """落 manifest / metrics / 放行日志 / 审查报告（全部写盘收尾）。"""
    if not old:
        m["chapters"].append(entry)
    m["chapters"].sort(key=lambda x: x["chapter"])

    # 重算卷 chapter_count 与 last_*
    for v in m["volumes"]:
        v["chapter_count"] = sum(
            1 for c in m["chapters"]
            if not c.get("void") and c["volume_no"] == v["volume_no"] and c["status"] == "ok"
        )
    live = [c["chapter"] for c in m["chapters"] if not c.get("void")]
    m["meta"]["last_live_chapter"] = max(live) if live else 0
    m["meta"]["last_display_index"] = max(
        [c["display_index"] for c in m["chapters"] if c.get("display_index") is not None] or [0])
    # 批末章登记一条台帐（人工可读；g3 判定不读 batches[]，用算术判）。
    # 同一 from/to 只更新不追加——重复归档同一章不该留两条。
    step_n = _batch_step(ctx.cfg)
    if num % step_n == 0:
        _upsert_batch(m, _volume_of(m, num), max(num - step_n + 1, 1), num,
                      bool(allowed_blocked_codes))
    state.save(ctx.book_dir, m)
    done.append("manifest")

    # 度量落盘（P0-3a）：metrics/metrics.json 的唯一写点。放在 state.save 之后，
    # 算出来的数字才与 manifest 一致。metrics 是派生数据，写失败不让归档失败——
    # 但要打到 stderr，不能静默（下次归档还会重试）。
    try:
        _write_metrics(ctx, m)
    except (OSError, TypeError, ValueError) as e_met:
        print(f"! metrics 写入跳过：{type(e_met).__name__}: {e_met}", file=sys.stderr)

    # --allow-blocked 是全库唯一「静默放行」通道，必须记账
    if allowed_blocked_codes:
        e = _append_log(ctx, "gates.jsonl", {
            "at": now_iso(), "gate": "g3", "action": "allow_blocked", "by": "user",
            "note": f"第 {num} 章有 {len(allowed_blocked_codes)} 个阻断项被 --allow-blocked 放行",
            "prev": None, "chapter": num, "blocked": allowed_blocked_codes,
            "manifest_updated_at": m.get("updated_at"),
        })
        if e:
            log_errs.append(e)

    # 5. 生成审查报告（六区块，未审项如实标注）
    ch_saved = next((c for c in m["chapters"] if c["chapter"] == num), {})
    prev_num = max([c["chapter"] for c in m["chapters"]
                    if c["chapter"] < num and not c.get("void")] or [0])
    review_md = render.render_review(ctx.cfg, m, num, items, words,
                                     prev_num or None, planned)
    atomic_write(ctx.rel("reviews", f"CN-{num:03d}.md"), review_md)
    done.append("review.md")


def _archive_clear_staging(staging):
    """清掉本次 staging 的中间文件（P2-2：成功才调；失败留着给 doctor 看）。"""
    for f in os.listdir(staging):
        try:
            os.unlink(os.path.join(staging, f))
        except OSError:
            pass


def _archive_drop_staging_dir(ctx):
    """成功时删掉自己的 staging 目录（含 journal.json）；失败/被 kill 留着作证据。"""
    staging_dir = ctx.rel(".staging", f"archive-tx-{os.getpid()}")
    if os.path.isdir(staging_dir):
        for f in os.listdir(staging_dir):
            try:
                os.unlink(os.path.join(staging_dir, f))
            except OSError:
                pass
        try:
            os.rmdir(staging_dir)
        except OSError:
            pass


def _archive_report(ctx, num, digest, words, items, done, m, entry, log_errs, tx_cleaned):
    """归档完成后的输出：payload / 人话 + 本章该收没收的伏笔提醒。"""
    step_n = _batch_step(ctx.cfg)     # 批长：下面「批历史未验收」的提示要用
    payload = {
        "status": "completed",
        "chapter": num,
        "words": words,
        "sha256": digest[:16],
        "steps_done": done,
        "warnings": [i["code"] for i in items if i["severity"] == "warn"],
    }
    if tx_cleaned:
        payload["tx_cleaned"] = [c["dir"] for c in tx_cleaned]
    # 存量书的批历史不追溯：g3 还是空、而已经写过一整批以上时，把这句话说出来，
    # 免得用户以为「没被拦」等于「批已验收」。
    g3_obj = (m.get("gates") or {}).get("g3") if isinstance(m.get("gates"), dict) else None
    hist_hint = ""
    if not isinstance(g3_obj, dict) and num - 1 >= step_n:
        done_to = ((num - 1) // step_n) * step_n
        hist_hint = f"注意：第 1–{done_to} 章所属批次从未验收，下次批末请一并确认\n"
    human = (
        f"已完成 · archive 第 {num} 章\n"
        f"字数 {words}，sha256 {digest[:16]}…\n"
        f"事务 {len(done)}/{len(TX_STEPS)} 步：{' → '.join(done)}\n"
        + hist_hint
        + (f"! 第 {num} 章不属于任何已定义的卷（volume_no=0）。"
           f"在 outline/volumes.json 补上覆盖这一章的卷，再跑 rebuild 修正\n"
           if entry.get("volume_no") == 0 else "")
        + (f"提示 {len(payload['warnings'])} 项：{', '.join(payload['warnings'])}\n"
           if payload["warnings"] else "")
        + ("注意：facts.delta_ok=false，本章还没提取事实。跑 `facts --chapter N --import` 补上"
           if not _has_delta(ctx, num) else "事实已提取，四写点齐")
    )
    if log_errs:
        payload["log_error"] = "；".join(log_errs)
        human += f"\n! 留痕失败：{'；'.join(log_errs)}，本次放行未记账"

    # 归档即定稿：本章计划该收的伏笔，一看就知道收没收。
    # 不等 doctor，写到这一章当场报，免得晚一章才发现。
    try:
        fs_obj = read_json(ctx.rel("facts", "foreshadow.json"), {"items": []}) or {"items": []}
        due = [f for f in (fs_obj.get("items") or [])
               if f.get("plan_resolve") == num and f.get("status") == "open"]
        if due:
            d_now = read_json(ctx.rel("facts", "delta", f"CN-{num:03d}.json"), {}) or {}
            # 结论条目有两种写法（裸串 / 带证据对象），取 ID 再比
            done_ids = {i for i in (_ev_id(x) for x in (d_now.get("resolved_foreshadow") or [])) if i}
            missed = [f["id"] for f in due if f["id"] not in done_ids]
            if missed:
                human += (f"\n! 第 {num} 章计划收 {len(due)} 条伏笔，"
                          f"还有 {len(missed)} 条没标收：{missed}。\n"
                          f"  三条路，选一条：\n"
                          f"    收——正文真写了，把 ID 填进 delta 的 resolved_foreshadow\n"
                          f"    推——这章不收，把 plan_resolve 改到能收的那章\n"
                          f"    弃——这条线不要了，标 abandoned 并写理由\n"
                          f"  别为了消这条提示直接标收：标了但正文没写，会被查出来，\n"
                          f"  而且下一章的 context 会以为这条已经收掉，不再提醒你。")
                payload.setdefault("foreshadow_due_unresolved", missed)
    except (OSError, ValueError, TypeError, KeyError) as e_fs:
        # 辅助提示失败不该让归档失败，但也不能静默——打到 stderr 留痕
        print(f"! 伏笔欠收检查跳过：{type(e_fs).__name__}: {e_fs}", file=sys.stderr)
    return emit(ctx, payload, human, EXIT_WARN if log_errs else EXIT_OK)



def _has_delta(ctx, num):
    """本章是否已有非空的事实 delta（只决定 facts.delta_ok；summary.dirty 表达的是正文漂移）。"""
    d = read_json(ctx.rel("facts", "delta", f"CN-{num:03d}.json"), None)
    return bool(d and (d.get("changes") or []))


def _volume_of(m, num):
    for v in m["volumes"]:
        if v["chapter_from"] <= num <= v["chapter_to"]:
            return v["volume_no"]
    return 0


def _write_metrics(ctx, m):
    """把写作度量重算并落到 metrics/metrics.json（P0-3a：全库唯一写点）。

    只统计 status=ok 且未 void 的章——口径与 g3 / complete 一致，算的是「定稿的字」。
    totals.words 就是这些章 manifest.chapter_file.words 之和，不另数一遍正文：
    两套字数口径迟早会对不上。旧文件里的其它键（如规格预留的 volumes）原样保留。
    """
    chs = []
    for c in sorted((x for x in (m.get("chapters") or []) if isinstance(x, dict)),
                    key=lambda x: _int_or(x.get("chapter"))):
        if c.get("status") != "ok" or _is_void(c):
            continue
        chs.append({"chapter": _int_or(c.get("chapter")),
                    "volume_no": _int_or(c.get("volume_no")),
                    "display_index": c.get("display_index"),
                    "status": "ok",
                    "words": _int_or((c.get("chapter_file") or {}).get("words"))})
    total = sum(x["words"] for x in chs)
    kept = {}
    try:
        old = read_json(ctx.rel("metrics", "metrics.json"), None)
    except (OSError, ValueError):
        old = None        # 旧文件坏了就当没有：度量是派生数据，重算即可，不拦归档
    if isinstance(old, dict):
        kept = {k: v for k, v in old.items()
                if k not in ("note", "updated_at", "chapters", "totals")}
    out = {"note": "写作统计。由 archive 成功后自动重算写入（唯一写点），手改会被下次归档覆盖",
           "updated_at": now_iso(),
           "chapters": chs,
           "totals": {"chapters": len(chs), "words": total,
                      "avg_words": int(round(total / len(chs))) if chs else 0}}
    out.update(kept)
    atomic_write_json(ctx.rel("metrics", "metrics.json"), out)
    return out


# ---------------- export ----------------

# 控制字符也替换（P1-19）：\x00-\x1f/\x7f 进文件名之后，终端里看不见、清理脚本里能出错
_EXPORT_BAD_CHARS = re.compile(r'[/\\:*?"<>|\x00-\x1f\x7f]')


def _safe_export_filename(name, label="名称", strict=True) -> str:
    """把书名/卷名/章标题收敛成安全文件名：非法字符换 `_`、去首尾空白与点、截 60 字。

    含 `..` 的处理分两种，因为两者的越界风险不一样：
      strict=True （书名、卷名）：直接抛 E_PATH_ESCAPE。正经书名里不会出现 `..`，
        出现了就是想越界，宁可让导出失败也别把文件写到书目录外。
      strict=False（章节标题）：`..` 换成 `_`，不报错。章标题前面永远带着
        `第NN章_` 前缀，`..` 已经被前缀吃掉了，逃不出导出目录；为它把整本导出
        拦掉不划算（一个错标题不该让整本书导不出来）。
    """
    raw = str(name or "")
    if ".." in raw:
        if strict:
            raise config.ConfigError(
                "E_PATH_ESCAPE",
                f"✗ {label} `{raw}` 含 `..`，拼出的导出文件名会越出书目录。"
                f"请把{label}改成纯书名或拼音",
            )
        raw = raw.replace("..", "_")
    cleaned = _EXPORT_BAD_CHARS.sub("_", raw).strip(" .\t\r\n")
    cleaned = cleaned[:60].strip(" .\t\r\n")
    return cleaned or "未命名"


def _display_no(c) -> int:
    """导出用的展示号：display_index 缺/null 时兜底用物理章号（P1-6）。

    排序与命名都调它，口径统一。display_index 只可能是「手改 manifest / 迁移半途」
    才会是 null（rebuild 会重编），兜底只求不崩、不跳章，不去改文件。
    """
    di = c.get("display_index") if isinstance(c, dict) else None
    if isinstance(di, int) and not isinstance(di, bool):
        return di
    return _int_or(c.get("chapter")) if isinstance(c, dict) else 0


def cmd_export(args, ctx):
    tok = state.acquire(ctx.book_dir, "read", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        dirty = [c for c in m["chapters"] if c.get("status") == "dirty"]
        if dirty:
            nums = ", ".join(str(c["chapter"]) for c in dirty)
            return emit(ctx, {"error": "E_DIRTY", "chapters": [c["chapter"] for c in dirty]},
                        f"✗ 存在 {len(dirty)} 个脏章（正文已改、派生未重建），拒绝导出。\n  对每章跑 `archive --chapter N --force` 重建派生，或用 `rebuild` 看清单"
                        f"第 {nums} 章请先 **archive** 重新归档（不是 rebuild，rebuild 只负责标脏）",
                        EXIT_BLOCK)

        # 导出前必须机检清零：带着阻断项出去，读者会看到时间倒退这类硬伤
        blocked_chs = []
        for c in m["chapters"]:
            if c.get("status") != "ok":
                continue
            fp4 = ctx.rel("chapters", f"CN-{c['chapter']:03d}.md")
            if not os.path.exists(fp4):
                continue
            try:
                _v4, _it4, _w4 = _run_check(ctx, strip_md_title(read_text(fp4)), c["chapter"])
                blk = [x["code"] for x in _it4 if x.get("severity") == "block"]
                if blk:
                    blocked_chs.append((c["chapter"], blk))
            except (OSError, ValueError, TypeError, KeyError) as e_ex:
                # 某一章机检跑不动，也算这一章「没通过」——不能因为异常就放过
                print(f"! 第 {c['chapter']} 章机检跳过：{type(e_ex).__name__}: {e_ex}",
                      file=sys.stderr)
                blocked_chs.append((c["chapter"], [f"CHECK_ERROR:{type(e_ex).__name__}"]))
        if blocked_chs:
            det = "；".join(f"第 {n} 章 {','.join(codes)}" for n, codes in blocked_chs[:5])
            return emit(ctx, {"error": "E_CHECK_BLOCKED",
                              "blocked": [{"chapter": n, "codes": c} for n, c in blocked_chs]},
                        f"✗ {len(blocked_chs)} 章机检不通过，拒绝导出：{det}\n"
                        f"  这些是硬伤（时间倒退、已死角色出场、字数不足等），改到清零再导",
                        EXIT_BLOCK)

        # 伏笔结构硬校验：并进一个已放弃的伏笔 = 那几条线索被静默删除。
        # 这条不接受、不提醒，直接拒。
        try:
            fs_all = read_json(ctx.rel("facts", "foreshadow.json"), {"items": []}) or {"items": []}
            items_fs = fs_all.get("items") or []
            byid = {x.get("id"): x for x in items_fs}
            dead = {}
            bad_reason = []
            for x in items_fs:
                if x.get("status") != "abandoned":
                    continue
                r = x.get("abandon_reason") or ""
                if not r.strip():
                    bad_reason.append(x.get("id"))
                    continue
                m3 = re.search(r"并入(FS-\d+)", r)
                if m3:
                    t = byid.get(m3.group(1))
                    if t and t.get("status") == "abandoned":
                        dead.setdefault(m3.group(1), []).append(x.get("id"))
            if dead:
                det = "；".join(f"{t}（已放弃）← {v}" for t, v in list(dead.items())[:3])
                return emit(ctx, {"error": "E_FORESHADOW_MERGED_INTO_DEAD",
                                  "targets": {k: v for k, v in dead.items()}},
                            f"✗ {sum(len(v) for v in dead.values())} 条伏笔并进了一个自己也标了放弃的伏笔，"
                            f"等于这些线索被删掉：{det}\n"
                            f"  并到一个还活着的伏笔上，或者单独保留。这条不允许绕过",
                            EXIT_BLOCK)
            if bad_reason:
                return emit(ctx, {"error": "E_FORESHADOW_NO_REASON", "items": bad_reason[:8]},
                            f"✗ {len(bad_reason)} 条伏笔标了放弃但没写理由：{bad_reason[:6]}。"
                            f"放弃一条线索要写清为什么不写了", EXIT_BLOCK)
        except (OSError, ValueError, TypeError, KeyError) as e_fs2:
            # 伏笔台账读不了，硬校验跑不动。不能静默放行——导出会被当没查过。
            return emit(ctx, {"error": "E_FORESHADOW_UNREADABLE"},
                        f"✗ 伏笔台账读不了（{type(e_fs2).__name__}: {e_fs2}），"
                        f"「并进死伏笔」这条硬校验没跑。修好 foreshadow.json 再导出",
                        EXIT_ERR)

        live = [c for c in m["chapters"] if not c.get("void") and c.get("status") in ("ok", "dirty")]
        skipped = [c["chapter"] for c in m["chapters"]
                   if not c.get("void") and c.get("status") not in ("ok", "dirty")]
        if not live:
            return emit(ctx, {"error": "E_NOT_FOUND"},
                        "✗ 没有可导出的章。请先 archive 至少一章", EXIT_ERR)
        live.sort(key=_display_no)     # display_index 为 null 时按物理章号兜底，不抛 TypeError

        # 导出目标目录必须落在书目录内：`--out /tmp/abs` 与 `--out ../x` 一律拒，
        # 别把整本书的 txt 写到书外的任意位置
        out_dir = config.safe_join(ctx.book_dir, getattr(args, "out", None) or "export")
        # 书名要进导出文件命名契约，先净化校验；含 `..` 直接拒（在任何写盘之前）。
        # 结果目前不进任何文件名（全书.txt 是固定名），但校验必须在——留成裸调用是有意的：
        # 书名带 `..` 的书就该在写盘之前被拦。别把它「优化」掉（P2-12）。
        _safe_export_filename(ctx.cfg.get("title"), "书名")
        if args.format and args.format != "txt":
            return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                        f"✗ 暂只支持 --format txt，收到 `{args.format}`。请改用 txt", EXIT_ERR)
        fmt_name = ctx.cfg.get("filename_format") or "第{idx:02d}章_{title}.txt"
        fmt_title = ctx.cfg.get("export_format") or "第{idx}章 {title}"

        vol_map = {v["volume_no"]: v for v in m["volumes"]}
        # 卷名进文件名，先净化（`第1卷/上` → `第1卷_上`），同样在写盘之前定好
        vol_fname = {}
        for v in m["volumes"]:
            vol_fname[v["volume_no"]] = _safe_export_filename(
                f"第{v['volume_no']:02d}卷_{v.get('title', '')}", "卷名") + ".txt"
        per_chapter, missing = [], []
        whole = []
        vol_lines = {}
        unassigned = []

        for c in live:
            # 展示号兜底：null 时用物理章号（见 _display_no），命名与排序同一口径
            idx = _display_no(c)
            title = c.get("title_snapshot") or f"第{c['chapter']}章"
            src = ctx.rel("chapters", f"CN-{c['chapter']:03d}.md")
            if not os.path.exists(src):
                missing.append(c["chapter"])
                continue
            body = strip_md_title(read_text(src)).strip()
            head = fmt_title.format(idx=idx, title=title)
            text = f"{head}\n\n{body}\n"

            # 章标题也进文件名：`a/b..c章` 不净化会在 分章/ 下建出子目录。
            # strict=False —— `..` 换 `_` 而不拦整本导出（见 _safe_export_filename）
            name = _safe_export_filename(
                fmt_name.format(idx=idx, title=title, chapter=c["chapter"]),
                "章标题", strict=False)
            atomic_write(os.path.join(out_dir, "分章", name), text)
            per_chapter.append({"chapter": c["chapter"], "display_index": idx, "file": name,
                                "words": (c.get("chapter_file") or {}).get("words")})

            whole.append(text)
            v = vol_map.get(c.get("volume_no"))
            if v:
                vol_lines.setdefault(v["volume_no"], []).append(text)
            else:
                unassigned.append(text)   # 不属于任何卷的章，单独出，不静默丢

        atomic_write(os.path.join(out_dir, "全书.txt"), "\n".join(whole))

        vols_written = []
        if args.by_volume:
            for vno, lines in vol_lines.items():
                fname = vol_fname[vno]
                atomic_write(os.path.join(out_dir, "分卷", fname), "\n".join(lines))
                vols_written.append(fname)
            if unassigned:
                fname = "未分卷.txt"
                atomic_write(os.path.join(out_dir, "分卷", fname), "\n".join(unassigned))
                vols_written.append(f"{fname}（{len(unassigned)} 章未归入任何卷）")
    finally:
        state.release(tok)

    payload = {
        "status": "partial" if (missing or skipped) else "completed",
        "skipped": skipped,
        "chapters": len(per_chapter),
        "files": [f"分章/{p['file']}" for p in per_chapter] + ["全书.txt"] + [f"分卷/{v}" for v in vols_written],
        "missing": missing,
    }
    lines = [f"{'部分完成' if missing else '已完成'} · export：{len(per_chapter)} 章，"
             f"全书 {sum(len(x) for x in whole)} 字符"]
    if vols_written:
        lines.append(f"分卷 {len(vols_written)} 个：{', '.join(vols_written)}")
    if missing:
        lines.append(f"跳过 {len(missing)} 章（正文缺失）：{missing}")
    if skipped:
        lines.append(f"! 有 {len(skipped)} 章状态异常被排除：{skipped}。"
                     f"用 doctor 查原因，或 set 恢复到 ok")
    lines.append("下一步：把 分章/ 里的 txt 逐章粘贴到平台后台")
    return emit(ctx, payload, "\n".join(lines), EXIT_WARN if missing else EXIT_OK)


# ---------------- rebuild ----------------

def cmd_rebuild(args, ctx):
    """让 manifest 与磁盘对齐：重算 hash/字数、标脏、重建缺失派生空壳、重算卷统计。

    注意：rebuild 不能消除 dirty——它只是把「正文变了」这件事如实标出来。
    真正让书回到可导出状态的是重新 archive。
    """
    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    actions = []
    skipped_files = []
    try:
        m = state.load(ctx.book_dir)
        chap_dir = ctx.rel("chapters")
        on_disk = {}
        if os.path.isdir(chap_dir):
            for f in sorted(os.listdir(chap_dir)):
                if not (f.startswith("CN-") and f.endswith(".md")):
                    continue
                if not re.fullmatch(r"CN-\d{3,4}\.md", f):
                    skipped_files.append(f)   # 文件名不合规：不静默吞，最后报出来
                    continue
                on_disk[int(f[3:].split(".")[0])] = os.path.join(chap_dir, f)

        # 1. 已登记的章：核对 hash 与字数
        for c in m["chapters"]:
            num = c["chapter"]
            fp = on_disk.get(num)
            if not fp:
                if c.get("status") != "orphan":
                    actions.append({"chapter": num, "action": "mark_orphan",
                                    "detail": "正文文件不存在"})
                    if not args.dry_run:
                        c["status"] = "orphan"
                continue
            digest = sha256_file(fp)
            body = strip_md_title(read_text(fp))
            words = count_words(body, ctx.cfg.get("word_count_mode"))
            rec = c.get("chapter_file") or {}
            if rec.get("sha256") and rec["sha256"] != digest:
                actions.append({"chapter": num, "action": "mark_dirty",
                                "detail": f"正文已改（{rec.get('words')} → {words} 字）"})
                if not args.dry_run:
                    c["status"] = "dirty"
                    c["chapter_file"] = {"sha256": digest,
                                         "size": os.path.getsize(fp), "words": words}
                    if c.get("published_version"):
                        c.setdefault("revised_at", now_iso())
            elif not rec.get("sha256"):
                actions.append({"chapter": num, "action": "fill_meta",
                                "detail": "补录 hash 与字数"})
                if not args.dry_run:
                    c["chapter_file"] = {"sha256": digest,
                                         "size": os.path.getsize(fp), "words": words}

        # 2. 磁盘有、manifest 没有的章：只报告，不自动登记（需人工确认）
        known = {c["chapter"] for c in m["chapters"]}
        for num in on_disk:
            if num not in known:
                actions.append({"chapter": num, "action": "unregistered",
                                "detail": "文件存在但未登记，需你确认后 archive"})

        # 3. 重建缺失的派生空壳（只补缺，不覆盖已有）
        if not args.dry_run:
            for c in m["chapters"]:
                num = c["chapter"]
                sm = ctx.rel("summaries", f"CN-{num:03d}.md")
                if not os.path.exists(sm):
                    atomic_write(sm, f"# 第 {num} 章摘要\n\n（尚未生成，仅占位）\n")
                    actions.append({"chapter": num, "action": "create_summary_stub",
                                    "detail": "摘要骨架"})
                dl = ctx.rel("facts", "delta", f"CN-{num:03d}.json")
                if not os.path.exists(dl):
                    atomic_write_json(dl, {"chapter": num, "changes": [], "note": "未提取事实"})
                    actions.append({"chapter": num, "action": "create_delta_stub",
                                    "detail": "delta 骨架"})

            # 3.5 重编展示号：void 为 null，其余按物理号顺序连续
            seq = 0
            for c in sorted(m["chapters"], key=lambda x: x["chapter"]):
                if c.get("void") or c.get("status") == "void":
                    if c.get("display_index") is not None:
                        actions.append({"chapter": c["chapter"], "action": "clear_display",
                                        "detail": f"void 章展示号 {c['display_index']} → null"})
                        c["display_index"] = None
                else:
                    seq += 1
                    if c.get("display_index") != seq:
                        actions.append({"chapter": c["chapter"], "action": "renumber_display",
                                        "detail": f"展示号 {c.get('display_index')} → {seq}"})
                        c["display_index"] = seq

            # 4. 重算卷统计与末尾指针
            for v in m["volumes"]:
                v["chapter_count"] = sum(
                    1 for c in m["chapters"] if not c.get("void")
                    and c["volume_no"] == v["volume_no"] and c["status"] == "ok")
            live = [c["chapter"] for c in m["chapters"] if not c.get("void")]
            m["meta"]["last_live_chapter"] = max(live) if live else 0
            m["meta"]["last_display_index"] = max(
                [c["display_index"] for c in m["chapters"]
                 if c.get("display_index") is not None] or [0])
            state.save(ctx.book_dir, m)
    finally:
        state.release(tok)

    if not actions and not skipped_files:
        return emit(ctx, {"status": "completed", "actions": []},
                    "已完成 · rebuild：状态与磁盘一致，无动作", EXIT_OK)
    if not actions and skipped_files:
        return emit(ctx, {"status": "partial", "actions": [], "skipped_files": skipped_files},
                    f"! rebuild：正文都已登记，但有 {len(skipped_files)} 个文件名不合规：\n  "
                    + "\n  ".join(skipped_files[:8])
                    + "\n  应为 CN-001.md（号补零到三位），改名后重跑",
                    EXIT_WARN)

    dirty_n = sum(1 for a in actions if a["action"] == "mark_dirty")
    pend = sum(1 for a in actions if a["action"] in ("unregistered", "mark_orphan"))
    lines = [f"{'预演' if args.dry_run else '已完成'} · rebuild：{len(actions)} 项动作"]
    for a in actions:
        lines.append(f"  第 {a['chapter']} 章 [{a['action']}] {a['detail']}")
    if dirty_n:
        lines.append(f"下一步：{dirty_n} 个脏章需重新 archive 才能导出")
    if pend:
        lines.append(f"注意：{pend} 项需你确认（未登记 / 正文缺失）")
    if skipped_files:
        lines.append(f"! {len(skipped_files)} 个文件名不合规，没被识别：{skipped_files[:6]}"
                     f"（应为 CN-001.md）")
    return emit(ctx, {"status": "partial" if (pend or skipped_files) else "completed",
                      "dry_run": args.dry_run, "actions": actions,
                      "skipped_files": skipped_files},
                "\n".join(lines), EXIT_WARN)


# ---------------- set ----------------

def cmd_set(args, ctx):
    """改章状态，或确认 / 回退四道闸门。

    两条互斥的路：`--chapter/--status` 改一章的状态，`--gate` 动闸门。
    混着给会让人分不清「这命令到底改了哪样」，所以一律拒绝。
    """
    gate = getattr(args, "gate", None)
    if gate:
        bad_note = _bad_note(getattr(args, "note", None), "闸门")
        if bad_note:
            return emit(ctx, {"error": "E_SCHEMA_RANGE"}, bad_note, EXIT_ERR)
        if args.chapter is not None or args.status is not None:
            return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                        "✗ `--gate` 不能和 `--chapter`/`--status` 一起用：一次只做一件事。\n"
                        "  确认闸门：set --gate g1 --confirm\n"
                        "  改章状态：set --chapter 5 --status dirty", EXIT_ERR)
        if args.confirm and args.reset:
            return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                        "✗ `--confirm` 与 `--reset` 只能二选一。"
                        "确认是放行（并校验判据），回退是清空（连带清下游闸门）", EXIT_ERR)
        if not args.confirm and not args.reset:
            return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                        f"✗ `--gate {gate}` 没说要做确认还是回退。\n"
                        f"  放行：set --gate {gate} --confirm\n"
                        f"  回退：set --gate {gate} --reset（会连带清下游闸门，已有章不受影响）",
                        EXIT_ERR)
        # `--to` 是 g3 的批次区间，`--backfill` 是 g3 的「事实未抽」欠账记账。
        # g0/g1/g2 没有这两样东西：带着它们确认，参数会被静默吞掉，让人以为生效了（P1-4）。
        if gate != "g3" and (args.to is not None or getattr(args, "backfill", False)):
            return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                        f"✗ `--to` / `--backfill` 只对 g3 有效，闸门 {GATE_NAMES[gate]} 不收这两个参数。\n"
                        f"  它们描述的是 g3 的批次区间（--to N）与「事实未抽」欠账（--backfill），\n"
                        f"  {GATE_NAMES[gate]} 的判据里没有区间、也没有 delta 欠账。去掉它们再跑：\n"
                        f"  set --gate {gate} --confirm", EXIT_ERR)
        tok = state.acquire(ctx.book_dir, "write", blocking=True)
        try:
            m = state.load(ctx.book_dir)
            gates = m.get("gates")
            if not isinstance(gates, dict):
                gates = {"g0": None, "g1": None, "g2": None, "g3": None}
                m["gates"] = gates
            if args.reset:
                return _reset_gate(ctx, m, gates, gate, args)
            return _confirm_gate(ctx, m, gates, gate, args)
        finally:
            state.release(tok)

    if args.note is not None or args.to is not None or getattr(args, "backfill", False):
        return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                    "✗ `--note` / `--to` / `--backfill` 只对 `--gate` 有效。\n"
                    "  确认闸门时用：set --gate g3 --confirm --to 20 --note \"第 11–20 章验收通过\"\n"
                    "  改章状态只需要 --chapter 与 --status", EXIT_ERR)
    if args.chapter is None or args.status is None:
        return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                    "✗ 缺参数：要么 `--chapter N --status S`，要么 `--gate g0..g3 --confirm|--reset`。\n"
                    "  例如：set --chapter 5 --status dirty\n"
                    "  例如：set --gate g1 --confirm", EXIT_ERR)

    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        target = next((c for c in m["chapters"] if c["chapter"] == args.chapter), None)
        if not target:
            return emit(ctx, {"error": "E_NOT_FOUND"},
                        f"✗ 第 {args.chapter} 章不在 manifest 里。请先 archive 建立记录", EXIT_ERR)
        old = target.get("status")
        target["status"] = args.status
        if args.status == "void":
            target["void"] = True
            target["display_index"] = None
        elif old == "void":
            target["void"] = False
            # 展示号交给 rebuild 统一重编
        state.save(ctx.book_dir, m)
    finally:
        state.release(tok)

    payload = {"chapter": args.chapter, "from": old, "to": args.status}
    extra = ""
    if args.status == "void" or old == "void":
        extra = "\n提示：展示号已变，请跑一次 rebuild 重编"
    return emit(ctx, payload,
                f"已完成 · 第 {args.chapter} 章状态 {old} → {args.status}" + extra, EXIT_OK)


def _reset_gate(ctx, m, gates, gate, args):
    """回退：清该键与下游键。已是 null 则幂等退出 0，不写日志。"""
    keys = GATE_DOWNSTREAM[gate]
    before = {k: gates.get(k) for k in keys}
    cleared = [k for k in keys if before[k] is not None]
    if not cleared:
        return emit(ctx, {"status": "nochange", "gate": gate, "cleared": []},
                    f"已完成 · 闸门 {GATE_NAMES[gate]} 本来就是未确认，没改动（幂等）", EXIT_OK)
    for k in cleared:
        gates[k] = None
    m["gates"] = gates
    state.save(ctx.book_dir, m)
    at_txt, note = now_iso(), str(args.note or "")
    log_errs = []
    for k in cleared:
        prev_obj = before[k] if isinstance(before[k], dict) else {}
        rec = {"at": at_txt, "gate": k, "action": "reset", "by": "user",
               "note": note, "prev": prev_obj.get("confirmed_at"),
               "manifest_updated_at": m.get("updated_at")}
        if k == "g2" and prev_obj.get("volume") is not None:
            rec["volume"] = prev_obj.get("volume")
        if k == "g3":
            for f in ("batch", "from", "to"):
                if prev_obj.get(f) is not None:
                    rec[f] = prev_obj.get(f)
        e = _append_log(ctx, "gates.jsonl", rec)
        if e:
            log_errs.append(e)
    payload = {"status": "reset", "gate": gate, "cleared": cleared}
    human = (f"已完成 · 闸门 {GATE_NAMES[gate]} 已回退，连带清空：{', '.join(cleared)}\n"
             f"已有章不受影响（正文、章记录都没动）。下一章写之前要重过："
             f"{' → '.join(keys)}")
    if log_errs:
        payload["log_error"] = "；".join(log_errs)
        human += f"\n! 留痕失败：{'；'.join(log_errs)}，本次回退未记账"
    return emit(ctx, payload, human, EXIT_WARN if log_errs else EXIT_OK)


def _confirm_gate(ctx, m, gates, gate, args):
    """确认一道闸门：逐条校验判据 → 不满足就退 2，满足才落 manifest + 日志。"""
    cfg = ctx.cfg
    note = str(args.note or "")
    extra = ""
    void_skipped = []      # 只有 g3 会填：区间内被作废的章号
    if gate == "g0":
        checks = _checks_g0(ctx, cfg)
        fails = [k for k, v in sorted(checks.items()) if not v]
        obj = {"checks": checks}
    elif gate == "g1":
        checks = _checks_g1(ctx, m)
        fails = [k for k, v in sorted(checks.items()) if not v]
        obj = {"checks": checks}
    elif gate == "g2":
        checks, vol_no, soft_note = _checks_g2(ctx, m)
        first = _is_first_book(m)
        # G2-6 只在存量书降级为软判据；新书仍是硬判据
        fails = [k for k, v in sorted(checks.items())
                 if not v and not (k == "G2-6" and not first)]
        if not first and not checks.get("G2-6"):
            note = (note + "；" if note else "") + soft_note
            extra = ("\n! 终极悬念未落账，后续需补：在 facts/foreshadow.json 加一条 "
                     "thread_type=ultimate、planted_chapter=1 的条目。这条只记在 g2.note "
                     "与 logs/gates.jsonl 里，不拦住你往下写")
        obj = {"volume": vol_no, "checks": checks}
    else:   # g3
        checks, frm, to, batch, bad, void_skipped = _checks_g3(ctx, cfg, m, args.to)
        fails = [k for k, v in sorted(checks.items()) if not v]
        if to < 1:
            extra = ("\n  还没有可验收的批次：先写完第一批（第 1–N 章）再确认。"
                     "一批都没归档就盖 g3，等于把验收这道闸门作废")
        elif bad:
            extra = f"\n  区间内有脏章/未完成章：{bad[:10]}" + \
                    (f"，另有 {len(bad) - 10} 章" if len(bad) > 10 else "")
        elif to >= frm and len(void_skipped) == (to - frm + 1):
            # 整批全 void：expected 是空集，`bool(expected)` 让 G3-4 不过。
            # 说清楚「不是漏章，是整批作废了」，并给出唯一出路。
            extra = ("\n  区间内全部作废，没有可验收的章；"
                     "先把至少一章恢复到 status=ok（set --chapter N --status ok 再 archive）再确认")
        if void_skipped:
            extra += (f"\n  区间内 {len(void_skipped)} 章已作废（void），不参与验收："
                      f"{void_skipped[:10]}"
                      + (f"，另有 {len(void_skipped) - 10} 章" if len(void_skipped) > 10 else ""))
        obj = {"batch": batch, "from": frm, "to": to, "checks": checks}

    # g3 的「事实未抽」欠账：判据不看 delta_ok（看了就是 P0-1 死锁），但确认成功时
    # 必须留下痕迹——不带 --backfill 就提醒一句（不阻断），带了就记账放行。
    backfilled, backfill_warn = [], ""
    if gate == "g3" and not fails:
        pend = sorted({_int_or(c.get("chapter")) for c in (m.get("chapters") or [])
                       if isinstance(c, dict) and frm <= _int_or(c.get("chapter")) <= to
                       and not c.get("void")
                       and (c.get("facts") or {}).get("delta_ok") is False})
        if getattr(args, "backfill", False):
            backfilled = [{"chapter": n,
                           "reason": "facts.delta_ok=false（事实未抽取的存量欠账，验收放行并记账）"}
                          for n in pend]
        elif pend:
            backfill_warn = (
                f"\n  注意：区间内 {len(pend)} 章事实未抽（第 {pend[:10]} 章"
                + (f"，另有 {len(pend) - 10} 章" if len(pend) > 10 else "")
                + "）。验收判据不看这一项，但 `complete` 会拦。\n"
                  "  补法：抽完 delta 跑 `facts --merge`；存量欠账一时补不完，"
                  "可加 `--backfill` 记账放行（判据不放宽）")

    if fails:
        lines = [f"✗ 闸门 {GATE_NAMES[gate]} 的判据有 {len(fails)} 条没过，不能确认："]
        for k in fails:
            lines.append(f"  {k} {CRITERIA_LABEL.get(k, '')}")
        lines.append("  补齐对应文件后再跑同一条命令；判据逐条可验，不靠感觉")
        return emit(ctx, {"error": "E_GATE_UNCONFIRMED", "gate": gate,
                          "checks": checks, "failed": fails},
                    "\n".join(lines) + extra, EXIT_BLOCK)

    prev_obj = gates.get(gate)
    prev_at = prev_obj.get("confirmed_at") if isinstance(prev_obj, dict) else None
    # 按契约 §4.1 示例的字段顺序落盘：confirmed_at → by → note →（volume）→
    # （batch/from/to）→ checks。JSON 键序无语义，但人读 manifest 时顺序一致更好核。
    ordered = {"confirmed_at": now_iso(), "by": "user"}
    if note:
        # note 恒为字符串（P1-8）：以前 --backfill 时会变成 {"text":…, "backfilled":[…]}，
        # 同一个字段两种类型，下游（人看 manifest / 脚本读 note）全得先判类型。
        ordered["note"] = note
    if gate == "g3" and backfilled:
        # 记账明细另放独立键：判据没放宽，但「这批里有事实没抽的章」必须留在 manifest 上。
        ordered["backfilled"] = backfilled
    if gate == "g2":
        ordered["volume"] = obj["volume"]
    if gate == "g3":
        ordered["batch"] = obj["batch"]
        ordered["from"] = obj["from"]
        ordered["to"] = obj["to"]
        if void_skipped:
            # 只在本批真有 void 章时写这个键：没作废章的批次不出现空数组噪音。
            ordered["void_skipped"] = void_skipped
    ordered["checks"] = obj["checks"]
    # 批次台账回填（P0-3b）：验收真正过了才盖章，时间戳与 gates.g3.confirmed_at 同源。
    batches_confirmed, batch_added = [], False
    if gate == "g3":
        batches_confirmed, batch_added = _stamp_batches(m, frm, to, ordered["confirmed_at"])
    obj = ordered
    gates[gate] = obj
    m["gates"] = gates
    state.save(ctx.book_dir, m)

    action = "reconfirm" if prev_at else "confirm"
    rec = {"at": obj["confirmed_at"], "gate": gate, "action": action, "by": "user",
           "note": note, "prev": prev_at, "manifest_updated_at": m.get("updated_at")}
    if gate == "g2":
        rec["volume"] = obj.get("volume")
    if gate == "g3":
        for f in ("batch", "from", "to"):
            rec[f] = obj.get(f)
    log_err = _append_log(ctx, "gates.jsonl", rec)
    # --backfill 单独一行：与「确认」分开记，回查时一眼能看出这批是记账放行的
    backfill_errs = []
    if gate == "g3" and backfilled:
        e = _append_log(ctx, "gates.jsonl", {
            "at": obj["confirmed_at"], "gate": "g3", "action": "backfill", "by": "user",
            "note": note, "prev": prev_at, "from": frm, "to": to, "batch": batch,
            "chapters": [b["chapter"] for b in backfilled],
            "reason": "facts.delta_ok=false（事实未抽取，验收判据未放宽）",
            "manifest_updated_at": m.get("updated_at"),
        })
        if e:
            backfill_errs.append(e)
    # 本批跳过了多少作废章，单独记一行：验收记录里能查到「这批为什么不是整段连续」
    void_errs = []
    if gate == "g3" and void_skipped:
        e = _append_log(ctx, "gates.jsonl", {
            "at": obj["confirmed_at"], "gate": "g3", "action": "void_skipped", "by": "user",
            "note": note, "prev": prev_at, "from": frm, "to": to, "batch": batch,
            "chapters": void_skipped,
            "reason": "区间内作废章（void）不参与 g3 验收，已从期望章号中扣除",
            "manifest_updated_at": m.get("updated_at"),
        })
        if e:
            void_errs.append(e)

    ok_n = sum(1 for v in checks.values() if v)
    payload = {"gate": gate, "action": action, "confirmed_at": obj["confirmed_at"],
               "checks": checks, "passed": ok_n, "total": len(checks)}
    if gate == "g2":
        payload["volume"] = obj.get("volume")
    if gate == "g3":
        for f in ("batch", "from", "to"):
            payload[f] = obj.get(f)
        if backfilled:
            payload["backfilled"] = [b["chapter"] for b in backfilled]
        if void_skipped:
            payload["void_skipped"] = void_skipped
        if batches_confirmed:
            payload["batches_confirmed"] = [f"{a}-{b}" for a, b in batches_confirmed]
            payload["batch_added"] = batch_added
    human = (f"已完成 · 闸门 {GATE_NAMES[gate]} 已{'重新' if prev_at else ''}确认\n"
             f"判据 {ok_n}/{len(checks)} 通过："
             + " ".join(f"{k}{'✓' if v else '✗'}" for k, v in sorted(checks.items())) + "\n"
             f"写入 chapters/.manifest.json 的 gates.{gate}；留痕 logs/gates.jsonl")
    if gate == "g2":
        human += f"\n覆盖卷：第 {obj.get('volume')} 卷"
    if gate == "g3":
        human += f"\n覆盖区间：第 {obj.get('from')}–{obj.get('to')} 章（第 {obj.get('batch')} 批）"
    if backfilled:
        human += (f"\n已记账放行 {len(backfilled)} 章「事实未抽」欠账："
                  f"{[b['chapter'] for b in backfilled][:10]}"
                  f"（gates.g3.backfilled + logs/gates.jsonl action=backfill）")
    if void_skipped:
        human += (f"\n已跳过 {len(void_skipped)} 章作废章（void 不参与验收）：{void_skipped[:10]}"
                  f"（gates.g3.void_skipped + logs/gates.jsonl action=void_skipped）")
    if batches_confirmed:
        human += (f"\n批次台账已回填 confirmed_at：{[f'{a}–{b}' for a, b in batches_confirmed][:6]}"
                  + ("（本批区间没有批记录，已补一条）" if batch_added else "")
                  + "（manifest.batches[]）")
    log_err = "；".join([x for x in [log_err] + backfill_errs + void_errs if x])
    if log_err:
        payload["log_error"] = log_err
        human += f"\n! 留痕失败：{log_err}，本次确认未记账"
    return emit(ctx, payload, human + extra + backfill_warn,
                EXIT_WARN if log_err else EXIT_OK)


# ---------------- impact ----------------

def cmd_impact(args, ctx):
    """改一个实体之前，先看会牵动哪些章。只读。"""
    tok = state.acquire(ctx.book_dir, "read", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        idx = read_json(ctx.rel("bible", "index.json"), []) or []
        ent = next((e for e in idx if e.get("id") == args.id), None)
        if not ent:
            ids = ", ".join(e.get("id", "?") for e in idx)
            return emit(ctx, {"error": "E_NOT_FOUND"},
                        f"✗ bible/index.json 里没有 `{args.id}`。现有 ID：{ids}", EXIT_ERR)

        det = read_json(ctx.rel("bible", "detail.json"), {"entities": []}) or {}
        de = next((e for e in (det.get("entities") or []) if e.get("id") == args.id), {})
        names = [ent.get("name")] + list(ent.get("alias") or []) + list(de.get("alias") or [])
        names = [n for n in dict.fromkeys(names) if n]
        if args.field:
            names = names  # 字段级只影响 detail，正文按名字扫

        chapters = read_json(ctx.rel("outline", "chapters.json"), []) or []
        planned = {c.get("chapter"): c for c in chapters}

        rows = []
        for c in m["chapters"]:
            if c.get("void"):
                continue
            n = c["chapter"]
            fp = ctx.rel("chapters", f"CN-{n:03d}.md")
            body = read_text(fp) if os.path.exists(fp) else ""
            text_hits = sum(body.count(x) for x in names)
            pc = planned.get(n) or {}
            contract_hits = sum(
                str(x).count(name) for name in names
                for key in ("deliver", "forbid") for x in (pc.get(key) or [])
            )
            title_hit = any(x in (pc.get("title") or "") or x in (c.get("title_snapshot") or "")
                            for x in names)
            if not (text_hits or contract_hits or title_hit):
                continue
            level = "高" if text_hits else ("中" if contract_hits else "低")
            rows.append({"chapter": n, "level": level,
                         "text": text_hits, "contract": contract_hits, "title": title_hit})

        rows.sort(key=lambda r: ({"高": 0, "中": 1, "低": 2}[r["level"]], r["chapter"]))
        high = [r for r in rows if r["level"] == "高"]
        mid = [r for r in rows if r["level"] == "中"]

        lines = [f"{'有影响' if rows else '无影响'} · `{args.id}` {ent.get('name')} · "
                 f"扫 {len(m['chapters'])} 章，命中 {len(rows)} 章"]
        if rows:
            lines.append("")
            lines.append("| 章 | 级别 | 正文提及 | 合同提及 | 标题 |")
            lines.append("|---|---|---|---|---|")
            for r in rows:
                lines.append(f"| {r['chapter']} | {r['level']} | {r['text']} | "
                             f"{r['contract']} | {'是' if r['title'] else ''} |")
            lines.append("")
            lines.append(f"高影响 {len(high)} 章（正文里出现，改设定要连正文一起改）："
                         f"{[r['chapter'] for r in high]}")
            if mid:
                lines.append(f"中影响 {len(mid)} 章（只在 deliver/forbid 里）："
                             f"{[r['chapter'] for r in mid]}")
        else:
            lines.append("这个实体还没在任何章里出现，可以放心改。")

        payload = {"id": args.id, "name": ent.get("name"), "scanned": len(m["chapters"]),
                   "hits": rows, "high": [r["chapter"] for r in high]}
        return emit(ctx, payload, "\n".join(lines), EXIT_OK)
    finally:
        state.release(tok)


# ---------------- rename ----------------

def cmd_rename(args, ctx):
    """改名。默认只改 bible，不动正文；加 --in-text 才级联改正文。"""
    old, new = (args.from_name or "").strip(), (args.to or "").strip()
    if not old or not new:
        return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                    "✗ `--from` 和 `--to` 都不能为空", EXIT_ERR)
    if old == new:
        return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                    f"✗ 旧名和新名都是 `{old}`，改了等于没改", EXIT_ERR)

    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        idx_path = ctx.rel("bible", "index.json")
        detail_path = ctx.rel("bible", "detail.json")
        idx = read_json(idx_path, []) or []
        det = read_json(detail_path, {"entities": []}) or {}

        bible_hits = []
        for e in idx:
            if e.get("name") == old or old in (e.get("alias") or []):
                bible_hits.append(("index", e.get("id")))
        for e in (det.get("entities") or []):
            if e.get("name") == old or old in (e.get("alias") or []):
                bible_hits.append(("detail", e.get("id")))
        if not bible_hits:
            # 可能是 bible 已经改过了，只剩正文没改。扫一遍再决定怎么提示。
            body_hits = []
            for c in m["chapters"]:
                if c.get("void"):
                    continue
                fp0 = ctx.rel("chapters", f"CN-{c['chapter']:03d}.md")
                if os.path.exists(fp0) and old in read_text(fp0):
                    body_hits.append(c["chapter"])
            if body_hits and not args.text_only:
                return emit(ctx, {"error": "E_NOT_IN_BIBLE", "text": body_hits},
                            f"✗ bible 里没有 `{old}`，但正文 {len(body_hits)} 章里有：{body_hits}\n"
                            f"  如果只是想把正文里的旧名换掉（bible 已改过），加 --text-only",
                            EXIT_ERR)
            if not body_hits:
                ids = ", ".join(e.get("id", "?") for e in idx)
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            f"✗ bible 和正文里都找不到 `{old}`。现有实体：{ids}", EXIT_ERR)

        # 正文与大纲的命中
        chapters_json = read_json(ctx.rel("outline", "chapters.json"), []) or []
        text_targets, outline_hits, title_hits = [], [], []
        for c in m["chapters"]:
            if c.get("void"):
                continue
            n = c["chapter"]
            fp = ctx.rel("chapters", f"CN-{n:03d}.md")
            if os.path.exists(fp) and old in read_text(fp):
                text_targets.append(n)
        for pc in chapters_json:
            if any(old in str(x) for key in ("deliver", "forbid")
                   for x in (pc.get(key) or [])):
                outline_hits.append(pc.get("chapter"))
            if old in (pc.get("title") or ""):
                title_hits.append(pc.get("chapter"))

        # 未加 --yes 只预览
        if not args.yes:
            lines = [f"预览 · 把 `{old}` 改成 `{new}`，什么都没动",
                     "",
                     f"bible 命中 {len(bible_hits)} 处：{bible_hits}"]
            if text_targets:
                lines.append(f"正文命中 {len(text_targets)} 章：{text_targets}"
                             f"（默认不改，要改加 --in-text）")
            if outline_hits:
                lines.append(f"章节合同命中：{outline_hits}")
            if title_hits:
                lines.append(f"章标题命中：{title_hits}")
            lines.append("")
            lines.append("确认要改请加 --yes。只改 bible 不动正文；连正文一起改再加 --in-text")
            return emit(ctx, {"status": "preview", "bible": bible_hits,
                              "text": text_targets, "outline": outline_hits,
                              "title": title_hits},
                        "\n".join(lines), EXIT_OK)

        changed = []

        # 1. 改 bible（--text-only 时跳过）
        for e in [] if args.text_only else idx:
            if e.get("name") == old:
                e["name"] = new
                changed.append(f"bible/index.json {e.get('id')}.name")
            al = e.get("alias") or []
            if old in al:
                e["alias"] = [new if x == old else x for x in al]
                changed.append(f"bible/index.json {e.get('id')}.alias")
        if not args.text_only:
            atomic_write_json(idx_path, idx)
        for e in ([] if args.text_only else (det.get("entities") or [])):
            if e.get("name") == old:
                e["name"] = new
                changed.append(f"bible/detail.json {e.get('id')}.name")
            al = e.get("alias") or []
            if old in al:
                e["alias"] = [new if x == old else x for x in al]
                changed.append(f"bible/detail.json {e.get('id')}.alias")
        if not args.text_only:
            atomic_write_json(detail_path, det)

        # 2. 可选：改正文与大纲
        marked = []
        if args.in_text or args.text_only:
            for n in text_targets:
                fp = ctx.rel("chapters", f"CN-{n:03d}.md")
                atomic_write(fp, read_text(fp).replace(old, new))
                changed.append(f"chapters/CN-{n:03d}.md")
            for pc in chapters_json:
                for key in ("deliver", "forbid"):
                    if pc.get(key):
                        pc[key] = [str(x).replace(old, new) for x in pc[key]]
                if pc.get("title"):
                    pc["title"] = pc["title"].replace(old, new)
                if pc.get("goal"):
                    pc["goal"] = str(pc["goal"]).replace(old, new)
            atomic_write_json(ctx.rel("outline", "chapters.json"), chapters_json)
            changed.append("outline/chapters.json")
            # 正文改过 → 标脏
            for c in m["chapters"]:
                if c.get("chapter") in text_targets and c.get("status") == "ok":
                    c["status"] = "dirty"
                    marked.append(c["chapter"])
            if marked:
                state.save(ctx.book_dir, m)
    finally:
        state.release(tok)

    lines = [f"已完成 · `{old}` → `{new}`", f"改了 {len(changed)} 处："]
    lines += [f"  · {x}" for x in changed[:12]]
    if len(changed) > 12:
        lines.append(f"  … 另有 {len(changed)-12} 处")
    if marked:
        lines.append(f"\n第 {marked} 章正文已改，已标 dirty。跑 `archive --chapter N --force` 重建派生")
    elif text_targets and not args.in_text:
        lines.append(f"\n正文里的 {old} 没动（{text_targets}）。要一起改加 --in-text")
    return emit(ctx, {"status": "completed", "from": old, "to": new,
                      "changed": changed, "dirty": marked},
                "\n".join(lines), EXIT_OK)


# ---------------- facts ----------------

FACT_FIELDS = {"level", "location", "alive", "holds", "known", "relations"}


def _iso_key(v):
    """时间能不能比大小：允许 ISO 串或 YYYY-MM-DD HH:MM。"""
    import re as _re
    return bool(_re.match(r"^\d{4}-\d{2}-\d{2}([ T]\d{2}:\d{2})?$", str(v)))
FACT_FULL = {"holds", "known", "relations"}   # 这两个写「变更后的完整值」


def _validate_delta(d, chapter=None, entities=None, hard_ids=None, detail_map=None):
    """校验一份 delta 的结构。返回 (问题列表, 规范化后的 delta)。"""
    errs = []
    if not isinstance(d, dict):
        return ["不是 JSON 对象"], None
    d.setdefault("changes", [])
    d.setdefault("new_entities", [])
    d.setdefault("new_threads", [])
    d.setdefault("resolved_foreshadow", [])
    d.setdefault("revealed_canon", [])
    # 结论条目归一化成 {id, evidence, evidence_note}：裸串也能收（存量写法），
    # 对象写法原样收。只改内存，不回写 delta 文件（契约 2.2）。
    _norm_conclusion_items(d)
    if chapter is not None:
        d["chapter"] = chapter
    if not isinstance(d.get("changes"), list):
        errors_note = "changes 必须是数组"
        return [errors_note], None

    # story_day：本章覆盖的时间范围（可选，但给了就要合法）
    sd = d.get("story_day")
    if sd is not None:
        if not isinstance(sd, dict):
            errs.append("story_day 应是 {start, end} 对象")
        else:
            for k in ("start", "end"):
                v = sd.get(k)
                if v is not None and not _iso_key(v):
                    errs.append(f"story_day.{k}=`{v}` 不是可排序的时间串（建议 ISO，如 2026-12-11T08:00）")

    # events：本章发生的事，供时间线
    evs = d.get("events")
    if evs is not None:
        if not isinstance(evs, list):
            errs.append("events 应是数组")
        else:
            for i, ev in enumerate(evs):
                t = f"events[{i}]"
                if not isinstance(ev, dict):
                    errs.append(f"{t} 不是对象"); continue
                if not ev.get("what"):
                    errs.append(f"{t} 缺 `what`（发生什么）")
                if ev.get("at") is not None and not _iso_key(ev["at"]):
                    errs.append(f"{t}.at=`{ev['at']}` 不是可排序的时间串")

    for i, ch in enumerate(d["changes"]):
        tag = f"changes[{i}]"
        if not isinstance(ch, dict):
            errs.append(f"{tag} 不是对象"); continue
        for k in ("entity", "field"):
            if not ch.get(k):
                errs.append(f"{tag} 缺 `{k}`")
        f = ch.get("field")
        if f and f not in FACT_FIELDS:
            errs.append(f"{tag} 的 field=`{f}` 不在允许的六种里：{'/'.join(sorted(FACT_FIELDS))}")
        if f in FACT_FULL and "to" in ch:
            expect = list if f in ("holds", "known") else dict
            if not isinstance(ch["to"], expect):
                errs.append(f"{tag} 的 `to` 应为 {expect.__name__}（{f} 是全量字段）")
        if not ch.get("evidence"):
            errs.append(f"{tag} 缺 `evidence`（要写第几段，方便回查）")
        # location 必须是 bible 里的 LOC-id，写中文名会让位置比对失效
        if f == "location":
            for k2 in ("from", "to"):
                lv = ch.get(k2)
                if lv is None or lv == "":
                    continue
                if not (isinstance(lv, str) and lv.startswith("LOC-")):
                    errs.append(f"{tag} 的 `{k2}`=`{lv}` 应是 LOC-id（如 LOC-002），"
                                f"不能写中文地名——写名字的话位置比对失效，先入 bible 拿 ID")
        if f == "level":
            it = ch.get("intent", "none")
            if it not in ("breakthrough", "regress", "seal", "none"):
                errs.append(f"{tag} 的 intent=`{it}` 不在 breakthrough/regress/seal/none 里")
        # 特殊情形：lock=hard 实体在 bible/detail.json 里根本没有这个字段。
        # 这种 delta 写的是「空气」——不是「要不要确认」的问题，是写错了对象。
        # 按越界拒（E_SCHEMA_RANGE），不走确认流程：确认一个不存在的字段毫无意义。
        ent0 = ch.get("entity")
        if hard_ids and detail_map is not None and f and ent0 in hard_ids \
                and f in HARD_FIELDS and f not in (detail_map.get(ent0) or {}):
            errs.append(f"{tag} 的 {ent0}.{f}：该实体在 bible/detail.json 里没有 `{f}` 字段"
                        f"（hard 实体只能改它实际有的字段）。请改 delta，或先补 detail.json")
    return errs, d


def _merge_deltas(book_dir, ctx, only_chapter=None):
    """把 delta 应用到 state.json，返回 (改了哪些, 问题)。"""
    st_path = ctx.rel("facts", "state.json")
    st = read_json(st_path, None) or {"entities": {}, "snapshot_at": 0, "deltas": []}
    st.setdefault("entities", {}); st.setdefault("deltas", [])
    applied, errs = [], []

    # 硬锁与 detail 字段集的真源读一次，供 _validate_delta 判「写了不存在的字段」
    hard_ids, _hard_err = _hard_entities(ctx)
    detail_map, _det_err = _detail_map(ctx)
    if _hard_err or _det_err:
        errs.append(f"bible 读不全（{_hard_err or _det_err}），硬锁字段校验已跳过——"
                    f"先修好 bible/index.json 与 detail.json 再合并")

    ddir = ctx.rel("facts", "delta")
    files = sorted(f for f in os.listdir(ddir)) if os.path.isdir(ddir) else []
    for f in files:
        if not re.fullmatch(r"CN-\d{3}\.json", f):   # 跳过 .draft.json 之类
            continue
        n = int(f[3:6])
        if only_chapter is not None and n != only_chapter:
            continue
        d = read_json(os.path.join(ddir, f), {})
        e, d = _validate_delta(d, n, hard_ids=hard_ids, detail_map=detail_map)
        if e:
            errs.extend([f"{f}: {x}" for x in e]); continue
        done = {(x["chapter"], x["entity_id"], x["field"]) for x in st["deltas"]}
        for ch in d["changes"]:
            if (n, ch["entity"], ch["field"]) in done:
                continue   # 这一条已合并过（幂等，按条判断）
            ent = st["entities"].setdefault(ch["entity"], {"name": ch["entity"]})
            # from 与 state 当前值对不上 → delta 基于过期数据，拦下来别污染 state
            fld0 = ch["field"]
            if fld0 in ("level", "alive", "location") and ch.get("from") is not None:
                cur = ent.get(fld0)
                if cur is not None and ch["from"] != cur:
                    errs.append(f"第{n}章 {ch['entity']}.{fld0} 的 from=`{ch['from']}` "
                                f"与 state 当前值 `{cur}` 不符（B_LEVEL_CONFLICT）。"
                                f"这份 delta 可能基于旧数据，先确认再改")
                    continue
            fld = ch["field"]
            ent[fld] = ch.get("to")
            ent.setdefault("last_changed_chapter", n)
            ent["last_changed_chapter"] = n
            if fld in ("level", "location"):
                ent["last_seen_chapter"] = n
            st["deltas"].append({"chapter": n, "entity_id": ch["entity"],
                                 "field": fld, "from": ch.get("from"),
                                 "to": ch.get("to")})
            done.add((n, ch["entity"], fld))
            applied.append(f"第{n}章 {ch['entity']}.{fld}")
        if d["changes"] and st.get("snapshot_at", 0) < n:
            st["snapshot_at"] = n   # 只按真有变化的章推进，占位 delta 不算

        # story_day / events → timeline.json
        if d.get("story_day") or d.get("events"):
            tl_path = ctx.rel("facts", "timeline.json")
            tl = read_json(tl_path, {"events": [], "chapters": {}}) or {"events": [], "chapters": {}}
            tl.setdefault("events", []); tl.setdefault("chapters", {})
            tl.pop("items", None)   # 清掉旧结构残留，避免两份数据并存
            for ev in (d.get("events") or []):
                key = (n, ev.get("at"), ev.get("what"))
                if any((e.get("chapter"), e.get("at"), e.get("what")) == key for e in tl["events"]):
                    continue
                tl["events"].append({"chapter": n, "at": ev.get("at"),
                                     "what": ev.get("what"), "precision": ev.get("precision", "")})
                applied.append(f"第{n}章 时间线 +1：{ev.get('at') or '?'} {str(ev.get('what'))[:12]}")
            if d.get("story_day"):
                tl["chapters"][str(n)] = d["story_day"]
            tl["events"].sort(key=lambda e: (e.get("at") or "", e.get("chapter") or 0))
            atomic_write_json(tl_path, tl)

        # new_threads → 伏笔台账（未闭合线索）
        if d.get("new_threads"):
            fs_path = ctx.rel("facts", "foreshadow.json")
            fs = read_json(fs_path, {"items": []}) or {"items": []}
            fs.setdefault("items", [])
            # 按归一化后的 desc 去重：去掉标点空格括号再比。
            # 原来按原字符串比，「罗海川在替谁挡」和「罗海川在替谁挡？」
            # 会被当成两条——同一个问题登记两次，台账就乱了。
            def _norm(x):
                return re.sub(r"[，。？！、；：\"'“”‘’（）()\s]", "", str(x or ""))
            have = {_norm(x.get("desc")): x for x in fs["items"]}
            byid = {x.get("id"): x for x in fs["items"]}
            for th in d["new_threads"]:
                # 支持两种写法：纯字符串，或 {"desc": "...", "merge_into": "FS-046"}
                if isinstance(th, dict):
                    desc = str(th.get("desc") or "")
                    mi = th.get("merge_into")
                else:
                    desc, mi = str(th), None
                if not desc.strip():
                    continue
                if mi and mi in byid:
                    # 显式并入：不新建条目，只把并入记在那条上
                    tgt = byid[mi]
                    note = str(tgt.get("merge_note") or "")
                    if desc[:20] not in note:
                        tgt["merge_note"] = (note + "；" if note else "") + f"第{n}章并入：{desc[:30]}"
                        applied.append(f"第{n}章 伏笔并入 {mi}：{desc[:16]}")
                    continue
                if _norm(desc) in have:
                    continue
                fs["items"].append({
                    "id": f"FS-{len(fs['items'])+1:03d}",
                    "type": "plant", "thread_type": "normal",
                    "planted_chapter": n, "carrier": "正文", "plan_resolve": None,
                    "resolve_method": "", "resolved_chapter": None,
                    "status": "open", "abandon_reason": "", "last_mentioned": n,
                    "canon_id": None, "desc": desc,
                })
                have[_norm(desc)] = fs["items"][-1]
                applied.append(f"第{n}章 伏笔 +1：{desc[:16]}")
            atomic_write_json(fs_path, fs)

        # revealed_canon → 把设定标成已揭示。和 resolved_foreshadow 一样，
        # 之前只初始化字段从没落过地，写了 30 章 4 条已揭示的 canon 还挂着 False。
        if d.get("revealed_canon"):
            cn_path = ctx.rel("facts", "canon.json")
            cn_obj = read_json(cn_path, {"items": []}) or {"items": []}
            cn_items = cn_obj.setdefault("items", [])
            by_cid = {x.get("id"): x for x in cn_items}
            for item in d["revealed_canon"]:
                cid = _ev_id(item)
                # 只认 CAN-。有的 delta 把角色/地点也塞进来（表示「这人第一次露面」），
                # 那不归 canon 管，跳过即可，别报成错误。
                if not cid or not cid.startswith("CAN-"):
                    continue
                c2 = by_cid.get(cid)
                if not c2:
                    errs.append(f"revealed_canon 里的 `{cid}` 在 canon.json 里不存在")
                    continue
                if c2.get("revealed"):
                    continue
                # 证据随结论一起落到台账（契约 2.7）。没证据的新结论已在 merge 预扫里
                # 拒掉（_pending_evidence），走到这里的必然有证据或是幂等跳过。
                # quote / note 一律 strip 后再落盘，与 --evidence-patch 同形态
                c2["evidence"], c2["evidence_note"] = _ledger_evidence(item)
                c2["revealed"] = True
                c2["revealed_at"] = n
                applied.append(f"第{n}章 设定已揭示：{cid}")
            atomic_write_json(cn_path, cn_obj)

        # resolved_foreshadow → 把伏笔标成已收。之前只初始化字段从没落过地，
        # 导致写了 15 章、36 条伏笔 0 条回收，全卡在 open。
        if d.get("resolved_foreshadow"):
            fs_path = ctx.rel("facts", "foreshadow.json")
            fs = read_json(fs_path, {"items": []}) or {"items": []}
            fs.setdefault("items", [])
            by_id = {x.get("id"): x for x in fs["items"]}
            for item in d["resolved_foreshadow"]:
                fid = _ev_id(item)
                if not fid:
                    errs.append("resolved_foreshadow 里有条目取不到 ID（要写字符串 ID 或 {\"id\": ...} 对象）")
                    continue
                f2 = by_id.get(fid)
                if not f2:
                    errs.append(f"resolved_foreshadow 里的 `{fid}` 不存在于伏笔台账")
                    continue
                if f2.get("status") == "resolved":
                    continue
                # 计划章已被改到这一章之后，说明这条后来被纠正过（之前标收是错的）。
                # 不能拿旧 delta 把它又标回收——否则人工修正跑一次 merge 就被覆盖。
                plan2 = f2.get("plan_resolve")
                if isinstance(plan2, int) and plan2 > n:
                    errs.append(
                        f"{fid} 的 delta 标了第 {n} 章收，但它的计划章已改到第 {plan2} 章，"
                        f"跳过这条。delta 里的旧标记该清掉")
                    continue
                # 证据随结论一起落到台账（契约 2.7）。quote / note 同 --evidence-patch 一样 strip
                f2["evidence"], f2["evidence_note"] = _ledger_evidence(item)
                f2["status"] = "resolved"
                f2["resolved_chapter"] = n
                f2["resolve_method"] = f2.get("resolve_method") or "正文回收"
                f2["last_mentioned"] = n
                applied.append(f"第{n}章 伏笔已收：{fid} {str(f2.get('desc'))[:14]}")
            atomic_write_json(fs_path, fs)

    # 用 bible 的真实名字回填，别让 state 里全是 ID
    try:
        idx = read_json(ctx.rel("bible", "index.json"), []) or []
        for e in idx:
            ent = st["entities"].get(e.get("id"))
            if ent and e.get("name"):
                ent["name"] = e["name"]
                ent["role_level"] = e.get("role_level")
    except Exception as e:
        # 回填失败只影响显示名，不影响数据正确性；但要报出来
        errs.append(f"bible 名字回填失败（{type(e).__name__}）：state 里的 name 会是 ID，跑 doctor 看看")

    atomic_write_json(st_path, st)

    # 同步 manifest：delta 有内容了，facts.delta_ok 要跟着变。
    # 不同步的话，导了 delta 的章仍然报「事实未提取」。
    # summary.dirty 不再跟着动：它只表达「正文改过未重建」，由归档与正文漂移决定，
    # 与事实抽没抽无关（P0-1 语义拆分）。
    try:
        mm = state.load(book_dir)
        touched = False
        for c in mm.get("chapters") or []:
            if c.get("status") != "ok":
                continue
            has = _has_delta(ctx, c["chapter"])
            facts = c.setdefault("facts", {})
            if facts.get("delta_ok") != has:
                facts["delta_ok"] = has
                touched = True
        if touched:
            state.save(book_dir, mm)
            applied.append("manifest 的 facts.delta_ok 已同步")
    except Exception as e:
        errs.append(f"manifest 同步失败（{type(e).__name__}），delta 已合并但标记没更新")

    return applied, errs


def _cmd_evidence_patch(args, ctx):
    """`facts --evidence-patch FILE`：给**已生效**的结论补正文依据（契约 §3.2）。

    为什么单开一条命令：直接手改 facts/*.json 绕过 atomic_write_json，断电即坏；而补引文
    是「人工挑句」的活，必须能整批回滚、必须逐条留痕。
    校验全过才写盘：不因「这批 9 条对、1 条错」就写前 9 条——半批写进去之后，剩下的那条
    再也分不清是「还没补」还是「补过但被跳过」。

    FILE 形如：
      [{"kind": "foreshadow", "id": "FS-010", "chapter": 3, "quote": "正文里连续 10–30 字"},
       {"kind": "canon", "id": "CAN-004", "note": "旧 delta 的正文改过一稿，原句找不回"}]
    `quote` 抄得到就写 quote；抄不到就把 quote 换成 `note`（一句话说清为什么）。
    每条可带 `source`: human / model；不写则用 --evidence-source（默认 human）。
    """
    path = _confine_path(ctx, args.evidence_patch, "--evidence-patch")
    _check_input_size(path, "--evidence-patch")
    if not os.path.exists(path):
        return emit(ctx, {"error": "E_NOT_FOUND"},
                    f"✗ 找不到补证据文件 `{path}`。写一个 JSON 数组再重试，例如 "
                    f"[{{\"kind\":\"foreshadow\",\"id\":\"FS-010\",\"chapter\":3,"
                    f"\"quote\":\"正文里连续 10–30 个字\"}}]", EXIT_ERR)
    try:
        items = json.loads(read_text(path))
    except json.JSONDecodeError as e:
        return emit(ctx, {"error": "E_SCHEMA_JSON"},
                    f"✗ 补证据文件不是合法 JSON（{e.lineno} 行 {e.colno} 列）。请检查括号与引号",
                    EXIT_ERR)
    if not isinstance(items, list) or not items:
        return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                    f"✗ 补证据文件顶层应是非空数组，现在是 {type(items).__name__}。"
                    f"每条写 {{\"kind\",\"id\",\"chapter\",\"quote\"}}", EXIT_ERR)
    m = state.load(ctx.book_dir)
    max_chap = max([c.get("chapter") or 0 for c in (m.get("chapters") or [])
                    if c.get("status") == "ok"] or [0])
    fs_by_id, cn_by_id, lerr = _ledger_state(ctx)
    if lerr:
        return emit(ctx, {"error": "E_IO"},
                    f"✗ 台账读不了（{lerr}），无法定位要补的条目，本次补证据已拒绝。"
                    f"先修好 facts/foreshadow.json / facts/canon.json 再跑", EXIT_ERR)
    default_src = getattr(args, "evidence_source", None) or "human"
    problems, plan = [], []
    for i, it in enumerate(items):
        tag = f"patch[{i}]"
        if not isinstance(it, dict):
            problems.append({"code": "E_EVIDENCE_RANGE",
                             "detail": f"{tag} 不是对象：每条要写 "
                                       f"{{\"kind\",\"id\",\"chapter\",\"quote\"}}"})
            continue
        kind, eid = it.get("kind"), it.get("id")
        if kind not in EVIDENCE_KINDS:
            problems.append({"code": "E_EVIDENCE_RANGE",
                             "detail": f"{tag} 的 `kind`=`{kind}` 只能是 foreshadow 或 canon"})
            continue
        if not (isinstance(eid, str) and eid.strip()):
            problems.append({"code": "E_EVIDENCE_RANGE",
                             "detail": f"{tag} 缺 `id`（应是字符串，如 \"FS-010\"）"})
            continue
        target = (fs_by_id if kind == "foreshadow" else cn_by_id).get(eid)
        if target is None:
            problems.append({"code": "E_NOT_FOUND",
                             "detail": f"{tag} 的 `{eid}` 不在 facts/{EVIDENCE_LEDGER[kind]} 里。"
                                       f"ID 写错了，或这条还没进台账"})
            continue
        if not _effective(kind, target):
            state_txt = "status 不是 resolved" if kind == "foreshadow" else "revealed 不是 true"
            problems.append({"code": "E_NOT_FOUND",
                             "detail": f"{tag} 的 `{eid}` 在台账里还没生效（{state_txt}）。"
                                       f"新结论的证据要写进 delta、合并时校验，不能事后补"})
            continue
        src = it.get("source") or default_src
        if src not in ("human", "model"):
            problems.append({"code": "E_EVIDENCE_RANGE",
                             "detail": f"{tag} 的 `source`=`{src}` 只能是 human 或 model"})
            continue
        if "quote" in it and "note" in it:
            problems.append({"code": "E_EVIDENCE_RANGE",
                             "detail": f"{tag} 同时给了 quote 与 note。抄得到原句写 quote，"
                                       f"抄不到才写 note，只能选一个"})
            continue
        chapter = it.get("chapter")
        if chapter is None:
            # 没给章号就落到台账里那一条的实际生效章（回填时最常用的情形）
            chapter = (target.get("resolved_chapter") if kind == "foreshadow"
                       else target.get("revealed_at"))
        if "quote" in it:
            entry = {"id": eid, "evidence": {"chapter": chapter, "quote": it.get("quote")},
                     "evidence_note": None}
        elif "note" in it:
            entry = {"id": eid, "evidence": None, "evidence_note": it.get("note")}
        else:
            problems.append({"code": "E_EVIDENCE_RANGE",
                             "detail": f"{tag} 缺 `quote`（抄得到原句）或 `note`"
                                       f"（抄不到时说明原因），两者必须给一个"})
            continue
        probs = _evidence_item_problems(ctx, entry, kind, max_chap, tag)
        if probs:
            problems.extend(probs)
            continue
        plan.append({"kind": kind, "id": eid, "chapter": chapter,
                     "quote": it.get("quote"), "note": it.get("note"),
                     "source": src})

    if problems:
        codes = [p["code"] for p in problems]
        if "E_EVIDENCE_RANGE" in codes:
            code = "E_EVIDENCE_RANGE"
        elif "E_EVIDENCE_NOT_FOUND" in codes:
            code = "E_EVIDENCE_NOT_FOUND"
        elif "E_NOT_FOUND" in codes:
            code = "E_NOT_FOUND"
        else:
            code = codes[0]
        lines = [f"✗ 补证据文件里有 {len(problems)} 处不合法，整批没有写盘（两份台账保持原样）："]
        lines += [f"  · {p['detail']}" for p in problems[:20]]
        if len(problems) > 20:
            lines.append(f"  … 另有 {len(problems) - 20} 处")
        lines.append("  合法写法："
                     "[{\"kind\":\"foreshadow\",\"id\":\"FS-010\",\"chapter\":3,"
                     "\"quote\":\"正文里连续 10–30 个字，逐字照抄\"}]；"
                     "抄不到原句就把 quote 换成 note 说明原因")
        return emit(ctx, {"error": code, "issues": problems, "count": len(problems)},
                    "\n".join(lines), EXIT_ERR)

    # ---- 全部校验通过：一次写完，再逐条留痕 ----
    objs = {"foreshadow": read_json(ctx.rel("facts", "foreshadow.json"), {"items": []}),
            "canon": read_json(ctx.rel("facts", "canon.json"), {"items": []})}
    touched = set()
    for p in plan:
        obj = objs.get(p["kind"])
        items2 = obj.get("items") if isinstance(obj, dict) else None
        if not isinstance(items2, list):
            continue
        tgt = next((x for x in items2
                    if isinstance(x, dict) and x.get("id") == p["id"]), None)
        if tgt is None:
            continue
        if p["quote"] is None:
            tgt["evidence"] = None
            tgt["evidence_note"] = str(p["note"]).strip() if isinstance(p["note"], str) else p["note"]
        else:
            tgt["evidence"] = {"chapter": p["chapter"], "quote": str(p["quote"]).strip()}
            tgt["evidence_note"] = None
        touched.add(p["kind"])
    for kind in sorted(touched):
        atomic_write_json(ctx.rel("facts", EVIDENCE_LEDGER[kind]), objs[kind])

    log_errs = []
    at = now_iso()
    for p in plan:
        rec = {"at": at, "kind": p["kind"], "id": p["id"], "chapter": p["chapter"],
               "source": p["source"], "book_id": ctx.book_id}
        if p["quote"] is None:
            rec["note"] = str(p["note"]).strip()
        else:
            rec["quote"] = str(p["quote"]).strip()
        e = _append_log(ctx, "evidence.jsonl", rec)
        if e and e not in log_errs:
            log_errs.append(e)

    lines = [f"已完成 · 补证据 {len(plan)} 条"
             + (f"（{len(touched)} 份台账已更新）" if touched else "")]
    for p in plan[:10]:
        what = (f"「{str(p['quote']).strip()[:18]}」" if p["quote"] is not None
                else f"note「{str(p['note']).strip()[:18]}」")
        lines.append(f"  · {p['kind']} {p['id']} 第 {p['chapter']} 章 {what}（source={p['source']}）")
    if len(plan) > 10:
        lines.append(f"  … 另有 {len(plan) - 10} 条")
    lines.append(f"留痕：logs/evidence.jsonl 追加 {len(plan)} 行")
    payload = {"status": "patched", "count": len(plan),
               "items": [{k: p[k] for k in ("kind", "id", "chapter", "source")} for p in plan],
               "ledgers": sorted(touched)}
    code = EXIT_OK
    if log_errs:
        payload["log_error"] = "；".join(log_errs)
        lines.append(f"! 留痕失败：{'；'.join(log_errs)}，本次回填未记账")
        code = EXIT_WARN
    return emit(ctx, payload, "\n".join(lines), code)


def cmd_facts(args, ctx):
    """查看 / 导入 / 合并事实 delta，或给已生效的结论补证据。"""
    write_mode = bool(args.import_from or args.merge or args.evidence_patch)
    tok = state.acquire(ctx.book_dir, "write" if write_mode else "read", blocking=True)
    try:
        state.load(ctx.book_dir)

        if args.evidence_patch:
            return _cmd_evidence_patch(args, ctx)

        if args.import_from:
            imp = _confine_path(ctx, args.import_from, "--import")
            _check_input_size(imp, "--import")
            raw = read_text(imp)
            try:
                d = json.loads(raw)
            except json.JSONDecodeError as e:
                return emit(ctx, {"error": "E_SCHEMA_JSON"},
                            f"✗ 导入文件不是合法 JSON（{e.lineno} 行 {e.colno} 列）。请检查括号与引号",
                            EXIT_ERR)
            chap = args.chapter
            if chap is None:
                chap = d.get("chapter")
            if not isinstance(chap, int):
                return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                            "✗ 不知道是第几章的 delta。加 --chapter N，或在文件里写 \"chapter\"",
                            EXIT_ERR)
            idx = read_json(ctx.rel("bible", "index.json"), []) or []
            known_ids = {e.get("id") for e in idx}
            hard_ids, _h_err = _hard_entities(ctx)
            detail_map, _d_err = _detail_map(ctx)
            # 归一化只改内存、不回写 delta 文件（契约 2.2）：先留一份模型给的原样，
            # 写盘前还原。delta 是「归档那一版的输入凭据」，静默改写成对象写法会让
            # 后来的人看不出模型当初写的是裸串还是带证据。
            raw_items = {k: copy.deepcopy(d.get(k))
                         for k in ("resolved_foreshadow", "revealed_canon")
                         if k in d}
            errs, d = _validate_delta(d, chap, hard_ids=hard_ids, detail_map=detail_map)
            bad_ent = [c.get("entity") for c in d["changes"] if c.get("entity") not in known_ids] if d else []
            if bad_ent:
                errs.append(f"changes 里的实体不在 bible：{bad_ent}。先在 bible/index.json 建实体")
            if errs:
                return emit(ctx, {"error": "E_SCHEMA_RANGE", "issues": errs},
                            "✗ delta 有 %d 处问题：\n  " % len(errs) + "\n  ".join(errs[:8]),
                            EXIT_ERR)
            # 结论证据的校验（EV-1～EV-4）：结构问题一次列全，没过就不写盘。
            # 「新结论必须有证据」这里不判——那要对着台账看是不是已生效，
            # 属于 merge 的事（契约 2.4 表：import 只判 EV，不判台账）。
            ev_probs = _delta_evidence_problems(ctx, d, chap)
            if ev_probs:
                ev_code, ev_msg = _evidence_fail(ev_probs)
                return emit(ctx, {"error": ev_code,
                                  "issues": [{"code": p["code"], "id": p.get("id"),
                                              "detail": p["detail"]} for p in ev_probs]},
                            ev_msg + f"\n  第 {chap} 章的 delta 没有写盘（"
                            + f"facts/delta/CN-{chap:03d}.json 保持原样）",
                            EXIT_ERR)
            dst = ctx.rel("facts", "delta", f"CN-{chap:03d}.json")
            for k, v in raw_items.items():
                d[k] = v      # 还原模型给的原样写法（归一化只在内存里生效）
            atomic_write_json(dst, d)
            miss = [x for x in (d.get("new_entities") or []) if x not in known_ids]
            lines = [f"已完成 · 第 {chap} 章 delta 已导入（{len(d['changes'])} 条变化）"]
            if miss:
                lines.append(f"! 这批里有新实体还没进 bible：{miss}。"
                             f"先在 bible/index.json 与 detail.json 建好，否则后续一致性检查认不出它们")
            lines.append("下一步：跑 `facts --merge` 应用进 state")
            return emit(ctx, {"status": "imported", "chapter": chap,
                              "changes": len(d["changes"]), "path": dst,
                              "missing_entities": miss},
                        "\n".join(lines), EXIT_WARN if miss else EXIT_OK)

        if args.merge:
            # 硬锁前置全扫：必须在 _merge_deltas 之前。它是边循环边写盘的
            # （timeline / foreshadow / canon / state），进循环才判等于
            # 「已经写进去了才说不许」——磁盘就不再是「一个字都没动」。
            # 而且不许混进 errs 降级成 warn：那是「跳过了这一条，继续写别的」，
            # 硬锁要求整次写入不发生。
            scan, scan_err = _pending_changes(ctx, args.chapter)
            if scan_err:
                return emit(ctx, {"error": "E_IO"},
                            f"✗ 有 delta 读不了（{scan_err}），无法判定硬锁，本次合并已拒绝。\n"
                            f"  先修好这几个文件（多半是 JSON 写坏了），再跑 facts --merge",
                            EXIT_ERR)
            confirm_hard = getattr(args, "confirm_hard", None)
            confirm_reason = getattr(args, "confirm_reason", None)
            hits, h_err, h_msg = _check_hard_lock(ctx, scan, confirm_hard, confirm_reason)
            log_errs = _hard_hit_logs(ctx, hits, confirm_reason, "facts --merge")
            if h_err:
                payload = {"error": h_err,
                           "hits": [{k: h[k] for k in ("chapter", "entity", "field")}
                                    for h in hits]}
                human = h_msg
                if log_errs:
                    payload["log_error"] = "；".join(log_errs)
                    human += f"\n! 留痕失败：{'；'.join(log_errs)}，本次拦截未记账"
                return emit(ctx, payload, human, EXIT_ERR)
            if hits:
                log_errs += _mark_confirmed_files(
                    ctx, {f"{h['entity']}.{h['field']}" for h in hits}, confirm_reason)

            # 结论证据前置预扫：同样必须在 _merge_deltas 之前，理由与硬锁完全相同——
            # 它是边循环边写盘的（timeline / foreshadow / canon / state），在第 30 章才判出
            # 第 12 章结论缺证据时，前 18 章的台账已经落盘，「整次合并一个字都没动」不成立。
            # 也不许混进 errs 降级成 warn：那是「跳过这一条，继续写别的」。
            ev_probs, ev_scan_err = _pending_evidence(ctx, args.chapter)
            if ev_scan_err:
                return emit(ctx, {"error": "E_IO"},
                            f"✗ 有台账读不了（{ev_scan_err}），无法判定结论证据，本次合并已拒绝。\n"
                            f"  先修好 facts/foreshadow.json / facts/canon.json（多半是 JSON 写坏了），"
                            f"再跑 facts --merge",
                            EXIT_ERR)
            if ev_probs:
                ev_code, ev_msg = _evidence_fail(ev_probs)
                ev_payload = {"error": ev_code,
                              "issues": [{"code": p["code"], "kind": p["kind"],
                                          "id": p.get("id"), "chapter": p["chapter"]}
                                         for p in ev_probs]}
                ev_msg += "\n  本次合并已拒绝：两份台账一个字都没动。"
                if log_errs:
                    ev_payload["log_error"] = "；".join(log_errs)
                    ev_msg += f"\n! 留痕失败：{'；'.join(log_errs)}，本次拦截未记账"
                return emit(ctx, ev_payload, ev_msg, EXIT_ERR)

            applied, errs = _merge_deltas(ctx.book_dir, ctx, args.chapter)
            st = read_json(ctx.rel("facts", "state.json"), {}) or {}
            lines = [f"{'已完成' if applied else '无变化'} · facts 合并：{len(applied)} 条变化，"
                     f"state 现有 {len(st.get('entities') or {})} 个实体"]
            if applied:
                lines += [f"  · {x}" for x in applied[:10]]
                if len(applied) > 10:
                    lines.append(f"  … 另有 {len(applied)-10} 条")
            if errs:
                lines.append(f"\n! {len(errs)} 处 delta 有问题，已跳过：")
                lines += [f"  · {x}" for x in errs[:15]]
                if len(errs) > 15:
                    lines.append(f"  … 还有 {len(errs) - 15} 条")
            # 跳过的条目落盘：merge 输出刷过就没了，doctor 需要能看见。
            # 写盘失败不再吞掉——doctor 读不到这份清单就会报「上次合并没有跳过」，
            # 那是把「没记账」说成「没问题」。
            try:
                atomic_write_json(ctx.rel("facts", ".merge_skipped.json"),
                                  {"at": now_iso(), "count": len(errs), "items": errs[:40]})
            except OSError as e:
                log_errs.append(f"facts/.merge_skipped.json 写不了（{type(e).__name__}: {e}）")
            payload = {"status": "merged", "applied": applied, "errors": errs}
            code = EXIT_WARN if errs else EXIT_OK
            if log_errs:
                payload["log_error"] = "；".join(log_errs)
                lines.append(f"\n! 留痕失败：{'；'.join(log_errs)}，本次放行未记账")
                code = EXIT_WARN if code == EXIT_OK else code
            return emit(ctx, payload, "\n".join(lines), code)

        # 只读展示
        if args.state:
            st = read_json(ctx.rel("facts", "state.json"), {}) or {}
            ents = st.get("entities") or {}
            if not ents:
                return emit(ctx, {"status": "completed", "entities": {}},
                            "state 还是空的。把 delta 导入后跑 `facts --merge`", EXIT_OK)
            lines = [f"state · {len(ents)} 个实体 · snapshot 到第 {st.get('snapshot_at', 0)} 章", "",
                     "| 实体 | 名 | 等级 | 位置 | 生死 | 最近变动 |", "|---|---|---|---|---|---|"]
            for k, v in sorted(ents.items()):
                lines.append(f"| {k} | {v.get('name','')} | {v.get('level','—')} | "
                             f"{v.get('location','—')} | {'活' if v.get('alive', True) else '死'} | "
                             f"第 {v.get('last_changed_chapter','—')} 章 |")
            return emit(ctx, {"status": "completed", **st}, "\n".join(lines), EXIT_OK)

        chap = args.chapter
        if chap is None:
            ddir = ctx.rel("facts", "delta")
            files = sorted(f for f in os.listdir(ddir)) if os.path.isdir(ddir) else []
            have = [f[3:6].lstrip("0") for f in files if f.startswith("CN-")]
            return emit(ctx, {"chapters": have},
                        (f"已有 delta 的章：{have}" if have
                         else "还没有任何 delta。用 `facts --chapter N --import 文件.json` 导入")
                        + "\n看某章明细加 --chapter N；看 state 加 --state", EXIT_OK)
        d = read_json(ctx.rel("facts", "delta", f"CN-{chap:03d}.json"), None)
        if d is None:
            return emit(ctx, {"error": "E_NOT_FOUND"},
                        f"✗ 第 {chap} 章还没有 delta。用 --import 导入", EXIT_ERR)
        hard_ids, _h_err = _hard_entities(ctx)
        detail_map, _d_err = _detail_map(ctx)
        errs, _ = _validate_delta(d, chap, hard_ids=hard_ids, detail_map=detail_map)
        lines = [f"第 {chap} 章 delta · {len(d['changes'])} 条变化"
                 + (f" · {len(errs)} 处格式问题" if errs else "")]
        if d["changes"]:
            lines += ["", "| 实体 | 字段 | 从 | 到 | 依据 |", "|---|---|---|---|---|"]
            for c in d["changes"]:
                to = c.get("to")
                to_s = (f"{len(to)} 项" if isinstance(to, list) else
                        (f"{len(to)} 个映射" if isinstance(to, dict) else str(to)))
                lines.append(f"| {c.get('entity')} | {c.get('field')} | {c.get('from','—')} | "
                             f"{to_s} | {c.get('evidence','')} |")
        for key in ("new_entities", "new_threads", "resolved_foreshadow", "revealed_canon"):
            if d.get(key):
                lines.append(f"{key}: {d[key]}")
        if errs:
            lines += ["", "格式问题："] + [f"  · {x}" for x in errs]
        return emit(ctx, {"status": "completed" if not errs else "partial", **d},
                    "\n".join(lines), EXIT_WARN if errs else EXIT_OK)
    finally:
        state.release(tok)


# ---------------- context ----------------

CONTEXT_BUDGET = 6000


def _clip(t, n):
    t = (t or "").strip()
    return t if len(t) <= n else t[:n] + "…"


def cmd_context(args, ctx):
    """算出写这一章该注入什么。按 §6.5 的选取规则 + 05-writing 的八项配额。"""
    num = args.chapter
    if num < 1:
        return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                    f"✗ 章号从 1 开始，收到 `{num}`。章号是正整数，不是索引", EXIT_ERR)
    tok = state.acquire(ctx.book_dir, "read", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        planned = {c.get("chapter"): c for c in (read_json(ctx.rel("outline", "chapters.json"), []) or [])}
        pc = planned.get(num) or {}
        idx = read_json(ctx.rel("bible", "index.json"), []) or []
        name2id = {}
        for e in idx:
            for nm in [e.get("name")] + list(e.get("alias") or []):
                if nm:
                    name2id[nm] = e
        det = (read_json(ctx.rel("bible", "detail.json"), {"entities": []}) or {}).get("entities") or []
        det_map = {e.get("id"): e for e in det}

        # ---- 选实体：reveal_plan + must_happen 点名 + 上章摘要出现的名字
        picked = set(pc.get("reveal_plan") or [])
        for x in (pc.get("must_happen") or []):
            for nm, e in name2id.items():
                if nm in str(x):
                    picked.add(e["id"])

        # 上章摘要（含尾 300 字）
        prev_tail, prev_sums = "", []
        if num > 1:
            pfp = ctx.rel("chapters", f"CN-{num-1:03d}.md")
            if os.path.exists(pfp):
                prev_tail = _clip(read_text(pfp), CONTEXT_BUDGET)  # 先取全文，下面再截尾部
                prev_tail = prev_tail[-300:] if len(prev_tail) > 300 else prev_tail
            for k in range(max(1, num - 3), num):
                sp = ctx.rel("summaries", f"CN-{k:03d}.md")
                if os.path.exists(sp):
                    prev_sums.append((k, _clip(read_text(sp), 200)))
                    for nm, e in name2id.items():
                        if nm in prev_sums[-1][1]:
                            picked.add(e["id"])

        # 状态里的出场角色
        st = read_json(ctx.rel("facts", "state.json"), {}) or {}
        ents = st.get("entities") or {}

        # canon：reveal_plan 命中的 + 尚未揭示的
        canon = (read_json(ctx.rel("facts", "canon.json"), {"items": []}) or {}).get("items") or []
        rp = set(pc.get("reveal_plan") or [])
        canon_hit = [c for c in canon if c.get("id") in rp or not c.get("revealed")]

        # 债务 / 线索 / 文风
        debts = [d for d in ((read_json(ctx.rel("facts", "debts.json"), {"items": []}) or {}).get("items") or [])
                 if not d.get("closed")]
        threads = [t for t in ((read_json(ctx.rel("facts", "open_threads.json"), {"items": []}) or {}).get("items") or [])
                   if not t.get("dormant") and not t.get("orphan")]
        up = read_json(ctx.rel("style", "user_profile.json"), {}) or {}

        # ---- 按配额拼包
        parts, used = [], 0

        def add(title, body, quota):
            nonlocal used
            if not body:
                return
            body = _clip(body, quota)
            if used + len(body) > CONTEXT_BUDGET:
                return
            parts.append(f"## {title}\n{body}")
            used += len(body)

        contract = []
        for k, lab in (("goal", "目标"),):
            if pc.get(k):
                contract.append(f"- {lab}：{pc[k]}")
        for k, lab in (("deliver", "必须兑现"), ("forbid", "不得出现"),
                       ("must_happen", "必须发生"), ("must_not_happen", "不得发生")):
            if pc.get(k):
                contract.append(f"- {lab}：")
                contract += [f"  · {x}" for x in pc[k]]
        if pc.get("hook_type"):
            contract.append(f"- 章末钩子类型：{pc['hook_type']}")
        add("1. 本章合同", "\n".join(contract), 9999)

        add("2. 上章尾 300 字", prev_tail, 300)
        add("3. 前情摘要", "\n".join(f"### 第 {k} 章\n{t}" for k, t in prev_sums), 600)

        setting_lines = []
        # canon 条目单独渲染（它们的正文是 fact，不是 bible 字段）
        canon_map = {c.get("id"): c for c in canon if c.get("id")}
        for eid in sorted(picked):
            if str(eid).startswith("CAN-"):
                cc = canon_map.get(eid) or {}
                setting_lines.append(f"### {eid}\n- 事实：{cc.get('fact') or '（未登记）'}")
                continue
            e = det_map.get(eid) or {}
            ie = next((x for x in idx if x.get("id") == eid), {})
            bits = [f"### {ie.get('name', eid)}（{eid}）"]
            for key, lab in (("one_liner", "一句话"), ("desc", "描述"), ("appearance", "外形"),
                             ("personality", "性格"), ("background", "背景"),
                             ("known", "已知"), ("not_known", "不知")):
                v = e.get(key)
                if v:
                    bits.append(f"- {lab}：{'/'.join(v) if isinstance(v, list) else v}")
            setting_lines.append("\n".join(bits))
        add("4. 相关设定（按 reveal_plan 与点名选取）", "\n\n".join(setting_lines), 1200)

        known_lines = []
        for eid in sorted(picked):
            if not str(eid).startswith("CHAR-"):
                continue
            ent = ents.get(eid) or {}
            kk = ent.get("known") or []
            if kk:
                known_lines.append(f"### {ent.get('name', eid)}\n" + "\n".join(f"- {x}" for x in kk))
        add("5. 角色已知信息（不得越界）", "\n\n".join(known_lines), 600)

        if debts:
            add("6. 未闭环债务", "\n".join(
                f"- [{d.get('severity','?')}] 第{d.get('chapter')}章：{d.get('desc')}" for d in debts), 400)
        # 文风指令来自 style.json（指纹 + 要求 + 避免），不是 user_profile 的开关位
        stl = read_json(ctx.rel("style", "style.json"), {}) or {}
        style_bits = []
        met = stl.get("metrics") or {}
        if met:
            style_bits.append(
                f"现状（已写 {len([c for c in m['chapters'] if c.get('status')=='ok'])} 章实测）："
                f"平均句长 {met.get('avg_sentence_len')} 字、"
                f"10 字内短句 {round((met.get('short_sentence_ratio') or 0)*100)}%、"
                f"平均段长 {met.get('avg_para_len')} 字、"
                f"对话占比 {round((met.get('dialogue_ratio') or 0)*100)}%")
        for x in (stl.get("directives") or []):
            style_bits.append(f"- {x}")
        if stl.get("avoid"):
            style_bits.append("要避免：" + "、".join(stl["avoid"]))
        if up.get("aggregated"):
            style_bits.append(f"从改稿中学到的倾向：{up['aggregated']}")
        if style_bits:
            add("7. 文风指令", "\n".join(style_bits), 300)
        if threads:
            add("8. 活跃线索", "\n".join(
                f"- {t.get('desc')}（第 {t.get('opened_chapter')} 章起）" for t in threads), 500)

        head = (f"# 写第 {num} 章的输入包 · 《{ctx.cfg.get('title','')}》\n"
                f"共 {used} 字符（预算 {CONTEXT_BUDGET}）"
                + (f"，已截断" if used >= CONTEXT_BUDGET else "") + "\n")
        written_max = max([c["chapter"] for c in m["chapters"]] or [0])
        if not pc:
            head += (f"\n! 大纲里没有第 {num} 章（已写到第 {written_max} 章）。"
                     f"先排进 chapters.json，否则合同部分是空的\n")
        if not picked:
            head += "\n! 这一章没有 reveal_plan，也没在 must_happen 里点名实体，相关设定是空的\n"

        # 跨卷：进了新卷，上一卷标「移卷X」的伏笔要先恢复，否则卷二用不上
        cur_vol = next((v for v in (m.get("volumes") or [])
                        if (v.get("chapter_from") or 0) <= num <= (v.get("chapter_to") or 0)), None)
        if cur_vol and (cur_vol.get("chapter_from") or 1) > 1:
            try:
                fs5 = read_json(ctx.rel("facts", "foreshadow.json"), {"items": []}) or {"items": []}
                moved = [x for x in (fs5.get("items") or [])
                         if x.get("status") == "abandoned"
                         and re.search(r"移卷|留给卷", str(x.get("abandon_reason") or ""))]
                if moved:
                    head += (f"\n! 这是第 {cur_vol['volume_no']} 卷的第一章。"
                             f"上一卷有 {len(moved)} 条伏笔标了「移卷」，现在还是放弃状态——"
                             f"它们本该在本卷用。先把状态改回 open、定回收章，再写。\n")
            except (OSError, ValueError, TypeError, KeyError) as e_cv:
                print(f"! 跨卷伏笔检查跳过：{type(e_cv).__name__}: {e_cv}", file=sys.stderr)

        human = head + "\n" + "\n\n".join(parts)
        payload = {"chapter": num, "chars": used, "budget": CONTEXT_BUDGET,
                   "entities": sorted(picked), "has_contract": bool(pc),
                   "canon_hits": [c.get("id") for c in canon_hit],
                   "blocks": [p.split("\n")[0].replace("## ", "") for p in parts]}
        # 大纲里没这章 → 警告级（能出包，但合同是空的，不能直接拿来写）
        return emit(ctx, payload, human, EXIT_OK if pc else EXIT_WARN)
    finally:
        state.release(tok)


# ---------------- complete / migrate / selftest ----------------

def cmd_complete(args, ctx):
    """全书完结 / 重开。"""
    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        meta = m.setdefault("meta", {})
        cur = bool(meta.get("completed"))
        if args.reopen:
            if not cur:
                return emit(ctx, {"status": "completed", "was": False},
                            "已完成 · 这本书本来就没标完结，不用重开", EXIT_OK)
            meta["completed"] = False
            meta["completed_at"] = None
            state.save(ctx.book_dir, m)
            return emit(ctx, {"status": "reopened"},
                        "已完成 · 已重开，可以继续写", EXIT_OK)

        if cur:
            return emit(ctx, {"status": "completed", "was": True},
                        "已完成 · 这本书已经是完结状态。要续写用 `--reopen`", EXIT_OK)

        # 完结前检查：未收的伏笔、正文改过未重归档、事实没抽。
        # dirty 这里判的是**章状态**（正文漂移），不是 summary.dirty；事实单列一条，
        # 否则「从没抽过事实」的书也能标完结（P0-1）。
        open_fs = [f.get("id") for f in
                   ((read_json(ctx.rel("facts", "foreshadow.json"), {"items": []}) or {}).get("items") or [])
                   if f.get("status") == "open" and not f.get("defer_volume")]
        dirty = [c["chapter"] for c in m["chapters"]
                 if not _is_void(c) and c.get("status") == "dirty"]
        no_facts = [c["chapter"] for c in m["chapters"]
                    if not _is_void(c) and c.get("status") == "ok"
                    and (c.get("facts") or {}).get("delta_ok") is False]
        warns = []
        if open_fs:
            warns.append(f"{len(open_fs)} 条伏笔还开着没收：{open_fs[:6]}")
        if dirty:
            warns.append(f"{len(dirty)} 章正文改过没重归档（status=dirty）：{dirty[:6]}"
                         f"——先 `archive --chapter N` 重新归档")
        if no_facts:
            warns.append(f"{len(no_facts)} 章事实没抽（facts.delta_ok=false）：{no_facts[:6]}"
                         f"——抽完 delta 再 `facts --merge`，view 三块表才不空、"
                         f"生死/时间倒退/伏笔逾期/等级四个检查码才生效")
        if open_fs or dirty or no_facts:
            code = ("E_FORESHADOW_OPEN" if open_fs
                    else ("E_DIRTY" if dirty else "E_FACTS_MISSING"))
            # 退出码查 EXIT_OF（P0-4）：不能标完结是「拦」，不是「错」。三个码表里都是 2。
            return emit(ctx, {"error": code, "open_foreshadow": open_fs,
                              "dirty": dirty, "facts_missing": no_facts},
                        "✗ 还不能标完结：\n  " + "\n  ".join(warns)
                        + "\n  这些清掉再标，否则故事是断的", _exit_of(code))

        meta["completed"] = True
        meta["completed_at"] = now_iso()
        state.save(ctx.book_dir, m)
        total = sum((c.get("chapter_file") or {}).get("words", 0) for c in m["chapters"]
                    if c.get("status") == "ok")
        return emit(ctx, {"status": "completed", "at": meta["completed_at"], "words": total},
                    f"已完成 · 全书标为完结\n  {len(m['chapters'])} 章 · {total} 字", EXIT_OK)
    finally:
        state.release(tok)


def _mark_review_legacy(ctx, m):
    """`migrate --mark-review-legacy`：给存量章的历史通过值打标（P0-2 存量迁移）。

    条件：`review.passed is True` 且 `"legacy" not in review`。
    legacy 只进 doctor 的账，不进任何闸门判据——迁移前后同一份正文必须给出同一结论。
    幂等：已有 legacy 键（true 或 false）的章一律不动，重审通过的章不会被标回去。
    """
    hit, skipped = [], 0
    for c in (m.get("chapters") or []):
        if not isinstance(c, dict):
            continue
        rev = c.get("review")
        if not isinstance(rev, dict):
            rev = {}
        if "legacy" in rev or not _passed(rev):
            skipped += 1
            continue
        rev["legacy"] = True
        c["review"] = rev
        hit.append(_int_or(c.get("chapter")))
    if not hit:
        return emit(ctx, {"status": "nochange", "marked": [], "skipped": skipped},
                    f"已完成 · 没有需要打标的章（{skipped} 章：已是 legacy 或 passed 不是 true）\n"
                    f"  迁移是幂等的，重复跑不会重复标", EXIT_OK)
    m.setdefault("meta", {})["review_legacy_migrated_at"] = now_iso()
    state.save(ctx.book_dir, m)
    shown = "、".join(str(x) for x in hit[:10]) + ("……" if len(hit) > 10 else "")
    return emit(ctx, {"status": "migrated", "marked": hit, "count": len(hit),
                      "skipped": skipped},
                f"已完成 · 给 {len(hit)} 章打了「历史审核值」标（review.legacy=true）\n"
                f"  章号：第 {shown} 章\n"
                f"  只改 manifest 的一个布尔值：没动 passed、没动 review6.md、没动正文。\n"
                f"  legacy 不进 g3 与上章闸门，只让 doctor 报「N 章历史未核」；重审一章清一章。\n"
                f"  留痕：meta.review_legacy_migrated_at", EXIT_OK)


def cmd_migrate(args, ctx):
    """schema 迁移；--mark-review-legacy 给存量章打历史审核值标。"""
    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        if getattr(args, "mark_review_legacy", False):
            return _mark_review_legacy(ctx, m)
        cur = m.get("schema_version", 1)
        tgt = args.to or cur
        if tgt == cur:
            return emit(ctx, {"status": "skipped", "version": cur},
                        f"已完成 · 已经是 schema v{cur}，不用迁移", EXIT_OK)
        if tgt < cur:
            return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                        f"✗ 不能降级：现在 v{cur}，目标 v{tgt}。降级会丢字段", EXIT_ERR)
        # 当前只有一个版本，没有迁移脚本
        return emit(ctx, {"error": "E_NOT_SUPPORTED"},
                    f"✗ 代码里还没有 v{cur} → v{tgt} 的迁移规则。\n"
                    f"  新版本出来时会带迁移脚本，现在不用动", EXIT_ERR)
    finally:
        state.release(tok)


def cmd_selftest(args, ctx):
    """在临时目录跑一遍核心流程 + 负例，验证这套工具本身是好的。

    每步默认只认 exit 0（P0-5）：非零必须有明确的 ok_codes 与 payload 断言，
    否则「退出码变了、错误码换了」这类回归会静默通过。
    负例一律断言 `payload["error"]`（跑 --json 拿 payload）——报错要报对码，
    不能「非零就算过」。
    """
    import tempfile
    tmp = tempfile.mkdtemp(prefix=f"novel-selftest-{os.getpid()}-")
    steps, fails = [], []
    try:
        def sh(*a):
            """跑一条命令（强制 --json，断言读 payload）。返回 (exit, payload, 原始输出)。"""
            cmd = [sys.executable, os.path.abspath(__file__), "--root", tmp, "--json"] + list(a)
            r = subprocess.run(cmd, capture_output=True, text=True)
            try:
                payload = json.loads(r.stdout)
            except ValueError:
                payload = None      # 非 JSON（崩了 / argparse 报用法）→ payload 断言自然不过
            return r.returncode, payload, (r.stdout + r.stderr).strip()

        def step(name, args, ok_codes=(0,), expect_error=None, expect_payload=None):
            """跑一步并断言。ok_codes 默认 (0,)；expect_error 断言错误码；expect_payload 逐键比。"""
            t0 = time.time()
            code, payload, raw = sh(*args)
            problems = []
            if code not in ok_codes:
                problems.append(f"exit={code} 期望 {tuple(ok_codes)}")
            if expect_error is not None:
                got = payload.get("error") if isinstance(payload, dict) else None
                if got != expect_error:
                    problems.append(f"error={got} 期望 {expect_error}")
            for k, want in (expect_payload or {}).items():
                got = payload.get(k) if isinstance(payload, dict) else None
                if not (want(got) if callable(want) else got == want):
                    problems.append(f"{k}={got!r} 不符")
            if (expect_error or expect_payload) and not isinstance(payload, dict):
                problems.append("输出不是 JSON，payload 断言取不到")
            good = not problems
            if isinstance(payload, dict):
                brief = str(payload.get("error") or payload.get("status")
                            or payload.get("gate") or "ok")
            else:
                brief = raw.split("\n")[0][:60]
            steps.append((name, good, round((time.time() - t0) * 1000),
                          (brief if good else "；".join(problems))[:80]))
            if not good:
                fails.append(name)
            return code, payload

        step("init", ["--book", "st", "init", "--title", "自检书", "--genre", "悬疑",
                      "--audience", "男频"], expect_payload={"status": "completed"})
        # 闸门是硬拦：新书第一次归档前必须逐道确认。自检要把这条路走完整——
        # 只测「拦得住」而不测「放得行」，等于没测。
        bdir = os.path.join(tmp, "novels", "st")
        atomic_write_json(os.path.join(bdir, "bible", "index.json"), [
            {"id": "CHAR-001", "name": "测验", "type": "CHAR", "lock": "soft",
             "one_liner": "自检用角色"},
        ])
        atomic_write_json(os.path.join(bdir, "bible", "detail.json"), {"entities": [
            {"id": "CHAR-001", "type": "CHAR", "name": "测验", "level": "未定",
             "alive": True, "known": [], "relations": {}},
        ]})
        atomic_write_json(os.path.join(bdir, "outline", "volumes.json"), [
            {"volume_no": 1, "title": "卷一", "status": "writing",
             "chapter_from": 1, "chapter_to": 30,
             "vol_goal": "自检卷目标", "opening_conflict": "自检开场冲突",
             "end_state": {"protagonist_level": "未定", "strongest_enemy": "无"}},
            {"volume_no": 2, "title": "卷二", "status": "planning",
             "chapter_from": 31, "chapter_to": 60, "vol_goal": "自检卷二骨架"},
        ])
        atomic_write_json(os.path.join(bdir, "outline", "chapters.json"),
                          [{"chapter": n, "volume_no": 1, "title": f"自检第{n}章",
                            "goal": f"自检目标{n}",
                            "must_happen": ["主角出场", "抛出目标", "留下钩子"] if n == 1 else [],
                            "void": False} for n in range(1, 31)])
        atomic_write_json(os.path.join(bdir, "facts", "foreshadow.json"), {"items": [
            {"id": "FS-001", "thread_type": "ultimate", "planted_chapter": 1,
             "desc": "自检用终极悬念", "status": "open", "plan_resolve": None},
        ]})
        narr = "他推开门。屋里没人。桌上有一杯水。\n\n"
        dia = '"谁来过。"他问。\n\n"没人。"对方说，"一直没人在。"\n\n'
        act = "他把杯子端起来。杯底是温的。\n\n"
        body = "# 第一章 测\n\n" + narr * 60 + dia * 12 + act * 40
        p2 = os.path.join(tmp, "novels", "st", "chapters", "CN-001.md")

        # ---- 负例①：闸门还没确认就归档 → 拦在 g0（exit 2，不是「崩」也不是「错」）
        atomic_write(p2, "# 第一章 测\n\n")     # 先放空正文，下面负例②还用得上
        step("负例·闸门未确认", ["--book", "st", "archive", "--chapter", "1"],
             ok_codes=(2,), expect_error="E_GATE_UNCONFIRMED")
        step("闸门 g0", ["--book", "st", "set", "--gate", "g0", "--confirm"],
             expect_payload={"gate": "g0", "action": "confirm"})
        step("闸门 g1", ["--book", "st", "set", "--gate", "g1", "--confirm"],
             expect_payload={"gate": "g1", "action": "confirm"})
        # ---- 负例②：--backfill 只对 g3 有效（P1-4）；g1 带着它必须 E_SCHEMA_RANGE
        step("负例·g1带backfill", ["--book", "st", "set", "--gate", "g1", "--confirm",
                                 "--backfill"], ok_codes=(3,), expect_error="E_SCHEMA_RANGE")
        step("闸门 g2", ["--book", "st", "set", "--gate", "g2", "--confirm"],
             expect_payload={"gate": "g2", "action": "confirm"})
        # ---- 负例③：空正文归档 → 机检阻断（E_BLOCKED + B_WORD_TOO_SHORT），不是闸门拦
        step("负例·空正文", ["--book", "st", "archive", "--chapter", "1"],
             ok_codes=(2,), expect_error="E_BLOCKED",
             expect_payload={"items": lambda v: isinstance(v, list) and any(
                 isinstance(x, dict) and x.get("code") == "B_WORD_TOO_SHORT" for x in v)})
        # ---- 负例④：章号从 1 开始，0 是参数错（exit 3）
        step("负例·章号0", ["--book", "st", "archive", "--chapter", "0"],
             ok_codes=(3,), expect_error="E_SCHEMA_RANGE")

        # ---- 正路：真正文 → check → archive → merge → view → review → 结论
        atomic_write(p2, body)
        step("check", ["--book", "st", "check", "--chapter", "1"],
             ok_codes=(0, 1),        # 有提示项时退 1，verdict 仍是 pass
             expect_payload={"chapter": 1, "verdict": "pass"})
        step("archive", ["--book", "st", "archive", "--chapter", "1"],
             expect_payload={"chapter": 1, "status": "completed"})
        step("facts --merge", ["--book", "st", "facts", "--merge"])
        step("view", ["--book", "st", "view"], expect_payload={"status": "completed"})
        step("review", ["--book", "st", "review", "--chapter", "1"],
             expect_payload={"chapter": 1})
        # ---- 负例⑤：--conclude 不给 --note（note 校验在 review6 校验之前，不靠 review6 兜）
        step("负例·conclude缺note", ["--book", "st", "review", "--chapter", "1",
                                    "--conclude", "pass"],
             ok_codes=(3,), expect_error="E_SCHEMA_MISSING")
        # P0-2：六视角结论必须由 --conclude 写进 manifest，否则 archive 下一章会被
        # E_REVIEW_NOT_CONCLUDED 拦住。自检把这条路也走一遍。
        r6p = os.path.join(tmp, "novels", "st", "reviews", "CN-001.review6.md")
        atomic_write(r6p, "# 第 1 章 · 六视角\n\n"
                          "连续性：与上章一致。\n人物：动机成立。\n节奏：中段略慢但可接受。\n"
                          "文风：与指纹一致。\n剧情逻辑：无硬伤。\n读者视角：章末有悬念。\n")
        step("review --conclude", ["--book", "st", "review", "--chapter", "1",
                                  "--conclude", "pass", "--note", "自检：六视角均过"],
             expect_payload={"conclusion": "pass", "passed": True})
        step("闸门 g3", ["--book", "st", "set", "--gate", "g3", "--confirm"],
             expect_payload={"gate": "g3", "action": "confirm"})
        # 1 章新书：卷、canon、timeline 都还没长全，doctor 报 warn（退 1）是对的。
        # 这里断言「给了 payload 且 status=partial 且有提示」，不是「必须退 0」。
        step("doctor", ["--book", "st", "doctor"], ok_codes=(0, 1),
             expect_payload={"status": "partial",
                             "warnings": lambda v: isinstance(v, list) and len(v) > 0})
        step("export", ["--book", "st", "export"], expect_payload={"status": "completed"})
        step("rebuild", ["--book", "st", "rebuild"], expect_payload={"status": "completed"})

        # ---- 负例⑥：硬锁。把 CHAR-001 改成 lock=hard，delta 改它的 alive 又不带确认 →
        # archive 必须报 E_HARD_LOCKED（exit 3）。放最后：会往书里补第 2 章与两份 delta；
        # 先补 ch1 的 delta，否则会被上章闸门「事实没抽」先拦掉，测不到硬锁。
        atomic_write_json(os.path.join(bdir, "bible", "index.json"), [
            {"id": "CHAR-001", "name": "测验", "type": "CHAR", "lock": "hard",
             "one_liner": "自检用角色"}])
        atomic_write_json(os.path.join(bdir, "facts", "delta", "CN-001.json"), {
            "chapter": 1, "changes": [{"chapter": 1, "entity": "CHAR-001", "field": "known",
                                       "from": [], "to": ["自检"]}]})
        atomic_write_json(os.path.join(bdir, "facts", "delta", "CN-002.json"), {
            "chapter": 2, "changes": [{"chapter": 2, "entity": "CHAR-001", "field": "alive",
                                       "from": True, "to": False}]})
        atomic_write(os.path.join(bdir, "chapters", "CN-002.md"), "# 第二章 测\n\n" + body[body.index("\n") + 1:])
        step("负例·硬锁", ["--book", "st", "archive", "--chapter", "2"],
             ok_codes=(3,), expect_error="E_HARD_LOCKED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    lines = [f"{'已完成' if not fails else '有问题'} · 自检 {len(steps)} 步，"
             f"失败 {len(fails)} 步"]
    for name, good, ms, first in steps:
        lines.append(f"  {'✓' if good else '✗'} {name:<14} {ms:>4}ms  {first}")
    if fails:
        lines.append(f"\n失败步骤：{fails}")
    lines.append(f"\n临时目录已清理（{tmp}）")
    # selftest 没有 ctx（它不属于任何一本书）
    if args.json:
        print(json.dumps({"status": "completed" if not fails else "failed",
                          "steps": [{"name": n, "ok": g, "ms": m} for n, g, m, _ in steps],
                          "failed": fails}, ensure_ascii=False, indent=2))
    else:
        print("\n".join(lines))
    return EXIT_OK if not fails else EXIT_ERR


# ---------------- chapter ----------------

def cmd_chapter(args, ctx):
    """章号操作：插入 / 删除 / 合并 / 换卷。改动前一律先给预演。"""
    write_mode = any([args.insert_after, args.remove, args.merge_num, args.move])
    tok = state.acquire(ctx.book_dir, "write" if write_mode else "read", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        chs = sorted(m["chapters"], key=lambda c: c["chapter"])
        by_num = {c["chapter"]: c for c in chs}
        actions, warns = [], []

        if not write_mode:
            lines = ["| 章 | 卷 | 状态 | 字数 | 版本 |", "|---|---|---|---|---|"]
            for c in chs:
                lines.append(f"| {c['chapter']} | {c.get('volume_no')} | {c.get('status')} | "
                             f"{(c.get('chapter_file') or {}).get('words',0)} | v{c.get('version',1)} |")
            return emit(ctx, {"chapters": [{"n": c["chapter"], "volume": c.get("volume_no"),
                                            "status": c.get("status")} for c in chs]},
                        "\n".join(lines), EXIT_OK)

        if args.move is not None:
            n = args.move
            if n not in by_num:
                return emit(ctx, {"error": "E_NOT_FOUND"}, f"✗ 第 {n} 章不在 manifest 里。先 `archive --chapter {n}` 建立记录", EXIT_ERR)
            if args.volume_no is None:
                return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                            "✗ 换卷要带 `--volume K`", EXIT_ERR)
            tgt = next((v for v in m["volumes"] if v["volume_no"] == args.volume_no), None)
            if not tgt:
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            f"✗ 没有第 {args.volume_no} 卷。现有：{[v['volume_no'] for v in m['volumes']]}。用 `volume --add --title X --chapter-span N` 先建卷",
                            EXIT_ERR)
            lo, hi = tgt.get("chapter_from"), tgt.get("chapter_to")
            if lo and hi and not (lo <= n <= hi):
                warns.append(f"第 {n} 章落在第 {args.volume_no} 卷区间 {lo}–{hi} 之外，"
                             f"会变成孤儿章。先调卷区间")
            old = by_num[n].get("volume_no")
            by_num[n]["volume_no"] = args.volume_no
            actions.append(f"第 {n} 章卷号 {old} → {args.volume_no}")

        if args.remove is not None:
            n = args.remove
            if n not in by_num:
                return emit(ctx, {"error": "E_NOT_FOUND"}, f"✗ 第 {n} 章不在 manifest 里。先 `archive --chapter {n}` 建立记录", EXIT_ERR)
            if by_num[n].get("status") == "void":
                return emit(ctx, {"error": "E_CHAPTER_VOID"},
                            f"✗ 第 {n} 章已经是 void 了，重复删除没有意义", EXIT_ERR)
            by_num[n]["status"] = "void"
            # 正文移进 archives/cold，不留在 chapters/
            src = ctx.rel("chapters", f"CN-{n:03d}.md")
            if os.path.exists(src):
                dst = ctx.rel("archives", "cold", f"CN-{n:03d}.void.md")
                os.makedirs(os.path.dirname(dst), exist_ok=True)
                if not args.dry_run:
                    shutil.move(src, dst)
                actions.append(f"第 {n} 章标 void，正文移入 archives/cold")
            else:
                actions.append(f"第 {n} 章标 void（正文已不在）")

        if args.insert_after is not None:
            n = args.insert_after
            if n not in by_num and n != 0:
                return emit(ctx, {"error": "E_NOT_FOUND"}, f"✗ 第 {n} 章不存在，插不了。先写正文到 chapters/CN-{n:03d}.md 再插", EXIT_ERR)
            # 后面所有章 +1，文件重命名（从大到小，避免覆盖）
            movers = [c for c in chs if c["chapter"] > n]
            for c in reversed(movers):
                old_n = c["chapter"]
                new_n = old_n + 1
                src2 = ctx.rel("chapters", f"CN-{old_n:03d}.md")
                dst2 = ctx.rel("chapters", f"CN-{new_n:03d}.md")
                if os.path.exists(src2) and not args.dry_run:
                    shutil.move(src2, dst2)
                c["chapter"] = new_n
                c["display_index"] = new_n
                # 派生数据跟着挪
                for sub, fmt in (("summaries", "CN-{}.md"), ("summaries", "CN-{}.json"),
                                 ("reviews", "CN-{}.md")):
                    a = ctx.rel(sub, fmt.format(f"{old_n:03d}"))
                    b = ctx.rel(sub, fmt.format(f"{new_n:03d}"))
                    if os.path.exists(a) and not args.dry_run:
                        os.replace(a, b)
            actions.append(f"第 {n} 章之后插入空位：{len(movers)} 章号 +1")
            warns.append("正文里的「第 N 章」字样、章内自引用、卷区间需要你手工核对")

        if args.merge_num:
            a, b = args.merge_num
            if a not in by_num or b not in by_num:
                return emit(ctx, {"error": "E_NOT_FOUND"}, f"✗ 第 {a} 或第 {b} 章不存在。先确认两章都 archive 过，正文文件在 chapters/ 里", EXIT_ERR)
            if abs(a - b) != 1:
                return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                            f"✗ 只能合并相邻两章，收到 {a} 和 {b}。改成相邻的章号", EXIT_ERR)
            first, second = min(a, b), max(a, b)
            p1 = ctx.rel("chapters", f"CN-{first:03d}.md")
            p2 = ctx.rel("chapters", f"CN-{second:03d}.md")
            if not (os.path.exists(p1) and os.path.exists(p2)):
                return emit(ctx, {"error": "E_NOT_FOUND"}, "✗ 有一章的正文文件不存在。先确认 chapters/ 里这两章都有 md 文件，再重试", EXIT_ERR)
            if not args.dry_run:
                t1, t2 = read_text(p1), read_text(p2)
                merged = t1.rstrip() + "\n\n" + strip_md_title(t2)
                atomic_write(p1, merged)
                by_num[second]["status"] = "void"
                if os.path.exists(p2):
                    os.remove(p2)
            actions.append(f"第 {second} 章并入第 {first} 章")
            warns.append("合并后要对第 {} 章重新 archive（hash 变了）".format(first))

        if args.dry_run:
            lines = [f"预演 · chapter：{len(actions)} 项动作"] + [f"  · {a}" for a in actions]
        else:
            for v in m["volumes"]:
                v["chapter_count"] = sum(1 for c in m["chapters"] if not c.get("void")
                                         and c.get("volume_no") == v["volume_no"] and c["status"] == "ok")
            state.save(ctx.book_dir, m)
            lines = [f"已完成 · chapter：{len(actions)} 项动作"] + [f"  · {a}" for a in actions]
        for w in warns:
            lines.append(f"! {w}")
        return emit(ctx, {"status": "dry_run" if args.dry_run else "completed",
                          "actions": actions, "warnings": warns},
                    "\n".join(lines), EXIT_WARN if warns else EXIT_OK)
    finally:
        state.release(tok)


# ---------------- volume ----------------

def cmd_volume(args, ctx):
    """卷操作：加卷、调区间、删卷、重算统计。"""
    write_mode = any([args.add, args.expand, args.shrink, args.remove, args.roll])
    tok = state.acquire(ctx.book_dir, "write" if write_mode else "read", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        vols = m.get("volumes") or []
        actions = []

        if args.add:
            if not args.title:
                return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                            "✗ 加卷要带 `--title`", EXIT_ERR)
            nxt = max([v["volume_no"] for v in vols] or [0]) + 1
            last_to = max([v.get("chapter_to") or 0 for v in vols] or [0])
            vols.append({"volume_no": nxt, "title": args.title, "status": "planning",
                         "chapter_from": last_to + 1, "chapter_to": last_to + (args.chapter_span or 30),
                         "vol_goal": args.vol_goal or ""})
            actions.append(f"加第 {nxt} 卷《{args.title}》第 {last_to+1}–{last_to+(args.chapter_span or 30)} 章")

        if args.expand or args.shrink:
            n = args.expand or args.shrink
            if args.to is None:
                return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                            f"✗ 要用 `--to M` 指定新的末章号", EXIT_ERR)
            tgt = next((v for v in vols if v["volume_no"] == n), None)
            if not tgt:
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            f"✗ 没有第 {n} 卷。现有：{[v['volume_no'] for v in vols]}。用 `volume --add` 先建", EXIT_ERR)
            old = tgt.get("chapter_to")
            if args.shrink and args.to >= (old or 0):
                return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                            f"✗ 缩卷的新末章 {args.to} 不小于当前 {old}。缩卷要填比 {old} 小的数", EXIT_ERR)
            if args.expand and args.to <= (old or 0):
                return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                            f"✗ 扩卷的新末章 {args.to} 不大于当前 {old}。扩卷要填比 {old} 大的数", EXIT_ERR)
            tgt["chapter_to"] = args.to
            actions.append(f"第 {n} 卷末章 {old} → {args.to}")

        if args.remove:
            n = args.remove
            tgt = next((v for v in vols if v["volume_no"] == n), None)
            if not tgt:
                return emit(ctx, {"error": "E_NOT_FOUND"}, f"✗ 没有第 {n} 卷。用 `volume --add --title X --chapter-span N` 先建", EXIT_ERR)
            used = [c["chapter"] for c in m["chapters"]
                    if c.get("volume_no") == n and c.get("status") == "ok"]
            if used:
                return emit(ctx, {"error": "E_VOLUME_HAS_CHAPTERS"},
                            f"✗ 第 {n} 卷里有 {len(used)} 章已写（{used[:5]}）。"
                            f"先把这些章移到别的卷或删掉，再删卷", EXIT_ERR)
            vols = [v for v in vols if v["volume_no"] != n]
            actions.append(f"删第 {n} 卷")

        if args.roll or actions:
            for v in vols:
                v["chapter_count"] = sum(
                    1 for c in m["chapters"] if not c.get("void")
                    and c.get("volume_no") == v["volume_no"] and c.get("status") == "ok")
            m["volumes"] = vols
            if not args.dry_run:
                state.save(ctx.book_dir, m)
            actions.append("重算各卷 chapter_count")

        if not actions:
            lines = ["| 卷 | 标题 | 区间 | 已写 | 目标 |", "|---|---|---|---|---|"]
            for v in vols:
                cnt = sum(1 for c in m["chapters"] if c.get("volume_no") == v["volume_no"]
                          and c.get("status") == "ok")
                lines.append(f"| {v['volume_no']} | {v.get('title','')} | "
                             f"{v.get('chapter_from')}–{v.get('chapter_to')} | {cnt} | "
                             f"{v.get('vol_goal','')[:20]} |")
            return emit(ctx, {"volumes": vols}, "\n".join(lines), EXIT_OK)

        head = "预演" if args.dry_run else "已完成"
        lines = [f"{head} · volume：{len(actions)} 项动作"] + [f"  · {a}" for a in actions]
        # 检查区间重叠
        srt = sorted(vols, key=lambda v: v.get("chapter_from") or 0)
        for i in range(1, len(srt)):
            if (srt[i].get("chapter_from") or 0) <= (srt[i-1].get("chapter_to") or 0):
                lines.append(f"! 第 {srt[i-1]['volume_no']} 卷与第 {srt[i]['volume_no']} 卷区间重叠。"
                             f"用 `--expand/--shrink --to` 调开")
        return emit(ctx, {"status": "dry_run" if args.dry_run else "completed",
                          "actions": actions, "volumes": vols},
                    "\n".join(lines), EXIT_WARN if any("重叠" in l for l in lines) else EXIT_OK)
    finally:
        state.release(tok)


# ---------------- diff ----------------

def cmd_diff(args, ctx):
    """对比同一章的两个版本。版本来自 archives/cold/CN-NNN.vN.md。"""
    import difflib
    tok = state.acquire(ctx.book_dir, "read", blocking=True)
    try:
        def parse(spec):
            if ":" not in (spec or ""):
                return None, None
            n, v = spec.split(":", 1)
            try:
                return int(n), int(v.lstrip("vV"))
            except ValueError:
                return None, None

        an, av = parse(args.a)
        bn, bv = parse(args.b)
        if an is None or bn is None:
            return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                        "✗ 版本要写成 `章号:版本`，例如 `--a 5:1 --b 5:2`", EXIT_ERR)
        if an != bn:
            return emit(ctx, {"error": "E_SCHEMA_RANGE"},
                        f"✗ 只能比同一章的两个版本，收到第 {an} 章和第 {bn} 章。"
                        f"跨章对比请用 `diff --files 甲.md 乙.md`", EXIT_ERR)

        def load(n, v):
            p2 = ctx.rel("archives", "cold", f"CN-{n:03d}.v{v}.md")
            if os.path.exists(p2):
                return strip_md_title(read_text(p2)), p2
            if v == 0:      # 0 代表当前正文
                p3 = ctx.rel("chapters", f"CN-{n:03d}.md")
                if os.path.exists(p3):
                    return strip_md_title(read_text(p3)), p3
            return None, p2

        a_txt, a_path = load(an, av)
        b_txt, b_path = load(bn, bv)
        have = sorted(int(f.split(".v")[1].split(".")[0])
                      for f in os.listdir(ctx.rel("archives", "cold")) if f.startswith(f"CN-{an:03d}.v")
                      ) if os.path.isdir(ctx.rel("archives", "cold")) else []
        for t, n2, v2, p2 in ((a_txt, an, av, a_path), (b_txt, bn, bv, b_path)):
            if t is None:
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            f"✗ 找不到第 {n2} 章 v{v2}：{p2}\n"
                            f"  这一章留档过的版本：{have or '（无）'}。用 `0` 代表当前正文",
                            EXIT_ERR)

        al, bl = a_txt.split("\n"), b_txt.split("\n")
        diff = list(difflib.unified_diff(al, bl, fromfile=f"v{av}", tofile=f"v{bv}", lineterm="", n=1))
        if not diff:
            return emit(ctx, {"status": "completed", "changed": False},
                        f"已完成 · 第 {an} 章 v{av} 与 v{bv} 完全相同", EXIT_OK)

        add = sum(1 for x in diff if x.startswith("+") and not x.startswith("+++"))
        rm = sum(1 for x in diff if x.startswith("-") and not x.startswith("---"))
        # 只统计正文变化，不把标点差异放大
        body_a = len(re.sub(r"\s", "", a_txt))
        body_b = len(re.sub(r"\s", "", b_txt))
        lines = [f"第 {an} 章 · v{av} → v{bv} · 共 {add + rm} 行变动（+{add} / -{rm}）",
                 f"字数 {body_a} → {body_b}（{body_b - body_a:+d}）", ""]
        for x in diff[:120]:
            if x.startswith(("+", "-", "@")):
                lines.append(x[:160])
        if len(diff) > 120:
            lines.append(f"… 还有 {len(diff) - 120} 行未显示")
        return emit(ctx, {"status": "completed", "changed": True,
                          "chapter": an, "a": av, "b": bv,
                          "added": add, "removed": rm,
                          "words_a": body_a, "words_b": body_b},
                    "\n".join(lines), EXIT_OK)
    finally:
        state.release(tok)


# ---------------- review（六视角） ----------------

def _prose_metrics(body):
    """算一章的节奏与文风指标，供六视角用。"""
    import statistics as _st
    sents = [x for x in re.split(r"[。！？\n]", body) if x.strip()]
    lens = [len(re.sub(r"\s", "", x)) for x in sents] or [0]
    paras = [x for x in body.split("\n") if x.strip()]
    plens = [len(re.sub(r"\s", "", p)) for p in paras] or [0]
    dchars = checker._dialogue_chars(body)
    words = max(1, count_words(body, "no_whitespace"))
    # 事件密度：动作句占比（含动词的短句）
    act = sum(1 for s in sents if re.search(r"(说|走|站|坐|看|拿|推|拉|转身|抬头|低头|伸手|点|摇)", s))
    sents_b = [x for x in re.split(r"[。！？]", body) if x.strip()]
    lens_b = [len(re.sub(r"\s", "", x)) for x in sents_b] or [0]
    return {
        "sents": len(sents), "avg_sent": round(_st.mean(lens), 1),
        "avg_sent_strict": round(_st.mean(lens_b), 1),
        "para": len(paras), "avg_para": round(_st.mean(plens), 1),
        "dialogue": round(dchars / words, 3),
        "act_density": round(act / max(1, len(sents)), 3),
        "sents_strict": len(sents_b),
        "words": words,
    }


def _cmp(a, b, key, tol):
    """与基线比，返回 (偏差百分比, 是否超容差)。"""
    va, vb = a.get(key), b.get(key)
    if not va or not vb:
        return None, False
    diff = (va - vb) / vb
    return round(diff * 100, 1), abs(diff) > tol


def _review_conclude(args, ctx):
    """`review --chapter N --conclude pass|fail|degraded --note "一句"`。

    把六视角审核的**结论**写进 manifest（review.passed 三态），这是 passed 唯一的
    真值来源：归档只写 null，迁移只打 legacy 标。前置两道——review6.md 必须存在、
    六个视角标题必须都在，否则 E_REVIEW_SHALLOW(3)：只有机检的章不给盖章。

    所有前置校验都在**写锁内**（P0-6d）：等锁期间这一章可能被 set 成 void/dirty、
    review6 可能被改、manifest 可能被别的进程改写——锁外预检通过、锁内已过期，
    就等于拿过期结论给章盖了章。
    """
    num = args.chapter
    conclusion = args.conclude
    note = (getattr(args, "note", None) or "").strip()
    # 章号下界先拦：`--chapter 0` 落进后面只会报「review6 不存在」，
    # 把「章号写错」误导成「审得不够」（P1-5）。章号是正整数，不是数组索引。
    if not isinstance(num, int) or isinstance(num, bool) or num < 1:
        return emit(ctx, {"error": "E_SCHEMA_RANGE", "chapter": num},
                    f"✗ 章号从 1 开始，收到 `{num}`。章号是正整数，不是索引", EXIT_ERR)
    if not note:
        return emit(ctx, {"error": "E_SCHEMA_MISSING", "chapter": num},
                    "✗ `--conclude` 必须带 `--note \"一句结论\"`。\n"
                    "  只留 pass/fail 不留理由，日后没人知道当时凭什么判的。\n"
                    f"  例：review --chapter {num} --conclude {conclusion} "
                    f"--note \"节奏偏慢但人物立住，放行\"", EXIT_ERR)
    bad_note = _bad_note(note, "审核")
    if bad_note:
        return emit(ctx, {"error": "E_SCHEMA_RANGE", "chapter": num}, bad_note, EXIT_ERR)

    tok = state.acquire(ctx.book_dir, "write", blocking=True)
    log_err = ""
    try:
        m = state.load(ctx.book_dir)
        # 章得先在 manifest 里，且得是「能盖章」的状态：void（作废）与 dirty（正文漂移）
        # 都不行——void 不进 g3 验收，dirty 也不是 ok，盖了也没人认（P1-5）。
        c = next((x for x in m.get("chapters") or []
                  if isinstance(x, dict) and x.get("chapter") == num), None)
        if c is None:
            return emit(ctx, {"error": "E_NOT_FOUND", "chapter": num},
                        f"✗ 第 {num} 章不在 manifest 里。先 `archive --chapter {num}` 建记录，"
                        f"再下结论", EXIT_ERR)
        if _is_void(c):
            return emit(ctx, {"error": "E_SCHEMA_RANGE", "chapter": num,
                              "status": c.get("status")},
                        f"✗ 第 {num} 章已作废（void），不能下审核结论。\n"
                        f"  作废章不参与 g3 验收，盖章没有意义。要恢复先 "
                        f"`set --chapter {num} --status ok` 改回状态再 rebuild", EXIT_ERR)
        if c.get("status") != "ok":
            return emit(ctx, {"error": "E_SCHEMA_RANGE", "chapter": num,
                              "status": c.get("status")},
                        f"✗ 第 {num} 章现在是 status={c.get('status')}，不是 ok，不能下审核结论。\n"
                        f"  审核结论只对已归档的定稿章有效：先让正文定下来，跑 "
                        f"`archive --chapter {num}` 归到 status=ok，再来下结论", EXIT_ERR)
        r6 = ctx.rel("reviews", f"CN-{num:03d}.review6.md")
        if not os.path.exists(r6):
            return emit(ctx, {"error": "E_REVIEW_SHALLOW", "chapter": num, "missing": ["review6"]},
                        f"✗ 第 {num} 章还没有六视角结论：reviews/CN-{num:03d}.review6.md 不存在。\n"
                        f"  先跑 `review --chapter {num}` 出检查包，逐项判完写进那个文件，再回来下结论。\n"
                        f"  只有机检、没有六视角的章不给盖章", EXIT_ERR)
        try:
            r6_body = read_text(r6)
        except OSError as e:
            return emit(ctx, {"error": "E_NOT_FOUND", "chapter": num},
                        f"✗ reviews/CN-{num:03d}.review6.md 读不了（{type(e).__name__}）。"
                        f"检查文件权限后重试", EXIT_ERR)
        missing = [s for s in REVIEW_SECTIONS if s not in r6_body]
        if missing:
            return emit(ctx, {"error": "E_REVIEW_SHALLOW", "chapter": num, "missing": missing},
                        f"✗ 第 {num} 章的 review6.md 缺 {len(missing)} 个视角：{'、'.join(missing)}。\n"
                        f"  六视角（{'/'.join(REVIEW_SECTIONS)}）都要有结论；缺一项就是没审完，"
                        f"不能盖章", EXIT_ERR)
        rev = c.get("review")
        if not isinstance(rev, dict):
            rev = {}
        prev_passed, prev_legacy = rev.get("passed"), _legacy(rev)
        at = now_iso()
        action = ("reconclude"
                  if ("conclusion" in rev or prev_passed is not None or prev_legacy) else "conclude")
        rev["passed"] = (conclusion == "pass")
        rev["conclusion"] = conclusion            # 原词留着：degraded 与 fail 都写 passed=false
        rev["degraded"] = (conclusion == "degraded")
        rev["disputed"] = bool(rev.get("disputed"))
        try:
            rev["rounds"] = _int_or(rev.get("rounds")) + 1
        except (TypeError, ValueError):
            rev["rounds"] = 1
        rev["note"] = note
        rev["concluded_at"] = at
        # 把「这次结论是对哪份 review6、哪版正文下的」钉住（P1-9）：之后任一文件被改，
        # `_review_fresh` 就判过期，g3 / 上章闸门 / doctor 都不认这条结论。
        rev["review6_sha"] = sha256_file(r6)
        chp = ctx.rel("chapters", f"CN-{num:03d}.md")
        if os.path.exists(chp):
            rev["chapter_sha"] = sha256_file(chp)
        else:
            rev["chapter_sha"] = (c.get("chapter_file") or {}).get("sha256") or None
        # 重审即撤销 legacy：结论已经是人写的新值，不能再算「迁移前的历史值」。
        # 幂等：非 legacy 章重复 conclude 不会把 legacy 写回 true。
        rev["legacy"] = False
        if prev_legacy:
            rev["legacy_cleared_at"] = at
        c["review"] = rev
        state.save(ctx.book_dir, m)
        log_err = _append_log(ctx, "review.jsonl", {
            "at": at, "action": action, "chapter": num, "conclusion": conclusion,
            "note": note, "prev_passed": prev_passed, "prev_legacy": prev_legacy,
            "book_id": ctx.book_id, "manifest_updated_at": m.get("updated_at"),
        })
    finally:
        state.release(tok)

    passed_txt = "true" if conclusion == "pass" else "false"
    meaning = {"pass": "审核通过", "fail": "审核未过",
               "degraded": "降级通过（有硬伤但放行，passed=false）"}[conclusion]
    human = (f"已完成 · 第 {num} 章审核结论：{conclusion}（{meaning}）\n"
             f"写入 chapters/.manifest.json 的 review.passed={passed_txt}"
             + ("，legacy 已撤销" if prev_legacy else "")
             + "\n留痕 logs/review.jsonl\n"
             "下一章归档时，本章这道闸门才算过")
    payload = {"status": "concluded", "chapter": num, "conclusion": conclusion,
               "passed": conclusion == "pass", "note": note, "action": action,
               "prev_passed": prev_passed, "prev_legacy": prev_legacy}
    if log_err:
        payload["log_error"] = log_err
        human += f"\n! 留痕失败：{log_err}，本次结论未记账"
    return emit(ctx, payload, human, EXIT_WARN if log_err else EXIT_OK)


def cmd_review(args, ctx):
    """出六视角检查包：机器能判的直接给结论，要人判的列清依据。

    带 `--conclude` 时不出包，改走下结论的路（见 `_review_conclude`）。
    拼装拆到 `_review_pack` / `_review_sec_*`（P2-12）：本函数只管取锁、读正文、输出。
    """
    num = args.chapter
    if getattr(args, "conclude", None):
        return _review_conclude(args, ctx)
    tok = state.acquire(ctx.book_dir, "read", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        fp = ctx.rel("chapters", f"CN-{num:03d}.md")
        if not os.path.exists(fp):
            return emit(ctx, {"error": "E_NOT_FOUND"},
                        f"✗ 找不到第 {num} 章正文。先写再审", EXIT_ERR)
        body = strip_md_title(read_text(fp))
        payload, human = _review_pack(ctx, m, num, fp, body)
        return emit(ctx, payload, human, EXIT_OK)
    finally:
        state.release(tok)


def _review_pack(ctx, m, num, fp, body):
    """六视角检查包拼装（P2-12：从 cmd_review 拆出，行为逐字等价）。返回 (payload, human)。

    各段在 `_review_sec_*` 里，按原顺序往同一份 L 上 append——顺序就是输出顺序，别重排
    （doctor/check 的排序不适用于这里，人读的检查包顺序变了就是另一份文档）。
    """
    cur = _prose_metrics(body)

    # 正文改过但没重新归档：派生数据（摘要/state/审查）都是旧的，先提醒
    reg = next((c for c in m["chapters"] if c.get("chapter") == num), None)
    stale = False
    if reg:
        want = (reg.get("chapter_file") or {}).get("sha256")
        if want and want != sha256_file(fp):
            stale = True

    planned = {c.get("chapter"): c for c in (read_json(ctx.rel("outline", "chapters.json"), []) or [])}
    pc = planned.get(num) or {}

    # 基线：与本章同卷前 3 章的均值比
    base = {}
    pool = [c for c in m["chapters"] if c.get("status") == "ok" and num - 4 <= c["chapter"] < num]
    if pool:
        ms = [_prose_metrics(strip_md_title(read_text(ctx.rel("chapters", f"CN-{c['chapter']:03d}.md"))))
              for c in pool if os.path.exists(ctx.rel("chapters", f"CN-{c['chapter']:03d}.md"))]
        if ms:
            base = {k: sum(x[k] for x in ms) / len(ms) for k in ms[0]}
    style = read_json(ctx.rel("style", "style.json"), {}) or {}
    smet = style.get("metrics") or {}

    # 连续性：复用机检的一致性结果
    cons = checker.check_state_consistency(body, num, ctx.book_dir)
    cons_blocks = [x for x in cons if x.get("severity") == "block"]
    cons_warns = [x for x in cons if x.get("severity") == "warn"]

    L = []
    _review_sec_machine(L, num, cur, base, stale, smet, cons_blocks, cons_warns)
    appear, idx, det, ents = _review_sec_people(L, ctx, body)
    _review_sec_plot(L, pc, body)
    _review_sec_contract(L, pc)
    _review_sec_foreshadow(L, ctx, num)
    _review_sec_opening(L, ctx, m, num, body, idx)
    _review_sec_promises(L, body)
    _review_sec_semantic(L, ctx, body, idx, det, ents, appear, num)
    human = "\n".join(L)
    payload = {"chapter": num, "metrics": cur, "baseline": base,
               "consistency": {"blocks": len(cons_blocks), "warns": len(cons_warns)},
               "appear": appear, "has_contract": bool(pc)}
    return payload, human


def _review_sec_machine(L, num, cur, base, stale, smet, cons_blocks, cons_warns):
    """一~三：节奏 / 文风 / 连续性（机器判）。追加到 L。"""
    # ---- 机器已判
    L += [f"# 第 {num} 章 · 六视角检查包", ""]
    if stale:
        L += ["! **正文改过但没重新归档。** 下面的连续性、人物材料都基于旧版派生数据，"
              "结论会不准。先把这一章重新归档、重抽事实，再审。", ""]
    L += [
         "机器能判的三项已给结论，另三项附依据待你判断。", ""]

    L += ["## 一、节奏（机器判）", "",
          "| 指标 | 本章 | 前 3 章均值 | 偏差 |", "|---|---|---|---|"]
    for k, lab, tol in (("avg_para", "平均段长", 0.35), ("dialogue", "对话占比", 0.30),
                        ("act_density", "动作句占比", 0.30)):
        d, over = _cmp(cur, base, k, tol)
        L.append(f"| {lab} | {cur[k]} | {round(base.get(k, 0), 2) if base else '—'} | "
                 f"{str(d)+'%' if d is not None else '—'}{' ⚠' if over else ''} |")
    slow = cur["avg_para"] > (base.get("avg_para", 40) * 1.35) if base else False
    L.append("")
    L.append(f"**判定：{'偏慢——段落明显比前几章长，读着会拖' if slow else '通过'}**")
    L.append("")

    L += ["## 二、文风（机器判）", "",
          "| 指标 | 本章 | 文风指纹 | 偏差 |", "|---|---|---|---|"]
    for k, lab in (("avg_sent_strict", "平均句长（按句末标点）"), ("dialogue", "对话占比")):
        if smet.get("avg_sentence_strict") and k == "avg_sent_strict":
            base_v = smet["avg_sentence_strict"]
            dev = round((cur["avg_sent_strict"] - base_v) / base_v * 100, 1)
            L.append(f"| {lab} | {cur['avg_sent_strict']} | {base_v} | {dev}% |")
            # 顺带说明断行口径的差异，避免误判为「句子写短了」
            if abs(cur["avg_sent"] - cur["avg_sent_strict"]) > 0.5:
                L.append(f"| 同上，按行切 | {cur['avg_sent']} | {smet.get('avg_sentence_len')} | "
                         f"（{cur['para']} 段 / {cur['sents']} 行 / "
                         f"{cur.get('sents_strict', cur['sents'])} 句——断行把均长拉低了）|")
        elif smet.get("dialogue_ratio") and k == "dialogue":
            dev = round((cur["dialogue"] - smet["dialogue_ratio"]) / smet["dialogue_ratio"] * 100, 1)
            L.append(f"| {lab} | {cur['dialogue']} | {smet['dialogue_ratio']} | {dev}% |")
    # 文风判定：句长与对话占比任一偏差超 25% 就算偏
    devs = []
    if smet.get("avg_sentence_strict"):
        devs.append(("句长", abs(cur["avg_sent_strict"] - smet["avg_sentence_strict"])
                     / smet["avg_sentence_strict"]))
    elif smet.get("avg_sentence_len"):
        devs.append(("句长", abs(cur["avg_sent"] - smet["avg_sentence_len"]) / smet["avg_sentence_len"]))
    if smet.get("dialogue_ratio"):
        devs.append(("对话占比", abs(cur["dialogue"] - smet["dialogue_ratio"]) / smet["dialogue_ratio"]))
    off = [(n, d) for n, d in devs if d > 0.25]
    L.append("")
    if off:
        L.append("**偏差较大，需你确认** —— " + "；".join(f"{n}差 {d*100:.0f}%" for n, d in off)
                 + "。")
        L.append("")
        L.append("这不等于写错了。对话密度、句子长短常常由内容决定——"
                 "独角戏、读文件、追车这些场景本来就少对话。"
                 "**判据是「这一章的内容要不要这样的密度」，不是「数字够不够 40%」。**")
    elif not devs:
        L.append("**无指纹可比**（先建一份文风指纹再判）")
    else:
        L.append("**通过**（句长与对话占比都在 25% 容差内）")
    L.append("")

    L += ["## 三、连续性（机器判）", ""]
    if cons_blocks:
        L.append(f"**有 {len(cons_blocks)} 项必改：**")
        for x in cons_blocks:
            L.append(f"- {x['msg']}")
    elif cons_warns:
        L.append(f"通过，{len(cons_warns)} 条提示：")
        for x in cons_warns:
            L.append(f"- {x['msg']}")
    else:
        L.append("**通过**（state 生死、时间线、伏笔均无冲突）")
    L.append("")



def _review_sec_people(L, ctx, body):
    """四：人物（待判）。返回后面要用的 (appear, idx, det, ents)。"""
    # ---- 待人判
    L += ["## 四、人物（待判）", ""]
    st = read_json(ctx.rel("facts", "state.json"), {}) or {}
    ents = st.get("entities") or {}
    idx = {e["id"]: e for e in (read_json(ctx.rel("bible", "index.json"), []) or [])}
    det = {e.get("id"): e for e in
           ((read_json(ctx.rel("bible", "detail.json"), {"entities": []}) or {}).get("entities") or [])}
    appear = [eid for eid in idx if str(eid).startswith("CHAR-") and idx[eid].get("name") in body]
    if appear:
        for eid in appear[:6]:
            e = det.get(eid) or {}
            ent = ents.get(eid) or {}
            L.append(f"### {idx[eid].get('name')}（{eid}）")
            if e.get("personality"):
                L.append(f"- 人设：{'/'.join(e['personality']) if isinstance(e['personality'], list) else e['personality']}")
            if e.get("one_liner"):
                L.append(f"- 一句话：{e['one_liner']}")
            if ent.get("known"):
                L.append(f"- 此刻知道 {len(ent['known'])} 件事：" + "；".join(ent["known"][:4])
                         + ("…" if len(ent["known"]) > 4 else ""))
            L.append("")
        L.append("**要判**：这些人有没有做出人设之外的行为？有没有说出 `known[]` 之外的事？")
    else:
        L.append("本章没识别到已登记的出场角色。检查 bible 里的名字是否与正文一致。")
    L.append("")

    return appear, idx, det, ents


def _review_sec_plot(L, pc, body):
    """五、剧情逻辑 + 六、读者视角（待判）。"""
    L += ["## 五、剧情逻辑（待判）", ""]
    if pc.get("goal"):
        L.append(f"- 章目标：{pc['goal']}")
    if pc.get("must_happen"):
        L.append("- 必须发生：" + "；".join(pc["must_happen"]))
    if pc.get("deliver"):
        L.append("- 必须兑现：" + "；".join(pc["deliver"]))
    L.append("")
    L.append("**要判**：因果链成不成立？有没有角色为了推进剧情而降智？")
    L.append("")

    L += ["## 六、读者视角（待判）", ""]
    hooks = re.findall(r"[。！？]\s*$", body[-200:])
    L.append(f"- 末段字数 {len(body[-200:].strip())}，结尾是否留了钩子")
    L.append(f"- 章目标钩子类型：{pc.get('hook_type') or '未定'}")
    L.append("")
    L.append("**要判**：这章有没有信息差？有没有具体物（能看见摸到的东西）？结尾是悬念还是总结句？读者看完多知道了什么？")
    L.append("")



def _review_sec_contract(L, pc):
    """七、合同对照（待判）：deliver / forbid 原样列出，交人过。"""
    L += ["## 七、合同对照（待判）", ""]
    dels = pc.get("deliver") or []
    forb = pc.get("forbid") or []
    if dels:
        L.append("deliver：" + "；".join(f"{i+1}) {d}" for i, d in enumerate(dels)))
    if forb:
        L.append("forbid：" + "；".join(f"{i+1}) {f}" for i, f in enumerate(forb)))
    if not dels and not forb:
        L.append("大纲里这章没写 deliver / forbid。")
    L.append("")



def _review_sec_foreshadow(L, ctx, num):
    """八、伏笔核对：本章计划收的，正文真答了吗。"""
    # ---- 伏笔核对：本章计划收的，正文真答了吗
    fs_obj = read_json(ctx.rel("facts", "foreshadow.json"), {"items": []}) or {"items": []}
    due = [x for x in (fs_obj.get("items") or [])
           if x.get("plan_resolve") == num]
    if due:
        d_now = read_json(ctx.rel("facts", "delta", f"CN-{num:03d}.json"), {}) or {}
        marked = {i for i in (_ev_id(x) for x in (d_now.get("resolved_foreshadow") or [])) if i}
        L += ["## 八、伏笔核对（本章计划收的）", "",
              "下面这些是计划在本章收的。逐条对正文看：**正文有没有真给出回答？**", "",
              "| 伏笔 | 问题 | 当前状态 | delta 标收 | 正文有没有答 |",
              "|---|---|---|---|---|"]
        for x in due:
            st_txt = x.get("status") or "open"
            mk = "标了" if x.get("id") in marked else "没标"
            L.append(f"| {x.get('id')} | {str(x.get('desc'))[:34]} | {st_txt} | {mk} | 待判 |")
        L += ["",
              "**三条判断标准，别混**：", "",
              "| 正文情况 | 该怎么标 |", "|---|---|",
              "| 明确回答了这个问题 | 标收 |",
              "| 故意留白（合同不许说、留到下章揭） | **不标收**，把 plan_resolve 改到真揭的那章 |",
              "| 提了但没答 | **不标收**，plan_resolve 往后挪 |", "",
              "留白不算收。留白是写法，回收是信息给了读者——两回事。", ""]



def _review_sec_opening(L, ctx, m, num, body, idx):
    """八·六、开篇检查（首章 / 卷首章）：三个开篇码的材料与判据。"""
    # ---- 开篇检查：只查首章和卷首章
    is_opening = False
    vol_of = next((v for v in (m.get("volumes") or [])
                   if (v.get("chapter_from") or 0) <= num <= (v.get("chapter_to") or 0)), None)
    if num == 1 or (vol_of and vol_of.get("chapter_from") == num):
        is_opening = True
    if is_opening:
        head300 = body[:300].replace("\n", " ").strip()
        head700 = body[:700].replace("\n", " ")
        head1500 = body[:1500].replace("\n", " ")
        # 粗判：前 300 字有没有出现任何人名/动作
        _nm = set()
        for e in (idx or []):
            v = e.get("name") if isinstance(e, dict) else str(e)
            if v:
                _nm.add(v)
        names_in300 = [n for n in _nm if n in head300]
        L += ["## 八·六、开篇检查（首章/卷首章）", "",
              f"本章是第 {vol_of['volume_no'] if vol_of else 1} 卷的开篇，三个开篇码要过。", "",
              "| 码 | 查什么 | 材料 | 结论 |", "|---|---|---|---|",
              f"| `W_OPENING_SLOW` | 前 300 字未进主线（景物铺陈、背景交代、旁白开头）| "
              f"已出现人名：{names_in300 or '无'}；前 300 字：{head300[:80]}… | 待判 |",
              f"| `W_OPENING_WEAK` | 700 字内人设或金手指未立住 | "
              f"前 700 字：{head700[:70]}… | 待判 |",
              f"| `W_NO_EARLY_PAYOFF` | 1500 字内无首次小爽点闭环（抑→扬→反馈）| "
              f"前 1500 字：{head1500[:70]}… | 待判 |",
              "",
              "**判据**：", "",
              "| 码 | 判通过的条件 |", "|---|---|",
              "| `W_OPENING_SLOW` | 前 300 字里主角已经在做一件事、或冲突已经发生 |",
              "| `W_OPENING_WEAK` | 700 字内读者知道「这人是谁、他凭什么特别」 |",
              "| `W_NO_EARLY_PAYOFF` | 1500 字内有一次「被压 → 反击 → 得到回应」的完整小循环 |", "",
              "开篇三个码不通过不阻断，但**读者在前 300 字就会决定要不要往下看**。", ""]



def _review_sec_promises(L, body):
    """八·五、空头支票：本章有没有开出「以后再说」的承诺。"""
    # ---- 空头支票：本章有没有开出「以后再说」的承诺
    # 建议里最容易漏的就是这类：写的时候是味道，读的时候是欠账。
    # 「不说」不算——那是拒绝回答，不是承诺以后说。这类词误报最多。
    promise_kw = ["救过我", "救过你", "以后告诉", "以后再", "下次",
                  "到时候", "等我", "等以后", "改天", "等我说",
                  "到时候说", "还没还", "一直没"]
    hits = []
    for kw in promise_kw:
        for m4 in re.finditer(re.escape(kw), body):
            st4 = max(0, m4.start() - 24)
            frag = body[st4:m4.end() + 26].replace("\n", " ").strip()
            hits.append((kw, frag))
            if len(hits) >= 8:
                break
        if len(hits) >= 8:
            break
    if hits:
        L += ["## 八·五、空头支票（本章开出的承诺）", "",
              "这些地方有人说了「以后」「回头」「到时候」这类话。"
              "**如果本章没兑现，它就是一张空头支票——读者会记账。**", ""]
        for kw, frag in hits[:6]:
            L.append(f"- 「{kw}」…{frag}…")
        L += ["",
              "**要做的**：逐条问「这一章有没有还？」",
              "",
              "| 情况 | 怎么处理 |", "|---|---|",
              "| 本章已还 | 不用管 |",
              "| 打算后面还 | **登记成伏笔**（写进 new_threads，定 plan_resolve）|",
              "| 不打算还 | 删掉这句话，或者改写成不需要还的说法 |", "",
              "**这是建议里最容易变成坑的一类**——写法上是味道，读起来是欠账。"
              "登记成伏笔就会进台账，漏了会被逾期检查抓出来。", ""]



def _review_sec_semantic(L, ctx, body, idx, det, ents, appear, num):
    """九、语义检查（8 项，材料列表）+ 结论填写格式模板。"""
    # ---- 语义检查（脚本判不了，机器给出材料，模型判）
    L += ["## 九、语义检查（8 项，逐项过）", "",
          "这 8 个码脚本做不了——需要读懂语义。材料已列，逐项给结论。", ""]

    # 涉及的道具与地点
    items_b = {e["id"]: e for e in idx.values() if e.get("type") == "ITEM"}
    locs_b = {e["id"]: e for e in idx.values() if e.get("type") == "LOC"}
    item_hit = [iid for iid, e in items_b.items() if e.get("name") and e["name"] in body]
    loc_hit = [lid for lid, e in locs_b.items() if e.get("name") and e["name"] in body]

    L += ["### 1. `B_HOLD_CONFLICT` 用了没持有的道具", ""]
    if item_hit:
        for iid in item_hit:
            holders = [ents[eid].get("name", eid) for eid, ent in ents.items()
                       if iid in (ent.get("holds") or [])]
            L.append(f"- 本章出现「{items_b[iid].get('name')}」（{iid}）："
                     f"state 里持有者 = {holders or '无人登记'}")
        L.append("**要判**：谁用了它？用的人在上面的持有者里吗？不在就是越界持有")
    else:
        L.append("本章没出现已登记的道具。若这里有未登记的物件，先入 bible")
    L.append("")

    L += ["### 2. `B_LOC_CONFLICT` 同一场景内位置跳变", ""]
    if loc_hit:
        L.append("- 本章提到：" + "、".join(locs_b[l].get("name", l) for l in loc_hit))
        for eid in appear[:4]:
            L.append(f"- {ents.get(eid, {}).get('name', eid)} 的 state 位置："
                     f"{ents.get(eid, {}).get('location') or '未登记'}")
        L.append("**要判**：同一场戏里有没有人瞬间换地方？有没有人出现在他到不了的位置？")
    else:
        L.append("本章没提到已登记的地点")
    L.append("")

    L += ["### 3. `W_UNKNOWN_KNOWLEDGE` 越界知情", "",
          "材料见「四、人物」里各角色的 `known[]`。",
          "**要判**：有没有角色说出他此刻不该知道的事？（尤其搭档、上级、家属）", ""]

    L += ["### 4. `W_BIBLE_MISMATCH` 与 bible 描述不符", "",
          "材料见「四、人物」里的人设与一句话。",
          "**要判**：有没有外形、性格、背景描写与 bible 冲突？（如 bible 写「用火柴」，正文写「掏出打火机」）", ""]

    hard = [e for e in idx.values() if e.get("lock") == "hard"]
    L += ["### 5. `B_HARD_SETTING_CONFLICT` 撞硬设定", ""]
    if hard:
        L.append("本章涉及的 hard 设定：")
        for e in hard:
            L.append(f"- {e.get('name')}（{e['id']}）：{e.get('one_liner') or ''}"
                     + (f"；{det.get(e['id'], {}).get('desc') or ''}" if det.get(e['id']) else ""))
        L.append("**要判**：正文有没有推翻或改动这些？撞了必须让用户在「改正文」和「改设定」之间二选一")
    else:
        L.append("bible 里没有 lock=hard 的条目。主角身份、世界最硬规则应该设成 hard")
    L.append("")

    L += ["### 6. `I_NO_INFOGAP` 本章有没有信息差", "",
          "**要判**：读者看完这章，比人物多知道什么、或比人物少知道什么？"
          "两边一样多就是没有信息差，这章会平", ""]

    L += ["### 7. `I_NO_CONCRETE` 有没有具体物", "",
          "**要判**：这章有没有能看见、摸到、闻到的东西？"
          "（钥匙、纸杯、灯管、虎口划痕这类）全是概念与心理描写就太飘", ""]

    known_names = sorted({e.get("name") for e in idx.values() if e.get("name")})
    L += ["### 8. `I_UNKNOWN_NAME` 白名单外专名", "",
          f"bible 已登记的名字（{len(known_names)} 个）：" + "、".join(known_names[:20])
          + ("…" if len(known_names) > 20 else ""),
          "",
          "**要判**：正文里有像人名/地名/机构名但不在上面的吗？有就先入 bible。"
          "（脚本判不了——中文没有大小写标记，「我想说」和「张三说」字面一样）", ""]

    L += ["---", "",
          "## 你填完结论后写这里",
          f"把六视角结论写成 `reviews/CN-{num:03d}.review6.md`，格式：", "",
          "```",
          f"【第 {num} 章 · 退改单】",
          "连续性 通过 / 有 N 项必改",
          "人物   通过 / 有 N 项必改",
          "节奏   通过 / N 条建议",
          "文风   通过 / N 条建议",
          "剧情逻辑 通过 / 有 N 项必改",
          "读者视角 通过 / N 条建议",
          "",
          "必改（不清零不算通过）",
          " M1 | 视角 | 位置 | 问题 | 改法",
          "",
          "建议（不影响通过）",
          " S1 | 视角 | 位置 | 说明",
          "```",
          "",
          f"写完 doctor 就不再报第 {num} 章「六视角未审」。"]




# ---------------- style ----------------

def _fingerprint(text):
    """从一段文本算文风指标。style --learn 与 --src 共用。"""
    import statistics as _st
    sents = [x for x in re.split(r"[。！？\n]", text) if x.strip()]
    lens = [len(re.sub(r"\s", "", x)) for x in sents] or [0]
    paras = [x for x in text.split("\n") if x.strip()]
    plens = [len(re.sub(r"\s", "", p)) for p in paras] or [0]
    dia = sum(len(x) for x in re.findall(r'"[^"]*"', text))
    total = max(1, len(re.sub(r"\s", "", text)))
    # B 口径：只按句末标点切，换行不算句边界。
    # A 口径（上面）会把「一句话拆三行」当成三个短句，判文风时容易冤枉正常断行。
    sents_b = [x for x in re.split(r"[。！？]", text) if x.strip()]
    lens_b = [len(re.sub(r"\s", "", x)) for x in sents_b] or [0]
    return {
        "avg_sentence_len": round(_st.mean(lens), 1),
        "avg_sentence_strict": round(_st.mean(lens_b), 1),
        "median_sentence_len": _st.median(lens),
        "longest_sentence": max(lens),
        "short_sentence_ratio": round(sum(1 for x in lens if x <= 10) / len(lens), 3),
        "short_sentence_strict": round(sum(1 for x in lens_b if x <= 10) / len(lens_b), 3),
        "avg_para_len": round(_st.mean(plens), 1),
        "dialogue_ratio": round(dia / total, 3),
        "sentence_count": len(sents),
        "sentence_count_strict": len(sents_b),
        "para_count": len(paras),
    }


def cmd_style(args, ctx):
    """看或重算文风指纹。--learn 从已写正文统计一遍。"""
    write_mode = bool(args.learn or args.src or args.reset)
    tok = state.acquire(ctx.book_dir, "write" if write_mode else "read", blocking=True)
    try:
        m = state.load(ctx.book_dir)
        sp = ctx.rel("style", "style.json")

        if args.learn:
            nums = [c["chapter"] for c in m["chapters"]
                    if c.get("status") == "ok" and not c.get("void")]
            nums.sort()
            if not nums:
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            "✗ 还没写出任何章，学不了文风。先写至少一章并归档", EXIT_ERR)
            bodies = []
            for n in nums:
                fp = ctx.rel("chapters", f"CN-{n:03d}.md")
                if os.path.exists(fp):
                    bodies.append(strip_md_title(read_text(fp)))
            allt = "\n".join(bodies)
            meas = _fingerprint(allt)
            old = read_json(sp, {}) or {}
            old.update({
                "version": old.get("version", 1),
                "source": f"从 CN-{nums[0]:03d}–CN-{nums[-1]:03d} 统计"
                          f"（{meas['sentence_count']} 句、{meas['para_count']} 段）",
                "metrics": meas,
            })
            atomic_write_json(sp, old)
            lines = [f"已完成 · 文风指纹已从 {len(bodies)} 章重算",
                     f"  平均句长 {meas['avg_sentence_len']} 字（中位 {meas['median_sentence_len']}）",
                     f"  10 字内短句占 {meas['short_sentence_ratio']*100:.1f}%",
                     f"  平均段长 {meas['avg_para_len']} 字 | 对话占 {meas['dialogue_ratio']*100:.1f}%"]
            return emit(ctx, {"status": "learned", "metrics": meas}, "\n".join(lines), EXIT_OK)

        st = read_json(sp, {}) or {}
        up = read_json(ctx.rel("style", "user_profile.json"), {}) or {}

        # --reset：清空参考书，保留自算指纹
        if (args.labels or args.weights) and not args.src:
            return emit(ctx, {"error": "E_SCHEMA_MISSING"},
                        "✗ `--labels` 与 `--weights` 要配合 `--src` 用，单独给没有作用。\n"
                        "  例：`style --src 甲.txt,乙.txt --labels 甲,乙 --weights 0.6,0.4`",
                        EXIT_ERR)

        if args.reset:
            st["books"] = []
            atomic_write_json(sp, st)
            return emit(ctx, {"status": "reset", "books": []},
                        "已完成 · 参考书清空（自算指纹保留）", EXIT_OK)

        # --src：从参考书样本学指纹
        if args.src:
            files = [x.strip() for x in args.src.split(",") if x.strip()]
            labels = ([x.strip() for x in args.labels.split(",")] if args.labels else [])
            weights = ([float(x.strip()) for x in args.weights.split(",")] if args.weights else [])
            books = st.get("books") or []
            got, miss = [], []
            for i, f in enumerate(files):
                f = _confine_path(ctx, f, "--src")      # 参考书也必须在工作区里（P1-19）
                if not os.path.exists(f):
                    miss.append(f); continue
                t = read_text(f)
                m = _fingerprint(t)
                book = {
                    "src": os.path.basename(f),
                    "label": labels[i] if i < len(labels) else os.path.splitext(os.path.basename(f))[0],
                    "weight": weights[i] if i < len(weights) else 1.0,
                    "metrics": m,
                }
                books = [b for b in books if b.get("src") != book["src"]] + [book]
                got.append(book)
            st["books"] = books
            atomic_write_json(sp, st)
            lines = [f"已完成 · 加入 {len(got)} 本参考书"]
            for b in got:
                lines.append(f"  · {b['label']}（权重 {b['weight']}）句长 {b['metrics']['avg_sentence_len']} "
                             f"短句 {b['metrics']['short_sentence_ratio']*100:.0f}% "
                             f"对话 {b['metrics']['dialogue_ratio']*100:.0f}%")
            if miss:
                lines.append(f"! 找不到：{miss}")
            lines.append(f"共 {len(books)} 本。看合并结果加 --preview")
            return emit(ctx, {"status": "added", "books": books},
                        "\n".join(lines), EXIT_WARN if miss else EXIT_OK)

        # --compare N：两本参考书（或参考书与自算）的差异
        if args.compare is not None:
            books = st.get("books") or []
            pool = books[:]
            if st.get("metrics"):
                pool.append({"label": "本书实写", "metrics": st["metrics"], "weight": 0})
            if len(pool) < 2:
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            f"✗ 要对比至少需要两份指纹，现在只有 {len(pool)} 份"
                            f"（参考书 {len(books)} 本，自算指纹 {'有' if st.get('metrics') else '无'}）。\n"
                            f"  加参考书用 `--src 文件 --labels 名`，自算用 `--learn`",
                            EXIT_ERR)
            a, b = pool[0], pool[1]
            keys = [("avg_sentence_len", "平均句长"), ("short_sentence_ratio", "短句占比"),
                    ("avg_para_len", "平均段长"), ("dialogue_ratio", "对话占比")]
            lines = [f"对比 · {a['label']} vs {b['label']}", "", "| 指标 | 前者 | 后者 | 差 |", "|---|---|---|---|"]
            for k, lab in keys:
                va = (a.get("metrics") or {}).get(k); vb = (b.get("metrics") or {}).get(k)
                if va is None or vb is None:
                    continue
                lines.append(f"| {lab} | {va} | {vb} | {round(va - vb, 3)} |")
            return emit(ctx, {"compare": {"a": a, "b": b}}, "\n".join(lines), EXIT_OK)

        if not st:
            return emit(ctx, {"error": "E_NOT_FOUND"},
                        "✗ 还没有 style.json。跑 `style --learn` 从已写正文算一份", EXIT_ERR)
        books = st.get("books") or []
        if args.preview:
            if not books:
                return emit(ctx, {"error": "E_NOT_FOUND"},
                            "✗ 还没有参考书。用 `--src 文件 --labels 名 --weights 0.6` 加", EXIT_ERR)
            tw = sum(b.get("weight", 1) for b in books) or 1
            agg = {}
            for k in ("avg_sentence_len", "short_sentence_ratio", "avg_para_len", "dialogue_ratio"):
                vals = [(b.get("metrics") or {}).get(k) for b in books]
                vals = [v for v in vals if v is not None]
                if vals:
                    ws = [b.get("weight", 1) for b in books if (b.get("metrics") or {}).get(k) is not None]
                    agg[k] = round(sum(v * w for v, w in zip(vals, ws)) / (sum(ws) or 1), 3)
            lines = [f"合并预览 · {len(books)} 本参考书（权重和 {tw}）", "",
                     "| 指标 | 加权结果 |", "|---|---|"]
            for k, lab in (("avg_sentence_len", "平均句长"), ("short_sentence_ratio", "短句占比"),
                           ("avg_para_len", "平均段长"), ("dialogue_ratio", "对话占比")):
                if agg.get(k) is not None:
                    lines.append(f"| {lab} | {agg[k]} |")
            lines += ["", "按这个落成写作指令："]
            if agg.get("avg_sentence_len"):
                n = agg["avg_sentence_len"]
                lines.append(f"- 平均句长 {n:.0f} 字，超过 {n*2:.0f} 字的拆开")
            if agg.get("short_sentence_ratio"):
                lines.append(f"- 10 字内短句占 {agg['short_sentence_ratio']*100:.0f}% 左右")
            if agg.get("avg_para_len"):
                lines.append(f"- 段落平均 {agg['avg_para_len']:.0f} 字")
            if agg.get("dialogue_ratio"):
                lines.append(f"- 对话占 {agg['dialogue_ratio']*100:.0f}%")
            return emit(ctx, {"preview": agg, "books": len(books)}, "\n".join(lines), EXIT_OK)

        met = st.get("metrics") or {}
        lines = [f"文风指纹 · {st.get('source','（未标注来源）')}", "",
                 "| 指标 | 值 |", "|---|---|"]
        for k, lab in (("avg_sentence_len", "平均句长"), ("median_sentence_len", "句长中位"),
                       ("short_sentence_ratio", "10 字内短句占比"), ("avg_para_len", "平均段长"),
                       ("dialogue_ratio", "对话占比"), ("longest_sentence", "最长句")):
            v = met.get(k)
            if v is not None:
                lines.append(f"| {lab} | {v} |")
        if st.get("directives"):
            lines += ["", "写作要求："] + [f"- {x}" for x in st["directives"]]
        if st.get("avoid"):
            lines += ["", "要避免："] + [f"- {x}" for x in st["avoid"]]
        if up.get("aggregated"):
            lines += ["", f"从改稿中学到的倾向：{up['aggregated']}"]
        return emit(ctx, {"status": "completed", "style": st, "user_profile": up},
                    "\n".join(lines), EXIT_OK)
    finally:
        state.release(tok)


# ---------------- doctor ----------------

def _diag_dirs(ctx, m, warnings):
    """目录缺失。"""
    for d in state.DIRS:
        if not os.path.isdir(ctx.rel(d)):
            warnings.append({"code": "D_DIR_MISSING", "fixable": True, "severity": "warn", "detail": d})


def _diag_hash(ctx, m, warnings):
    """正文 hash 与 manifest 是否一致；目录里有未登记的章。"""
    for c in m["chapters"]:
        fp = ctx.rel("chapters", f"CN-{c['chapter']:03d}.md")
        if not os.path.exists(fp):
            warnings.append({"code": "D_HASH_MISMATCH", "fixable": False, "severity": "warn",
                             "detail": f"第 {c['chapter']} 章正文缺失"})
            continue
        if c.get("status") == "ok":
            want = (c.get("chapter_file") or {}).get("sha256")
            if want and want != sha256_file(fp):
                warnings.append({"code": "D_HASH_MISMATCH", "fixable": False,
                                 "detail": f"第 {c['chapter']} 章正文已改，未重建派生"})

    for d in os.listdir(ctx.rel("chapters")):
        if not d.endswith(".md"):
            continue
        if not re.fullmatch(r"CN-\d{3,4}\.md", d):
            warnings.append({"code": "D_REF_DANGLING", "fixable": False, "severity": "warn",
                             "detail": f"{d} 文件名不合规（应为 CN-001.md，号补零到三位）。"
                                       f"这个文件不会被识别，请改名"})
            continue
        num = int(d[3:].split(".")[0])
        if not any(c["chapter"] == num for c in m["chapters"]):
            warnings.append({"code": "D_REF_DANGLING", "fixable": False, "severity": "warn",
                             "detail": f"{d} 未进 manifest"})


def _diag_volume(ctx, m, warnings):
    """卷计数、孤儿章、越区间章。"""
    for v in m["volumes"]:
        got = sum(1 for c in m["chapters"] if not c.get("void")
                  and c["volume_no"] == v["volume_no"] and c["status"] == "ok")
        if got != v.get("chapter_count", 0):
            warnings.append({"code": "D_VOLUME_MISMATCH", "fixable": True, "severity": "warn",
                             "detail": f"第 {v['volume_no']} 卷 count {v.get('chapter_count')} → {got}"})

    valid = {v["volume_no"]: v for v in m["volumes"]}
    orphans, overflow = [], []
    for c in m["chapters"]:
        if c.get("void") or c.get("status") != "ok":
            continue
        vn, n = c.get("volume_no"), c["chapter"]
        if vn not in valid:
            orphans.append(n)
        else:
            lo, hi = valid[vn].get("chapter_from"), valid[vn].get("chapter_to")
            if lo is not None and hi is not None and not (lo <= n <= hi):
                overflow.append(n)
    if orphans:
        warnings.append({"code": "D_VOLUME_MISMATCH", "fixable": False, "severity": "block",
                         "detail": f"{len(orphans)} 章不属于任何已定义的卷（volume_no 无效）："
                                   f"{orphans[:8]}{'…' if len(orphans)>8 else ''}。"
                                   f"先在 outline/volumes.json 补卷，再跑 rebuild"})
    if overflow:
        warnings.append({"code": "D_VOLUME_MISMATCH", "fixable": False, "severity": "warn",
                         "detail": f"{len(overflow)} 章超出所属卷的区间："
                                   f"{overflow[:8]}{'…' if len(overflow)>8 else ''}。"
                                   f"调整卷区间或改章的 volume_no"})


def _diag_outline(ctx, m, warnings):
    """大纲数据是否接通：reveal_plan / deliver；伏笔是否定了回收章。

    编排者（P2-12）：这里只读数据、按固定顺序调 _outline_* 各项，判据与文案都在子函数里。
    顺序不能动——doctor 对同严重度按 append 顺序显示（原实现也是这个顺序）。
    """
    planned = read_json(ctx.rel("outline", "chapters.json"), []) or []
    planned_by_num = {x.get("chapter"): x for x in planned}
    written = {c["chapter"] for c in m["chapters"] if c.get("status") == "ok"}
    written_max = max(written or {0})
    _outline_plan_gaps(planned, written, warnings)
    fs = _outline_load_fs(ctx, warnings)
    if fs is None:
        return
    _outline_plan_conflict(fs, planned_by_num, warnings)
    _outline_review_suggestions(ctx, written_max, warnings)
    _outline_shadow_health(ctx, m, fs, warnings)
    _outline_env_checks(ctx, m, warnings)
    _outline_check_blocked(ctx, m, warnings)
    _outline_merged_dead(fs, warnings)
    _outline_shadow_overload(ctx, fs, warnings)
    _outline_resolve_unverified(ctx, fs, warnings)
    _outline_overdue(ctx, m, fs, warnings)
    _outline_no_plan(fs, warnings)


def _outline_plan_gaps(planned, written, warnings):
    """大纲缺 reveal_plan / deliver：写这些章时相关设定注不进去，或承诺的兑现不了。"""
    if planned:
        no_rp = [x.get("chapter") for x in planned
                 if not x.get("void") and not x.get("reveal_plan")
                 and x.get("chapter") in written]
        if no_rp:
            warnings.append({"code": "D_OUTLINE_INCOMPLETE", "fixable": False, "severity": "warn",
                             "detail": f"{len(no_rp)} 章大纲没填 reveal_plan："
                                       f"{no_rp[:8]}{'…' if len(no_rp)>8 else ''}。"
                                       f"补法：在 outline/chapters.json 对应章加 reveal_plan 数组，"
                                       f"列出本章揭示的 canon/entity ID。不填则写这些章时相关设定注不进去"})
        no_deliver = [x.get("chapter") for x in planned
                      if not x.get("void") and not x.get("deliver")]
        if no_deliver:
            warnings.append({"code": "D_OUTLINE_INCOMPLETE", "fixable": False, "severity": "warn",
                             "detail": f"{len(no_deliver)} 章大纲没填 deliver（必须兑现什么）：{no_deliver[:8]}"})


def _outline_load_fs(ctx, warnings):
    """读伏笔台账。文件不存在返回 None（调用方据此跳过后面所有伏笔/环境项，原行为）。"""
    fs_path = ctx.rel("facts", "foreshadow.json")
    if not os.path.exists(fs_path):
        return None
    try:
        fs_obj = read_json(fs_path, {}) or {}
    except Exception as e:
        warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                         "detail": f"foreshadow.json 读不了（{type(e).__name__}），伏笔台账算坏。"
                                   f"从 archives/ 恢复或重建"})
        fs_obj = {}
    if not isinstance(fs_obj, dict):
        warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                         "detail": f"foreshadow.json 顶层应是对象，现在是 {type(fs_obj).__name__}"})
        fs_obj = {}
    fs = fs_obj.get("items") or []
    if not isinstance(fs, list):
        warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                         "detail": "foreshadow.json 的 items 应是数组"})
        fs = []
    return fs


def _outline_plan_conflict(fs, planned_by_num, warnings):
    """计划回收章撞大纲的 must_not_happen / forbid：定了章却写着那章不许揭晓。"""
    # 计划章与大纲的 must_not_happen 冲突：计划在某章收，但那章明写不许揭晓
    def _fs_core(desc):
        """去掉疑问尾巴，取主体词，用于和大纲的 must_not_happen 做比对。"""
        d = re.sub(r"(是谁|是什么|为什么|在记什么|怎么回事|去哪了|从哪来|什么意思)$", "", desc or "")
        d = re.sub(r"[的了吗呢？?，,。.]", "", d)
        return d.strip()

    for f in fs:
        plan = f.get("plan_resolve")
        if not isinstance(plan, int):
            continue
        pc2 = planned_by_num.get(plan) or {}
        forbid_txt = " ".join(pc2.get("must_not_happen") or []) + " " + \
                     (" ".join(pc2.get("forbid") or []))
        core = _fs_core(f.get("desc"))
        if not core or not forbid_txt.strip():
            continue
        # 主体词或其 6 字以上片段出现在禁止项里 → 冲突
        hit = core in forbid_txt or any(
            core[i:i+6] in forbid_txt for i in range(0, max(0, len(core) - 5)))
        if hit:
            warnings.append({
                "code": "D_FORESHADOW_PLAN_CONFLICT", "fixable": False, "severity": "warn",
                "detail": f"伏笔 {f.get('id')}「{f.get('desc')}」计划第 {plan} 章收，"
                          f"但第 {plan} 章大纲明写不许揭晓这件事（{forbid_txt.strip()[:40]}）。"
                          f"计划章定早了或定错了，改 plan_resolve 到能收的那一章"})


def _outline_review_suggestions(ctx, written_max, warnings):
    """六视角建议攒了多少：建议不影响通过，但没人知道攒了多少就永远不会看。"""
    # 六视角建议攒了多少：建议不影响通过，但没人知道攒了多少就永远不会看
    sug_total, sug_handled, sug_recent = 0, 0, []
    rv_dir = ctx.rel("reviews")
    if os.path.isdir(rv_dir):
        for fn in os.listdir(rv_dir):
            mm = re.fullmatch(r"CN-(\d{3})\.review6\.md", fn)
            if not mm:
                continue
            try:
                rt = read_text(os.path.join(rv_dir, fn))
            except OSError:
                continue
            cnt = len(re.findall(r"^\s*S\d+\s*\|", rt, re.M))
            if not cnt:
                continue
            sug_total += cnt
            if re.search(r"(已采纳|已改|采纳)", rt):
                sug_handled += cnt
            if int(mm.group(1)) >= written_max - 2:
                sug_recent.append((int(mm.group(1)), cnt))
    if sug_total:
        left = sug_total - sug_handled
        if left > 0:
            sug_recent.sort()
            recent_txt = "；最近三章 " + "、".join(f"第 {n} 章 {c} 条" for n, c in sug_recent) \
                if sug_recent else ""
            warnings.append({"code": "D_REVIEW_SUGGESTIONS", "fixable": False, "severity": "info",
                             "detail": f"历次六视角攒了 {sug_total} 条建议，已采纳 {sug_handled} 条，"
                                       f"还剩 {left} 条没动{recent_txt}。"
                                       f"建议不影响通过，可以不逐条改；"
                                       f"但写同类型的章之前翻一眼，能少踩同一个坑"})


def _outline_shadow_health(ctx, m, fs, warnings):
    """伏笔放弃没理由 + 正文等级写法映射不到阶梯。"""
    # 放弃的伏笔没写理由
    no_reason = [f.get("id") for f in fs
                 if f.get("status") == "abandoned" and not str(f.get("abandon_reason") or "").strip()]
    if no_reason:
        warnings.append({"code": "D_FORESHADOW_NO_REASON", "fixable": False, "severity": "warn",
                         "detail": f"{len(no_reason)} 条伏笔标了放弃但没写理由：{no_reason[:5]}。"
                                   f"放弃一条线索要写清为什么不写了，否则以后看不出是故意还是漏了"})

    # 等级名映射不到 index：正文用了阶梯外的写法
    try:
        ladder = ctx.cfg.get("level_ladder") or []
        if ladder:
            alias = ctx.cfg.get("level_aliases") or {}
            known = set(ladder) | set(alias.keys())
            bad_lv = []
            for c2 in m["chapters"]:
                if c2.get("status") != "ok":
                    continue
                fp5 = ctx.rel("chapters", f"CN-{c2['chapter']:03d}.md")
                if not os.path.exists(fp5):
                    continue
                body5 = read_text(fp5)
                for name in re.findall(r"(?:炼气|筑基|金丹|元婴|化神|炼虚|合体|大乘|渡劫)[一二三四五六七八九]?[层期]?", body5):
                    if name and name not in known and len(name) > 2:
                        bad_lv.append((c2["chapter"], name))
            if bad_lv:
                uniq = sorted({n for _, n in bad_lv})
                warnings.append({"code": "D_LEVEL_UNMAPPED", "fixable": False, "severity": "warn",
                                 "detail": f"{len(uniq)} 个等级写法映射不到阶梯：{uniq[:5]}。"
                                           f"等级比对因此失效——补进 config 的 level_aliases，"
                                           f"或改正文用阶梯里的写法"})
    except (OSError, ValueError, TypeError, KeyError) as e_fs3:
        warnings.append({"code": "D_FORESHADOW_UNREADABLE", "fixable": False, "severity": "warn",
                         "detail": f"伏笔台账读不了（{type(e_fs3).__name__}），"
                                   f"放弃理由、无计划、并进死伏笔这几项检查全部没跑。"
                                   f"修好 facts/foreshadow.json 再体检"})


def _outline_env_checks(ctx, m, warnings):
    """书级环境：卷全空、schema 太新、残留锁、config 改过、merge 跳过、题材档没落 config。"""
    # 整卷都是 void：这卷等于没内容
    for v2 in (m.get("volumes") or []):
        chs2 = [c2 for c2 in m["chapters"] if c2.get("volume_no") == v2.get("volume_no")]
        if chs2 and all(c2.get("void") for c2 in chs2):
            warnings.append({"code": "D_VOLUME_EMPTY", "fixable": False, "severity": "warn",
                             "detail": f"第 {v2['volume_no']} 卷的 {len(chs2)} 章全是作废状态，"
                                       f"这卷等于没有内容。要么补正文，要么删卷"})

    # schema 比代码新：旧代码读新数据，字段对不上会静默出错
    try:
        from lib import state as _st
        cur_v = m.get("schema_version", 0)
        max_v = getattr(_st, "SCHEMA_VERSION", 1)
        if isinstance(cur_v, int) and cur_v > max_v:
            warnings.append({"code": "D_SCHEMA_TOO_NEW", "fixable": False, "severity": "warn",
                             "detail": f"manifest 的 schema v{cur_v} 比代码支持的 v{max_v} 新。"
                                       f"用新版工具打开，否则字段对不上会静默出错"})
    except (ImportError, AttributeError) as e_sv:
        warnings.append({"code": "D_SCHEMA_UNREADABLE", "fixable": False, "severity": "warn",
                         "detail": f"schema 版本检查没跑（{type(e_sv).__name__}），"
                                   f"数据比代码新也发现不了"})

    # 残留锁：进程已死但锁文件还在
    try:
        import time as _t
        locks_dir = os.path.join(ctx.book_dir, ".staging")
        stale = []
        if os.path.isdir(locks_dir):
            for fn in os.listdir(locks_dir):
                if fn.startswith(".lock."):
                    fp6 = os.path.join(locks_dir, fn)
                    try:
                        if _t.time() - os.path.getmtime(fp6) > 1800:
                            stale.append(fn)
                    except OSError:
                        pass
        if len(stale) > 0:
            warnings.append({"code": "D_LOCK_STALE", "fixable": True, "severity": "warn",
                             "detail": f"{len(stale)} 个锁文件超过 30 分钟没释放，进程可能已死。"
                                       f"加 --fix 删掉；不删会挡住后续归档"})
    except (OSError, ImportError) as e_lk:
        warnings.append({"code": "D_LOCK_UNREADABLE", "fixable": False, "severity": "warn",
                         "detail": f"锁目录读不了（{type(e_lk).__name__}），残留锁检查没跑"})

    # config 被改过：改了配置要重算派生
    try:
        import hashlib as _hl
        cfp6 = os.path.join(ctx.book_dir, "book.config.json")
        if os.path.exists(cfp6):
            cur_h = _hl.sha256(open(cfp6, "rb").read()).hexdigest()[:16]
            rec_h = (m.get("meta") or {}).get("config_hash")
            if rec_h and rec_h != cur_h:
                warnings.append({"code": "D_CONFIG_CHANGED", "fixable": False, "severity": "warn",
                                 "detail": f"config 改过（记录 {rec_h} / 现在 {cur_h}）。"
                                           f"改了章节字数、卷长这类参数后，旧章的检查口径就变了，"
                                           f"跑一次 rebuild 重算派生"})
    except (OSError, ValueError) as e_cf:
        warnings.append({"code": "D_CONFIG_UNREADABLE", "fixable": False, "severity": "warn",
                         "detail": f"config hash 检查没跑（{type(e_cf).__name__}），"
                                   f"改了字数/卷长这类参数发现不了"})

    # merge 跳过的条目：跳过 = 数据没进 state，但之前只出现在 merge 输出里，刷完就没
    try:
        sk = read_json(ctx.rel("facts", ".merge_skipped.json"), {}) or {}
        if sk.get("count"):
            its = sk.get("items") or []
            head = its[0][:80] if its else ""
            warnings.append({"code": "D_FACTS_MERGE_SKIPPED", "fixable": False, "severity": "warn",
                             "detail": f"上次合并跳过了 {sk['count']} 处（{sk.get('at','')}）：{head}"
                                       f"{'…' if sk['count'] > 1 else ''}。"
                                       f"跳过意味着这些变化没进 state——位置写成中文名、"
                                       f"旧标收标记没清，都会让对应的检查失效"})
    except (OSError, ValueError, TypeError) as e_ms:
        warnings.append({"code": "D_MERGE_LOG_UNREADABLE", "fixable": False, "severity": "warn",
                         "detail": f"合并跳过日志读不了（{type(e_ms).__name__}），"
                                   f"跳过多少条看不见"})

    # 题材档没落进 config：老书建的时候没接，等级检查整类失效
    try:
        gprof = load_genre_profile(ctx.cfg.get("genre"))
        if gprof.get("level_ladder") and not (ctx.cfg.get("level_ladder") or []):
            warnings.append({"code": "D_GENRE_PROFILE_MISSING", "fixable": True, "severity": "warn",
                             "detail": f"这本是「{ctx.cfg.get('genre')}」，题材档里有 "
                                       f"{len(gprof['level_ladder'])} 级等级阶梯，但 config 里没有。"
                                       f"结果：等级类的检查（用等级没声明、等级倒退）全都不跑。"
                                       f"加 --fix 会把题材档刷进 config"})
    except (OSError, ValueError, TypeError, KeyError) as e_gp:
        print(f"! 题材档检查跳过：{type(e_gp).__name__}: {e_gp}", file=sys.stderr)


def _outline_check_blocked(ctx, m, warnings):
    """机检阻断项：doctor 不跑 check 的话，带硬伤的书会被当成健康。"""
    # 机检阻断项：doctor 不跑 check 的话，带硬伤的书会被当成健康
    blocked_list = []
    for c in m["chapters"]:
        if c.get("status") != "ok":
            continue
        fpc = ctx.rel("chapters", f"CN-{c['chapter']:03d}.md")
        if not os.path.exists(fpc):
            continue
        try:
            _v, _items, _w = _run_check(ctx, strip_md_title(read_text(fpc)), c["chapter"])
            blk = [x["code"] for x in _items if x.get("severity") == "block"]
            if blk:
                blocked_list.append((c["chapter"], blk))
        except (OSError, ValueError, TypeError, KeyError):
            continue
    if blocked_list:
        det = "；".join(f"第 {n} 章 {','.join(codes)}" for n, codes in blocked_list[:5])
        warnings.append({"code": "D_CHECK_BLOCKED", "fixable": False, "severity": "block",
                         "detail": f"{len(blocked_list)} 章机检不通过：{det}。"
                                   f"有阻断项时导出会被拒，先改到清零"})


def _outline_merged_dead(fs, warnings):
    """并入了一个自己也被放弃的伏笔：那几条线索等于被静默删掉。"""
    # 并入了一个自己也被放弃的伏笔：那几条线索等于被静默删掉
    by_id_all = {f.get("id"): f for f in fs}
    dead_targets = {}
    for f in fs:
        r = f.get("abandon_reason") or ""
        m2 = re.search(r"并入(FS-\d+)", r)
        if m2:
            tgt = by_id_all.get(m2.group(1))
            if tgt and tgt.get("status") == "abandoned":
                dead_targets.setdefault(m2.group(1), []).append(f.get("id"))
    if dead_targets:
        det = "；".join(f"{t}（自己已放弃）← {v}" for t, v in list(dead_targets.items())[:3])
        warnings.append({"code": "D_FORESHADOW_MERGED_INTO_DEAD", "fixable": False,
                         "severity": "block",
                         "detail": f"{sum(len(v) for v in dead_targets.values())} 条伏笔被并入了"
                                   f"一个自己也标了放弃的伏笔，等于这些线索被静默删除：{det}。"
                                   f"要么把它们并到一个还活着的伏笔上，要么单独保留"})


def _outline_shadow_overload(ctx, fs, warnings):
    """单章计划收太多 + 计划章超出全书总章数。"""
    # 单章计划收太多：一章揭晓十几条线索，等于一条都没写透
    from collections import Counter as _Cnt
    per_ch = _Cnt(f["plan_resolve"] for f in fs
                  if f.get("status") == "open" and isinstance(f.get("plan_resolve"), int))
    heavy = [(n, k) for n, k in per_ch.items() if k > 5]
    if heavy:
        heavy.sort(key=lambda x: -x[1])
        det = "、".join(f"第 {n} 章 {k} 条" for n, k in heavy[:4])
        warnings.append({"code": "D_FORESHADOW_OVERLOADED", "fixable": False, "severity": "warn",
                         "detail": f"有章节计划收的伏笔太多：{det}。"
                                   f"一章收十几条，等于一条都没写透——读者记不住，也来不及感受。"
                                   f"三条路：把一部分挪到前面几章、合并问同一件事的重复线索、"
                                   f"或明确标 abandoned"})

    # 计划章超出全书总章数：定了个收不到的地方
    total_ch = max((x.get("chapter") for x in
                    (read_json(ctx.rel("outline", "chapters.json"), []) or [])), default=0)
    if total_ch:
        out_of_range = [(f.get("id"), f.get("plan_resolve")) for f in fs
                        if isinstance(f.get("plan_resolve"), int) and f["plan_resolve"] > total_ch]
        if out_of_range:
            warnings.append({"code": "D_FORESHADOW_PLAN_OUT_OF_RANGE", "fixable": False,
                             "severity": "warn",
                             "detail": f"{len(out_of_range)} 条伏笔的计划回收章超出大纲范围"
                                       f"（全书只排到第 {total_ch} 章）：{out_of_range[:5]}"})


def _outline_resolve_unverified(ctx, fs, warnings):
    """假收：标了已收，但正文里没有这条的痕迹。"""
    # 假收：标了已收，但正文里根本没有这条的痕迹。
    # 目的不是抓作者，是防「为了消警告随手标个收」。
    stop = {"谁", "的", "了", "在", "是", "把", "什么", "为什么", "怎么", "哪", "有", "和", "跟"}
    for f in fs:
        if f.get("status") != "resolved":
            continue
        rc = f.get("resolved_chapter")
        if not isinstance(rc, int):
            continue
        fp3 = ctx.rel("chapters", f"CN-{rc:03d}.md")
        if not os.path.exists(fp3):
            continue
        try:
            body3 = read_text(fp3)
        except OSError:
            continue
        desc = str(f.get("desc") or "")
        # 取 desc 里的实词片段（2–4 字），至少一个该出现在正文里
        # 只用 3–4 字片段：2 字太容易碰巧命中（「门口」「放在」这种）
        grams = [desc[i:i+k] for k in (3, 4)
                 for i in range(max(0, len(desc) - k + 1))]
        grams = [g for g in grams if not any(x in g for x in stop) and g.strip()]
        if not grams:
            continue
        if not any(g in body3 for g in grams):
            warnings.append({
                "code": "D_FORESHADOW_RESOLVE_UNVERIFIED", "fixable": False, "severity": "warn",
                "detail": f"伏笔 {f.get('id')}「{desc[:26]}」标为第 {rc} 章收，"
                          f"但第 {rc} 章正文里没出现「{desc[:26]}」里的词。"
                          f"可能是换了说法真收了，也可能没写——自己看一遍："
                          f"真收了就把 desc 改成本章实际用的说法；没写就改回 open 重定计划章"})


def _outline_overdue(ctx, m, fs, warnings):
    """该收未收：计划回收章已过，但还挂着 open。"""
    # 该收未收：计划回收章已过，但还挂着 open
    written_max = max([c["chapter"] for c in m["chapters"] if c.get("status") == "ok"] or [0])
    overdue = []
    for f in fs:
        plan = f.get("plan_resolve")
        if not isinstance(plan, int) or f.get("status") != "open":
            continue
        # 归档即定稿：写到计划章就该收，不等过一章
        if written_max >= plan:
            overdue.append((f.get("id"), plan, written_max - plan))
    if overdue:
        overdue.sort(key=lambda x: -x[2])
        worst = overdue[0]
        detail = (f"{len(overdue)} 条伏笔过了计划回收章还没收："
                  + "、".join(f"{i}（计划 {p}" + (f"，已过 {d} 章" if d else "，本章就该收") + "）"
                             for i, p, d in overdue[:4])
                  + ("…" if len(overdue) > 4 else "")
                  + f"。最久的是 {worst[0]}，已过 {worst[2]} 章。"
                  + "要么下一章收，要么改 plan_resolve")
        # 到了计划章就是不收也该报 warn：归档即定稿，过了这一章就是欠账
        warnings.append({"code": "D_FORESHADOW_OVERDUE_SOON", "fixable": False,
                         "severity": "warn", "detail": detail})


def _outline_no_plan(fs, warnings):
    """未收伏笔没定回收章（append 顺序在最后，与原实现一致）。"""
    no_plan = [f.get("id") for f in fs
               if f.get("status") == "open" and not isinstance(f.get("plan_resolve"), int)
               and not f.get("defer_volume")]
    if no_plan:
        warnings.append({"code": "D_FORESHADOW_NO_PLAN", "fixable": False, "severity": "warn",
                         "detail": f"{len(no_plan)} 条未收伏笔没定回收章："
                                   f"{no_plan[:6]}{'…' if len(no_plan)>6 else ''}。"
                                   f"补法：在 facts/foreshadow.json 对应条加 plan_resolve（整数章号）。"
                                   f"不定则 W_FORESHADOW_OVERDUE 永远不触发，逾期也发现不了"})


def _diag_records(ctx, m, warnings):
    """manifest 记录必备字段。"""
    for c in m["chapters"]:
        n = c.get("chapter")
        missing = [k for k in ("chapter", "status", "volume_no") if k not in c or c[k] is None]
        if c.get("status") == "ok":
            cf = c.get("chapter_file") or {}
            if not cf or not cf.get("sha256") or "words" not in cf:
                missing.append("chapter_file")
        if missing:
            warnings.append({"code": "D_RECORD_INCOMPLETE", "fixable": False, "severity": "warn",
                             "detail": f"第 {n} 章 manifest 记录缺字段 {missing}。"
                                       f"跑 `archive --chapter {n} --force` 重建记录"})


def _diag_derived(ctx, m, warnings):
    """派生数据：摘要、delta、审查报告是否齐、是否被改过。"""
    # 目录整体缺失时报一条，别逐章刷屏
    ok_ch = [c for c in m["chapters"] if c.get("status") == "ok"]
    if ok_ch and not os.path.isdir(ctx.rel("summaries")):
        warnings.append({"code": "D_DIR_MISSING", "fixable": True, "severity": "warn",
                         "detail": f"summaries/ 目录整个不存在，{len(ok_ch)} 章的摘要全没。"
                                   f"加 --fix 建目录，再对每章跑 archive --force 重建"})
    if ok_ch and not os.path.isdir(ctx.rel("facts", "delta")):
        warnings.append({"code": "D_DIR_MISSING", "fixable": True, "severity": "warn",
                         "detail": f"facts/delta/ 目录整个不存在，{len(ok_ch)} 章的 delta 全没"})

    has_sm_dir = os.path.isdir(ctx.rel("summaries"))
    has_dl_dir = os.path.isdir(ctx.rel("facts", "delta"))
    for c in m["chapters"]:
        if c.get("status") != "ok":
            continue
        n = c["chapter"]
        cur_hash = (c.get("chapter_file") or {}).get("sha256")

        sm = ctx.rel("summaries", f"CN-{n:03d}.json")
        if has_sm_dir and not os.path.exists(sm):
            warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                             "detail": f"第 {n} 章 摘要 json 缺失。跑 `archive --chapter {n} --force` 重建"})
        else:
            try:
                rec = read_json(sm) or {}
            except Exception as e:
                warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                 "detail": f"第 {n} 章 摘要 json 读不了（{type(e).__name__}），已算坏。"
                                           f"跑 `archive --chapter {n} --force` 重建"})
                rec = {}
            if not isinstance(rec, dict):
                warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                 "detail": f"第 {n} 章 摘要 json 顶层不是对象。"
                                           f"跑 `archive --chapter {n} --force` 重建"})
                rec = {}
            if rec.get("based_on") and cur_hash and rec["based_on"] != cur_hash:
                warnings.append({"code": "D_SUMMARY_DRIFT", "fixable": False, "severity": "warn",
                                 "detail": f"第 {n} 章 摘要基于旧版正文。跑 `archive --chapter {n} --force` 重建"})
            sm_md = ctx.rel("summaries", f"CN-{n:03d}.md")
            rec_md = (c.get("summary") or {}).get("sha256")
            if rec_md and os.path.exists(sm_md) and sha256_file(sm_md) != rec_md:
                warnings.append({"code": "D_SUMMARY_DRIFT", "fixable": False, "severity": "warn",
                                 "detail": f"第 {n} 章 摘要 md 被改过（hash 对不上）。跑 `archive --chapter {n} --force` 重建"})
            man_words = (c.get("chapter_file") or {}).get("words")
            if rec.get("words") is not None and man_words is not None and rec["words"] != man_words:
                warnings.append({"code": "D_SUMMARY_DRIFT", "fixable": False, "severity": "warn",
                                 "detail": f"第 {n} 章 摘要 json 记 {rec['words']} 字、manifest 记 {man_words} 字，"
                                           f"不一致。跑 `archive --chapter {n} --force` 重建"})

        dl = ctx.rel("facts", "delta", f"CN-{n:03d}.json")
        if has_dl_dir and not os.path.exists(dl):
            warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                             "detail": f"第 {n} 章 delta 缺失。跑 `archive --chapter {n} --force` 重建"})


def _diag_review(ctx, m, warnings):
    """审查报告与审核结论（P0-2 的可见面）。

    六档：
    - 缺 review6（`D_REVIEW_SHALLOW`，info，现状保留）
    - 有 review6 但没下结论 / 已审未过（`D_REVIEW_PENDING`，info，按书 1 条）
    - 迁移前的历史通过值（`D_REVIEW_LEGACY`，info，按书 1 条）
    - passed=true 但没审核凭据（`D_REVIEW_UNVERIFIED`，warn，按书 1 条）
    - 结论过期：conclude 之后 review6 或正文被改过（`D_REVIEW_STALE`，warn，按书 1 条）
    - legacy 与结论自相矛盾（`D_REVIEW_STATE_CONFLICT`，warn，逐章）

    legacy 定 info 不动 doctor 退出码（那是已知的历史欠账，不是新错）；
    `D_REVIEW_UNVERIFIED` 定 warn：passed=true 却连一句结论都没有，
    这种「通过」在 g3 / complete 眼里算数，在证据链上却是空的——必须让人看见。
    """
    ok_ch = [c for c in (m.get("chapters") or [])
             if isinstance(c, dict) and c.get("status") == "ok" and not c.get("void")]

    for c in ok_ch:
        n = c["chapter"]
        rp = ctx.rel("reviews", f"CN-{n:03d}.md")
        if not os.path.exists(rp):
            warnings.append({"code": "D_REVIEW_LOST", "fixable": False, "severity": "warn",
                             "detail": f"第 {n} 章审查报告缺失（不可恢复）"})
            continue
        try:
            txt = read_text(rp)
        except OSError:
            txt = ""
        if f"第 {n} 章" not in txt:
            warnings.append({"code": "D_REVIEW_FOREIGN", "fixable": False, "severity": "warn",
                             "detail": f"第 {n} 章 的审查报告不是本章的。"
                                       f"跑 `archive --chapter {n} --force` 重建"})
        elif "machine_only" in txt:
            # 有六视角报告就不算「仅机检」
            r6 = ctx.rel("reviews", f"CN-{n:03d}.review6.md")
            if os.path.exists(r6):
                continue
            warnings.append({"code": "D_REVIEW_SHALLOW", "fixable": False, "severity": "info",
                             "detail": f"第 {n} 章仅机检，六视角未审。"
                                       f"跑 `review --chapter {n}` 出检查包，"
                                       f"结论写 reviews/CN-{n:03d}.review6.md"})

    legacy_ch, pend_none, pend_false, conflicts, unverified, stale = [], [], [], [], [], []
    for c in ok_ch:
        n = c["chapter"]
        rev = c.get("review")
        leg = _legacy(rev)
        passed = rev.get("passed") if isinstance(rev, dict) else None
        if leg and (passed is None or passed is False):
            conflicts.append((n, passed))
            continue
        if leg:
            legacy_ch.append(n)
            continue
        if passed is True and not rev.get("concluded_at"):
            # passed=true 却连 concluded_at 都没有：这个「通过」没有凭据（P0-2）。
            # 正常只有迁移前的老数据会这样——既没打 legacy 标、也没真审过。
            unverified.append(n)
            continue
        if passed is True:
            fresh_ok, flags = _review_fresh(ctx, c)
            if not fresh_ok:
                # 结论在、凭据也在，但 review6/正文在 conclude 之后改过了（P1-9）
                stale.append((n, flags))
                continue
        if passed is None:
            pend_none.append(n)
        elif passed is False:
            pend_false.append(n)

    if stale:
        head = "、".join(str(n) for n, _ in stale[:10])
        tail_ch = f" 等共 {len(stale)} 章" if len(stale) > 10 else " 章"
        reasons = "；".join(f"第 {n} 章：{'、'.join(fl)}" for n, fl in stale[:5])
        warnings.append({
            "code": "D_REVIEW_STALE", "fixable": False, "severity": "warn",
            "detail": (f"{len(stale)} 章的审核结论过期（`review --conclude` 之后 review6.md 或正文"
                       f"被改过）：第 {head}{tail_ch}。{reasons}。"
                       f"结论是给旧版本下的，g3 与上章闸门会把它当未通过。"
                       f"修法：重看 review6.md → `review --chapter N --conclude pass|fail "
                       f"--note \"一句\"` 重下一遍结论（会重新钉住当前的两个 sha）"),
        })

    if unverified:
        head = "、".join(str(x) for x in unverified[:10])
        tail_ch = f" 等共 {len(unverified)} 章" if len(unverified) > 10 else " 章"
        warnings.append({
            "code": "D_REVIEW_UNVERIFIED", "fixable": False, "severity": "warn",
            "detail": (f"{len(unverified)} 章 passed=true 但没有审核凭据（review.concluded_at 为空、"
                       f"也未打 legacy 标）：第 {head}{tail_ch}。这种「通过」g3 与 complete 都认，"
                       f"但没有任何人审过的痕迹。修法：存量历史值一次性补标 "
                       f"`migrate --mark-review-legacy`（转成 D_REVIEW_LEGACY 欠账），"
                       f"或逐章真审：`review --chapter N` 出包 → 写 review6.md → "
                       f"`review --chapter N --conclude pass|fail --note \"一句\"`"),
        })

    if legacy_ch:
        head = "、".join(str(x) for x in legacy_ch[:10])
        tail_ch = f" 等共 {len(legacy_ch)} 章" if len(legacy_ch) > 10 else " 章"
        # 凭据通过率：ok 章里「有 concluded_at 且 note 非空」的占多少。
        # 分子分母同一批章（ok 且非 void），别拿全部章做分母糊出一个好看的数字。
        credited = sum(
            1 for c in ok_ch
            if isinstance(c.get("review"), dict)
            and c["review"].get("concluded_at")
            and str(c["review"].get("note") or "").strip())
        warnings.append({
            "code": "D_REVIEW_LEGACY", "fixable": False, "severity": "info",
            "detail": (f"{len(legacy_ch)} 章是迁移前的历史审核值（review.legacy=true）："
                       f"第 {head}{tail_ch}。字面 passed=true，但没人真审过。"
                       f"有凭据通过率 {credited}/{len(ok_ch)}（ok 章中有 concluded_at 且 note 非空 的章 / ok 章总数）。"
                       f"补法：重审一章就 `review --chapter N` 出包 → 写 "
                       f"reviews/CN-NNN.review6.md → `review --chapter N --conclude pass|fail "
                       f"--note \"一句\"`；审过的章自动清掉 legacy 标记，这条计数随之下降"),
        })

    if pend_none or pend_false:
        bits = []
        if pend_none:
            bits.append(f"未结论 {len(pend_none)} 章（第 "
                        + "、".join(str(x) for x in pend_none[:10]) + " 章"
                        + ("……" if len(pend_none) > 10 else "") + "）")
        if pend_false:
            bits.append(f"已审未过 {len(pend_false)} 章（第 "
                        + "、".join(str(x) for x in pend_false[:10]) + " 章"
                        + ("……" if len(pend_false) > 10 else "") + "）")
        warnings.append({
            "code": "D_REVIEW_PENDING", "fixable": False, "severity": "info",
            "detail": ("；".join(bits)
                       + "。未结论的：跑 `review --chapter N` 出包、写 review6.md、再 "
                         "`review --chapter N --conclude pass|fail --note \"一句\"`；"
                         "已审未过的：按 review6.md 列的问题改正文，重新归档后再 `--conclude pass`"),
        })

    for n, passed in conflicts:
        warnings.append({
            "code": "D_REVIEW_STATE_CONFLICT", "fixable": False, "severity": "warn",
            "detail": (f"第 {n} 章 review 状态自相矛盾：legacy=true 而 "
                       f"passed={'null' if passed is None else str(passed).lower()}。"
                       f"legacy 只表示「迁移前写入的历史通过值」，不该和未结论/未过同时出现。"
                       f"多半是手改 manifest 或迁移写错：跑 "
                       f"`review --chapter {n} --conclude pass|fail --note \"一句\"` 重下一遍结论"),
        })


def _diag_gate_unreachable(ctx, m, warnings):
    """批边界章提醒：到那一章时 g3 会拦，而区间里还有没归档好的章 → 提前说。

    判据与 `_check_gates` 的 g3 分支同源（b=(num-1)，b%step==0 且 b>=step），
    只是把「拦」变成「提前告警」：写到边界才发现前一批验收不了，返工最贵。
    """
    step = _batch_step(ctx.cfg)
    gates = m.get("gates") if isinstance(m.get("gates"), dict) else {}
    g3 = gates.get("g3")
    chs = [c for c in (m.get("chapters") or []) if isinstance(c, dict) and not _is_void(c)]
    for c in chs:
        n = _int_or(c.get("chapter"))
        b = n - 1
        if b % step != 0 or b < step:
            continue
        # 覆盖判定（>=），与 `_check_gates` 的 g3 分支同口径：已验收覆盖到 b 即算过
        covered = (isinstance(g3, dict) and bool(g3.get("confirmed_at"))
                   and _int_or(g3.get("to")) >= b)
        if covered:
            continue
        # 与 `_confirm_gate` 的 g3 同源：同一个 `_g3_bad`，同一套 bad 口径（P1-1）。
        bad = _g3_bad(ctx, m, b - step + 1, b)[0]
        if bad:
            warnings.append({
                "code": "D_GATE_UNREACHABLE", "fixable": False, "severity": "warn",
                "detail": (f"第 {n} 章是第 {b // step} 批之后的第一章，但第 "
                           f"{b - step + 1}–{b} 章里还有没归档好的章：{bad[:10]}。"
                           f"这批 g3 验收过不了，写到第 {n} 章会被拦。"
                           f"先把这些章归档到 status=ok 并下审核结论，再 "
                           f"`set --gate g3 --confirm`"),
            })


def _jsonl_tail(path, max_bytes=65536, max_lines=200):
    """尾部读（P2-1）：最多最后 ~64KB、最多取最后 200 行 → (行数, 最后一条, 坏行数)。

    以前从头扫全文：日志只增不减，越写越慢。现在 seek 到 size-64KB 再读；被截断的
    第一行整行丢掉（它多半是半截 JSON，不能算坏行）。
    坏行不再静默跳过：照实计数返回，调用方据此报 D_LOG_BROKEN。
    """
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        if size > max_bytes:
            fh.seek(size - max_bytes)
            fh.readline()          # 丢掉窗口开头那半行
        raw = fh.read()
    text = raw.decode("utf-8")     # 编码坏了照旧抛 UnicodeDecodeError（→ D_LOG_UNREADABLE）
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()][-max_lines:]
    count, bad, last = 0, 0, {}
    for s in lines:
        count += 1
        try:
            obj = json.loads(s)
        except ValueError:
            bad += 1
            continue
        if isinstance(obj, dict):
            last = obj
    return count, last, bad


LOG_FILES = ("gates.jsonl", "version.jsonl", "evidence.jsonl",
             "hard_lock.jsonl", "review.jsonl")


def _diag_tx_leftover(ctx, m, warnings):
    """上一次 archive 没走完留下的 `.staging/archive-tx-*/journal.json`（P2-2，warn）。

    只认带 journal 的目录：那是一次确实开始过、没走到收尾的归档（manifest 是原子写不会半截，
    但 summaries / refs / cold / review 可能只落了一半）。没有 journal 的老式空目录不报——
    那不是「没走完的事务」，只是旧版本没清干净的壳。
    """
    st = ctx.rel(".staging")
    if not os.path.isdir(st):
        return
    left = []
    try:
        names = sorted(os.listdir(st))
    except OSError:
        return
    for name in names:
        if not name.startswith("archive-tx-"):
            continue
        jp = os.path.join(st, name, "journal.json")
        if not os.path.isfile(jp):
            continue
        try:
            j = read_json(jp, {}) or {}
        except (OSError, ValueError):
            j = {}
        ch = j.get("chapter")
        left.append(f"{name}（第 {ch if ch is not None else '?'} 章，pid {j.get('pid', '?')}）")
    if not left:
        return
    warnings.append({
        "code": "D_TX_LEFTOVER", "fixable": False, "severity": "warn",
        "detail": (f"{len(left)} 个 archive 事务没走完就断了：{'、'.join(left[:5])}"
                   + (f" 等 {len(left)} 个" if len(left) > 5 else "")
                   + "。manifest 是原子写（不会写半截），但摘要/refs/cold/审查报告可能只落了一半。"
                     "修法：`archive --chapter N --force` 把那一章重跑一遍——下次任何 archive "
                     "开始前也会自动清掉这些残留并记 logs/gates.jsonl action=tx_cleanup；"
                     "确认不要了也可手工删 `.staging/archive-tx-*`"),
    })


def _diag_logs(ctx, m, warnings):
    """留痕的可读面（P0-3 / P1-7）：五个 jsonl 各报「行数 + 最后一条的时间与动作」。

    返回一段留痕摘要**字符串**，由 doctor 作为独立「留痕」段输出——不再塞进
    warnings 当一条 info 项（P1-7）：它每次都在，会让项数永远 ≥1，
    「全部检查通过，无问题」那句话就永远走不到。
    文件不存在算「无记录」（不算问题：新书本来就没有）；读失败记 warn；
    有坏行记 D_LOG_BROKEN（info，逐文件，不吞）。
    """
    parts, unreadable, broken = [], [], []
    for name in LOG_FILES:
        p = ctx.rel("logs", name)
        if not os.path.exists(p):
            parts.append(f"{name} 无记录")
            continue
        try:
            n, last, bad = _jsonl_tail(p)
        except (OSError, UnicodeDecodeError) as e:
            unreadable.append((name, f"{type(e).__name__}: {e}"))
            parts.append(f"{name} 读失败")
            continue
        if n == 0:
            parts.append(f"{name} 无记录（0 行）")
            continue
        act = last.get("action") or last.get("gate") or last.get("cmd") or "—"
        bad_txt = f"，含 {bad} 行坏行" if bad else ""
        parts.append(f"{name} 尾部 {n} 行{bad_txt}，最后一条 {last.get('at') or '—'}（{act}）")
        if bad:
            broken.append((name, bad, n))
    for name, why in unreadable:
        warnings.append({
            "code": "D_LOG_UNREADABLE", "fixable": False, "severity": "warn",
            "detail": (f"logs/{name} 读不了（{why}）。留痕文件坏了或权限不对，"
                       f"工具看不到这段历史了。先确认文件没被截断/改坏，别删——"
                       f"删了这段历史就彻底没了"),
        })
    for name, bad, n in broken:
        warnings.append({
            "code": "D_LOG_BROKEN", "fixable": False, "severity": "info",
            "detail": (f"logs/{name} 尾部 {n} 行里有 {bad} 行不是合法 JSON。"
                       f"日志追加时断电/磁盘满会留下半截行；不影响判据（只看最后一条能解析的），"
                       f"但那段记录确实丢了。要留证据就别删它；接着往下写即可"),
        })
    return "留痕：" + "；".join(parts)


def _diag_evidence(ctx, m, warnings):
    """已收 / 已揭示、但台账里没有正文依据的条目：只列清单，不阻断任何命令。

    严重度定 info 而不是 warn（契约第 5 节）：doctor 的 bad = severity != info，
    bad 非空就会把四本书一起从「已完成 · 全部检查通过」打成「部分完成」，与真正该处理
    的 warn（脏章、hash 不一致）混在一起，用户第一眼会以为工具坏了。而且证据缺失不参与
    任何判定（check / export / complete 都不读它），它不是欠债，是「待补的说明」。
    为保证它仍然可操作，detail 里直接写补法——那一行不依赖 ACTION 表（ACTION 只显示
    非 info 项）。
    """
    spec = (("foreshadow", "伏笔", "已收（status=resolved）", "resolved_chapter"),
            ("canon", "设定", "已揭示（revealed=true）", "revealed_at"))
    for kind, cn_name, what, ch_key in spec:
        fname = EVIDENCE_LEDGER[kind]
        try:
            obj = read_json(ctx.rel("facts", fname), None)
        except (OSError, ValueError):
            continue        # 读不了由 D_DATA_MISSING 报，这里不重复刷屏
        if obj is None:
            continue
        items = obj.get("items") if isinstance(obj, dict) else None
        if not isinstance(items, list):
            continue
        missing = []
        for x in items:
            if not isinstance(x, dict) or not x.get("id"):
                continue
            if not _effective(kind, x):
                continue
            if x.get("evidence"):
                continue
            missing.append(x)
        if not missing:
            continue
        with_note = sum(1 for x in missing if x.get("evidence_note"))
        ids = "、".join(f"{x['id']}（第 {x.get(ch_key) or '?'} 章）" for x in missing[:20])
        more = f"… 另有 {len(missing) - 20} 条" if len(missing) > 20 else ""
        warnings.append({
            "code": "D_EVIDENCE_MISSING", "fixable": False, "severity": "info",
            "detail": (f"{len(missing)} 条{cn_name}{what}但没有正文依据"
                       + (f"（其中 {with_note} 条写了 note 说明）" if with_note else "")
                       + f"：{ids}{more}。"
                       + "补法：写一个 JSON 文件 "
                       + "[{\"kind\":\"" + kind + "\",\"id\":\"" + str(missing[0].get("id"))
                       + "\",\"chapter\":" + str(missing[0].get(ch_key) or 1)
                       + ",\"quote\":\"正文里连续 10–30 个字\"}]，再跑 "
                       + f"`novelctl --book {ctx.book_id} facts --evidence-patch 文件.json`；"
                       + "原句找不回就把 quote 换成 note 写清原因。"
                       + "不阻断 export 与完结"),
        })


def _diag_display_null(ctx, m, warnings):
    """非 void 章缺展示号（display_index 为 null/缺失）→ warn，去 rebuild 重编（P1-6）。

    展示号只影响导出的排序与分章命名。缺了会让 export 抛 TypeError（已兜底成物理章号，
    但那不是「正常书该有的状态」）：多半是手改 manifest 或迁移半途。
    """
    missing = []
    for c in (m.get("chapters") or []):
        if not isinstance(c, dict) or _is_void(c):
            continue
        if c.get("display_index") is None:
            missing.append(_int_or(c.get("chapter")))
    if not missing:
        return
    missing.sort()
    warnings.append({
        "code": "D_DISPLAY_NULL", "fixable": False, "severity": "warn",
        "detail": (f"{len(missing)} 章缺展示号（display_index=null）：{missing[:20]}"
                   + (f"… 另有 {len(missing) - 20} 章" if len(missing) > 20 else "")
                   + "。导出会拿物理章号兜底，排序不一定对——跑一次 "
                     "`rebuild` 重编展示号（void 章本来就是 null，属正常）"),
    })


def _diag_coldchain(ctx, m, warnings):
    """版本链存在性：version=N 时 archives/cold 里 v1..vN 是否齐全。

    只核存在性、**不做 sha 回溯复核**（契约 §4.7）：快照会被「同版本重归档」覆盖
    （dundao-001 CN-001 的快照记的是 v2 的摘要，而 cold v1 仍是首版内容），
    拿事后快照回测 sha 会造出一条永久误报。
    """
    gaps = []
    for c in m["chapters"]:
        if not isinstance(c, dict) or c.get("void") or c.get("status") != "ok":
            continue
        n = c.get("chapter")
        ver = c.get("version") or 1
        if not isinstance(n, int) or isinstance(ver, bool) or not isinstance(ver, int) or ver < 1:
            continue
        lost = [v for v in range(1, ver + 1) if not os.path.exists(_cold_path(ctx, n, v))]
        if lost:
            gaps.append((n, ver, lost))
    if not gaps:
        return
    head = f"{len(gaps)} 章版本链断了："
    detail = ("、".join(f"第 {n} 章 version={ver} 缺 v{','.join(str(v) for v in lost)}"
                        for n, ver, lost in gaps[:10])
              + (f"；另有 {len(gaps) - 10} 章" if len(gaps) > 10 else ""))
    warnings.append({
        "code": "D_VERSION_GAP", "fixable": False, "severity": "warn",
        "detail": (head + detail
                   + "。版本链断了就翻不回那一版——从正文备份找回后放回原文件名，"
                     "或把 version 改回链上还在的最大号（改完跑 rebuild 核对）"),
    })


def cmd_doctor(args, ctx):
    """体检：11 项检查，汇总成一条命令。各项由 _diag_* 负责。

    锁：不带 `--fix` 是只读，取读锁；带 `--fix` 会写 manifest（卷章数重算 + state.save）
    与 config（题材档），所以取**写锁**（P0-6c）——不能拿读锁写盘。
    """
    tok = state.acquire(ctx.book_dir, "write" if args.fix else "read", blocking=True)
    warnings = []
    n_fixed = 0     # --fix 修掉了几项（FIXED 收据里的数字，也是「已修复 N 项」的表头来源）
    trace_text = ""  # 留痕摘要：独立一段，不进 warnings、不占项数、不进 bad（P1-7）
    try:
        _diag_dirs(ctx, None, warnings)
        try:
            m = state.load(ctx.book_dir)
        except state.StateError as e:
            return emit(ctx, {"error": e.code, "msg": e.msg}, e.msg, EXIT_ERR)

        _diag_hash(ctx, m, warnings)
        _diag_volume(ctx, m, warnings)
        _diag_outline(ctx, m, warnings)
        _diag_records(ctx, m, warnings)
        _diag_derived(ctx, m, warnings)
        _diag_evidence(ctx, m, warnings)      # D_EVIDENCE_MISSING（info，只列清单）
        _diag_display_null(ctx, m, warnings)  # D_DISPLAY_NULL（warn，缺展示号）
        _diag_coldchain(ctx, m, warnings)     # D_VERSION_GAP（warn，只核存在性）
        _diag_review(ctx, m, warnings)        # 审查结论六档（info×3 / warn×3）
        _diag_gate_unreachable(ctx, m, warnings)   # D_GATE_UNREACHABLE（warn，提前告警）
        _diag_tx_leftover(ctx, m, warnings)   # D_TX_LEFTOVER（warn，archive 没走完的残留）
        trace_text = _diag_logs(ctx, m, warnings)  # 留痕摘要（独立段）+ 读失败/坏行进 warnings

        # 事实数据的结构（坏了会让 check 静默跳过）
        # canon 和 timeline 缺了会让「设定揭示」「时间倒退」两类检查整个失效，
        # 只报「没有」不报「坏」，因为这两份是随写作逐步长出来的。
        for rel, must, name in (("facts/state.json", dict, "state"),
                                ("facts/timeline.json", dict, "timeline"),
                                ("facts/canon.json", dict, "canon")):
            fp2 = ctx.rel("facts", rel.split("/")[-1]) if "/" not in rel else ctx.rel(*rel.split("/"))
            if not os.path.exists(fp2):
                if name == "canon":
                    warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                     "detail": "facts/canon.json 不存在。没有它，"
                                               "「哪些设定已经揭示」无从判断——写后面的章会重复揭或提前揭。"
                                               "从 bible 里把要揭示的设定摘出来，建成 canon 条目"})
                elif name == "timeline":
                    warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                     "detail": "facts/timeline.json 不存在。没有它，"
                                               "时间倒退检查整类失效，写出「第 5 章在 3 号、第 6 章在 2 号」也发现不了。"
                                               "补抽各章 delta 的 story_day，合并后会重建"})
                continue
            try:
                obj = read_json(fp2, None)
            except Exception as e:
                warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                 "detail": f"{rel} 读不了（{type(e).__name__}），相关检查会静默跳过"})
                continue
            if obj is not None and not isinstance(obj, must):
                warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                 "detail": f"{rel} 顶层应是对象，现在是 {type(obj).__name__}，相关检查会静默跳过"})
            elif isinstance(obj, dict):
                for k3, t3 in (("events", list), ("chapters", dict)):
                    if k3 in obj and not isinstance(obj[k3], t3):
                        warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                         "detail": f"{rel} 的 `{k3}` 应是{t3.__name__}，"
                                                   f"现在是 {type(obj[k3]).__name__}"})

        dl_dir = ctx.rel("facts", "delta")
        if os.path.isdir(dl_dir):
            for f2 in sorted(os.listdir(dl_dir)):
                if not re.fullmatch(r"CN-\d{3}\.json", f2):
                    continue
                try:
                    dobj = read_json(os.path.join(dl_dir, f2), None)
                except Exception as e:
                    warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                     "detail": f"delta/{f2} 读不了（{type(e).__name__}），这章事实算坏"})
                    continue
                if not isinstance(dobj, dict):
                    warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                     "detail": f"delta/{f2} 顶层不是对象，重新导入"})
                elif "changes" not in dobj:
                    warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                     "detail": f"delta/{f2} 缺 `changes` 字段。空的写 []，"
                                               f"否则这章事实算坏，重新导入"})
                elif not isinstance(dobj["changes"], list):
                    warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                                     "detail": f"delta/{f2} 的 changes 应是数组，现在是 "
                                               f"{type(dobj['changes']).__name__}"})

        data_dir = os.path.join(os.path.dirname(__file__), "..", "data")
        if not os.path.exists(os.path.join(data_dir, "banned_words.txt")):
            warnings.append({"code": "D_DATA_MISSING", "fixable": False, "severity": "warn",
                             "detail": "banned_words.txt 不存在，硬禁词检查失效"})

        if args.fix and any(w["fixable"] for w in warnings):
            state.ensure_dirs(ctx.book_dir)
            # 题材档刷进 config
            if any(w["code"] == "D_GENRE_PROFILE_MISSING" for w in warnings):
                try:
                    gp = load_genre_profile(ctx.cfg.get("genre"))
                    cfp = os.path.join(ctx.book_dir, "book.config.json")
                    raw = read_json(cfp, {}) or {}
                    if gp.get("level_ladder"):
                        raw["level_ladder"] = gp["level_ladder"]
                    if gp.get("level_aliases"):
                        raw["level_aliases"] = gp["level_aliases"]
                    if gp.get("chapters_per_volume"):
                        raw.setdefault("chapters_per_volume", gp["chapters_per_volume"])
                    if gp.get("chapter_words"):
                        raw.setdefault("chapter_words", gp["chapter_words"])
                    raw["genre_profile"] = {"title": gp.get("title"), "source": gp.get("source")}
                    atomic_write_json(cfp, raw)
                except (OSError, ValueError, TypeError, KeyError) as e_sy:
                    print(f"! 题材档写入失败：{type(e_sy).__name__}: {e_sy}", file=sys.stderr)
            for v in m["volumes"]:
                v["chapter_count"] = sum(
                    1 for c in m["chapters"] if not c.get("void")
                    and c["volume_no"] == v["volume_no"] and c["status"] == "ok")
            state.save(ctx.book_dir, m)
            n_fixed = sum(1 for w in warnings if w["fixable"])
            warnings = [w for w in warnings if not w["fixable"]] + [
                {"code": "FIXED", "fixable": False,
                 "detail": f"可修项已处理（{n_fixed} 项）"}]
    finally:
        state.release(tok)

    if not warnings:
        # 真·干净：一项都不报（留痕不再算一项，P1-7）。留痕仍作为独立段给人看。
        lines = ["已完成 · doctor：全部检查通过，无问题"]
        if trace_text:
            lines += ["", trace_text]
        return emit(ctx, {"status": "completed", "warnings": [], "trace": trace_text},
                    "\n".join(lines), EXIT_OK)
    # 按严重度排序 + 每条给一个「该做什么」，让它直接照着做，不用人转述
    ORDER = {"block": 0, "err": 1, "warn": 2, "info": 3}
    warnings.sort(key=lambda w: ORDER.get(w.get("severity"), 9))
    # FIXED 是「已修好」的收据，不是待办（P2-7）：它没有 severity，之前被算进 bad，
    # 于是 --fix 修完还退 1，用户以为没修好。bad 只留真待办。
    bad = [w for w in warnings
           if w.get("severity") != "info" and w.get("code") != "FIXED"]

    ACTION = {
        "D_CHECK_BLOCKED": "把那几章的阻断项改到清零（机检会告诉你具体哪条）",
        "D_FORESHADOW_MERGED_INTO_DEAD": "把并进死伏笔的线索挪到还开着的伏笔上，或者单独留着",
        "D_FORESHADOW_NO_PLAN": "给这几条定回收章；确定不写的标 abandoned 并写理由",
        "D_FORESHADOW_OVERDUE_SOON": "这几条到了计划章还没收：真收了就去 delta 标收，没收就改计划章",
        "D_FORESHADOW_OVERLOADED": "把这些章要收的伏笔匀一些到前面，或合并问同一件事的",
        "D_FORESHADOW_PLAN_CONFLICT": "计划章和那章的「不许揭晓」冲突了，把 plan_resolve 改到能收的那章",
        "D_FORESHADOW_RESOLVE_UNVERIFIED": "这几条标了已收但正文没对不上，自己看一遍：真收了改 desc，没写改回 open",
        "D_HASH_MISMATCH": "正文改过没重归档：重新归档、重抽事实",
        "D_VERSION_GAP": "版本链断了：从正文备份把缺的那版放回 archives/cold/CN-NNN.vN.md，"
                         "或把 version 改回链上还在的最大号（改完跑 rebuild 核对）",
        "D_REVIEW_SHALLOW": "这几章只有机检，补六视角审核",
        "D_REVIEW_LEGACY": "这些章的历史审核值没人核过：抽一章重审并 --conclude，标会自动清掉",
        "D_REVIEW_UNVERIFIED": "passed=true 但没有凭据：存量补标 `migrate --mark-review-legacy`，"
                               "或逐章 review --conclude 写进一句真结论",
        "D_REVIEW_STALE": "结论过期（review6/正文改过）：重跑 review --chapter N --conclude 重下结论",
        "D_REVIEW_PENDING": "没下结论的跑 review --conclude；已审未过的按 review6.md 改",
        "D_REVIEW_STATE_CONFLICT": "legacy 与结论自相矛盾：重跑一次 review --conclude 定成一种状态",
        "D_GATE_UNREACHABLE": "写到那一章会撞 g3：先把前一批的章归档好并确认 g3",
        "D_TX_LEFTOVER": "上一次 archive 没走完：重跑 `archive --chapter N --force`"
                         "（下次归档也会自动清掉这些残留并记 logs/gates.jsonl action=tx_cleanup）",
        "D_DISPLAY_NULL": "跑一次 rebuild 重编展示号（display_index），导出顺序才准",
        "D_LOG_UNREADABLE": "留痕文件读不了：确认没被截断/改坏，别删",
        "D_LOG_BROKEN": "留痕里有坏行（断电/磁盘满留下的半截行）：别删，接着往下写即可",
        "D_REVIEW_LOST": "审查报告丢了，重新归档会重新生成",
        "D_SUMMARY_DRIFT": "摘要基于旧正文，重新归档重建",
        "D_DATA_MISSING": "按上面说的补：canon 从 bible 摘、timeline 补抽 delta、摘要重新归档",
        "D_FORESHADOW_NO_REASON": "给这些条补 abandon_reason：为什么不要这条线了",
        "D_LEVEL_UNMAPPED": "把正文里的等级写法补进 config 的 level_aliases，或改成阶梯里的写法",
        "D_VOLUME_EMPTY": "这卷全是作废章：补正文，或者删卷",
        "D_SCHEMA_TOO_NEW": "用新版工具打开这本书",
        "D_LOCK_STALE": "加 --fix 删掉过期锁",
        "D_CONFIG_CHANGED": "跑一次 rebuild 重算派生（章节字数、卷长这类口径变了）",
        "D_FACTS_MERGE_SKIPPED": "跑一次 `facts --merge` 看完整清单，逐条改 delta："
                                 "位置/物品写 ID 不写名字；计划章改晚了就把 delta 里的旧标记删掉",
        "D_OUTLINE_INCOMPLETE": "大纲缺字段，补 deliver 和 reveal_plan",
        "D_VOLUME_MISMATCH": "卷区间和章对不上，用 chapter/volume 命令调",
        "D_RECORD_INCOMPLETE": "manifest 记录缺字段，跑 rebuild 重算",
        "D_REF_DANGLING": "目录里有未登记的章，归档它；文件名不合规的改回来",
        "D_REVIEW_SUGGESTIONS": "不用逐条改；写下一章之前翻一眼最近的建议",
        "D_FORESHADOW_PLAN_OUT_OF_RANGE": "计划章超出大纲范围了，改到大纲内",
        "D_DIR_MISSING": "建目录，或跑 init",
        "D_MANIFEST_BROKEN": "manifest 结构坏了，从 cold 留档和正文重建",
        "D_CONFIG_BROKEN": "config 读不了，检查 book.config.json",
    }

    if bad:
        head = f"部分完成 · doctor：{len(warnings)} 项"
    elif n_fixed:
        # 只剩 FIXED（+ 若干提示）：修完了就是成了，不拿「部分完成」唬人（P2-7）
        head = (f"已完成 · 已修复 {n_fixed} 项"
                + (f"（另有 {len(warnings) - 1} 项提示，不影响使用）" if len(warnings) > 1 else ""))
    else:
        head = f"已完成 · doctor：{len(warnings)} 项（均为提示，不影响使用）"
    lines = [head]
    for w in warnings:
        sev = w.get("severity")
        tag = "" if sev != "info" else "（提示）"
        lines.append(f"  [{w['code']}] {w['detail']}{tag}" + ("（可修）" if w["fixable"] else ""))
        act = ACTION.get(w.get("code"))
        if act and sev != "info":
            lines.append(f"      → {act}")
    if trace_text:
        lines.append("")
        lines.append(trace_text)
    if bad:
        lines.append("")
        lines.append("按上面的顺序做完，再往下写。不用等人确认。")
    return emit(ctx, {"status": "partial" if bad else "completed", "warnings": warnings,
                      "trace": trace_text},
                "\n".join(lines), EXIT_WARN if bad else EXIT_OK)


# ---------------- main ----------------

def build_parser():
    p = argparse.ArgumentParser(
        prog="novelctl",
        description="网文写作技能 CLI。管理一本书的写作、检查、归档与导出。",
        epilog=(
            "常用流程：\n"
            "  1. novelctl --book mybook init --title 书名 --genre 悬疑 --audience 男频\n"
            "  2. novelctl --book mybook check --chapter 1\n"
            "  3. novelctl --book mybook archive --chapter 1\n"
            "  4. novelctl --book mybook export --by-volume\n"
            "跑 `novelctl --book X <命令> --help` 看单个命令的用法与示例。\n"
            "\n并发与等锁：默认 `--lock-timeout 0`（不等待，拿不到锁立即 E_LOCKED）；\n"
            "  多人共用一台机 / 脚本里必等就显式给：novelctl --book mybook --lock-timeout 2 archive --chapter 3\n"
            "\n退出码：0 成 / 1 提示 / 2 拦（判据没过，整改后可继续）/ 3 错（命令·参数·数据不对）\n"
            "E_ 码 → 退出码的单点表：scripts/novelctl.py 的 EXIT_OF（一个码只在一处定退出码）"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("--root", default=".", help="工作区根目录，默认当前目录")
    p.add_argument("--book", help="book_id，即 novels/ 下的目录名（selftest 不需要）")
    p.add_argument("--json", action="store_true", help="输出 JSON（给程序读）")
    p.add_argument("--lock-timeout", type=float, default=state.DEFAULT_LOCK_TIMEOUT,
                   metavar="SEC",
                   help="等锁最多几秒；默认 0：拿不到锁立即失败（E_LOCKED）；"
                        "传 N 秒则最多等 N 秒（如 --lock-timeout 2）")
    sub = p.add_subparsers(dest="cmd", required=True)

    F = argparse.RawDescriptionHelpFormatter

    # 让 --json / --lock-timeout 也能写在子命令后面。default=SUPPRESS 避免覆盖全局值。
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--json", action="store_true", default=argparse.SUPPRESS,
                        help="输出 JSON（也可写在命令后）")
    common.add_argument("--lock-timeout", type=float, default=argparse.SUPPRESS,
                        dest="lock_timeout", metavar="SEC",
                        help="等锁最多几秒；默认 0（拿不到锁立即失败），如 --lock-timeout 2")

    s = sub.add_parser(
        "init", help="建书目录、config 与 manifest 骨架",
        description="建一本书的完整骨架。config 不存在时按参数生成，其余字段用默认值。",
        epilog="示例：novelctl --book wuyin init --title 雾隐之城 --genre 悬疑 --audience 男频\n"
               "      novelctl --book wuyin init --words 2000:2600 --cpv 25 --batch 5",
        formatter_class=F, parents=[common])
    s.add_argument("--force", action="store_true", help="已存在时重建 manifest")
    s.add_argument("--title", help="书名，默认用 book_id")
    s.add_argument("--genre", help="题材，默认都市")
    s.add_argument("--audience", choices=["男频", "女频"], help="频道，签约后不可改")
    s.add_argument("--platform", choices=["tomato"], help="平台，默认番茄")
    s.add_argument("--pov", choices=["third_limited", "third_omniscient", "first"],
                   help="视角，默认第三人称限知")
    s.add_argument("--words", help="单章字数区间，如 2500:3000")
    s.add_argument("--batch", type=int, help="每批确认章数，默认 10")
    s.add_argument("--cpv", type=int, help="每卷章数，默认 30")
    s.add_argument("--target", type=int, help="全书目标字数，默认 900000")

    sub.add_parser(
        "view", help="生成状态视图 bible/view.md（写命令：会补 manifest 里的 draft 章）",
        description="把 manifest、bible、facts 汇总成九个区块的可读视图。"
                    "会写 bible/view.md，并把 outline 里新出现的章补进 manifest——"
                    "所以视作写命令（取写锁），可反复跑。",
        epilog="示例：novelctl --book wuyin view",
        formatter_class=F, parents=[common])

    s = sub.add_parser(
        "check", help="机检一章、一个文件或全部章",
        description=(
            "跑 script 类检查码。章模式下会额外输出合同核对清单——"
            "deliver/forbid 的语义兑现机器判不了，必须你自己逐条过。"),
        epilog="示例：novelctl --book wuyin check --chapter 3\n"
               "      novelctl --book wuyin check --all\n"
               "      novelctl --book wuyin check --src 草稿.md",
        formatter_class=F, parents=[common])
    s.add_argument("--chapter", type=int, help="章号（物理号）")
    s.add_argument("--src", help="检查任意 md 文件，不写进项目")
    s.add_argument("--all", action="store_true", help="检查所有已写的章")
    s.add_argument("--limit", type=int, help="配合 --all，只查前 N 章")

    s = sub.add_parser(
        "archive", help="归档一章（事务写）",
        description=(
            "按固定顺序写入派生物并更新 manifest，失败即停在半路不留脏状态。"
            "归档前会先跑一遍 check（有阻断项则拒），再过四道闸门（g0 选型 / g1 设定 / "
            "g2 大纲 / g3 每批验收——没确认就 E_GATE_UNCONFIRMED），再过上章闸门"
            "（上一章缺 delta / 缺 review6 / 没 --conclude / 结论过期都拦）与硬锁。"),
        epilog="示例：新书先把闸门逐道确认（四道各一次）：\n"
               "      novelctl --book wuyin set --gate g0 --confirm\n"
               "      novelctl --book wuyin set --gate g1 --confirm\n"
               "      novelctl --book wuyin set --gate g2 --confirm\n"
               "      novelctl --book wuyin archive --chapter 3\n"
               "      novelctl --book wuyin archive --chapter 3 --force（已归档时强制重来；"
               "越不过闸门）\n"
               "      novelctl --book wuyin set --gate g3 --confirm（批末验收：每 --batch 章一次）\n"
               "      novelctl --book wuyin archive --chapter 3 --confirm-hard CHAR-001.level "
               "--confirm-reason \"修正笔误\"（放行一条 lock=hard 改动）",
        formatter_class=F, parents=[common])
    s.add_argument("--chapter", type=int, required=True, help="章号")
    s.add_argument("--force", action="store_true", help="已归档也重来一次")
    s.add_argument("--allow-blocked", action="store_true", help="有阻断项也强行归档（不推荐）")
    s.add_argument("--confirm-hard", action="append", metavar="ENTITY.field",
                   help="确认一条 lock=hard 设定改动，可重复（如 CHAR-001.level）；"
                        "不许通配 ENTITY.* 或 all")
    s.add_argument("--confirm-reason", metavar="TEXT",
                   help="放行理由（修正 / 推翻原设定），给了 --confirm-hard 就必须给")

    s = sub.add_parser(
        "export", help="导出分章、全书、分卷 txt",
        description="按展示号导出。void 章不导出，dirty 章拒绝导出。",
        epilog="示例：novelctl --book wuyin export --by-volume\n"
               "      novelctl --book wuyin export --out 发布稿",
        formatter_class=F, parents=[common])
    s.add_argument("--by-volume", action="store_true", help="另出一份分卷 txt")
    s.add_argument("--format", default="txt", help="输出格式，当前只支持 txt")
    s.add_argument("--out", help="输出目录，默认 export/")

    s = sub.add_parser(
        "rebuild", help="让 manifest 与磁盘对齐",
        description=(
            "重算 hash 与字数、把改过的章标 dirty、补缺失的派生骨架、重编展示号。"
            "注意：它只把「正文变了」标出来，不会消除 dirty——消除靠重新 archive。"),
        epilog="示例：novelctl --book wuyin rebuild --dry-run（只看要做什么）\n"
               "      novelctl --book wuyin rebuild",
        formatter_class=F, parents=[common])
    s.add_argument("--dry-run", action="store_true", help="只预演，不落盘")

    s = sub.add_parser(
        "complete", help="全书完结 / 重开",
        description="标完结前会检查未收伏笔与脏章，有就拒绝。",
        epilog="示例：novelctl --book wuyin complete\n      novelctl --book wuyin complete --reopen",
        formatter_class=F, parents=[common])
    s.add_argument("--reopen", action="store_true", help="重开，继续写")

    s = sub.add_parser(
        "migrate", help="schema 迁移 / 存量审核值打标",
        description="把 manifest 升到新的 schema 版本（当前只有一个版本）；"
                    "--mark-review-legacy 给存量章的历史通过值打 review.legacy 标。",
        epilog="示例：novelctl --book wuyin migrate --to 2\n"
               "      novelctl --book wuyin migrate --mark-review-legacy",
        formatter_class=F, parents=[common])
    s.add_argument("--to", type=int, help="目标 schema 版本")
    s.add_argument("--mark-review-legacy", action="store_true",
                   help="给 review.passed=true 且还没有 legacy 键的存量章打标（幂等）")

    s = sub.add_parser(
        "selftest", help="自检：临时目录跑一遍核心流程",
        description="验证这套工具在你这台机器上能正常跑。结束时删掉临时目录。",
        epilog="示例：novelctl selftest",
        formatter_class=F, parents=[common])

    s = sub.add_parser(
        "chapter", help="章号操作：插入 / 删除 / 合并 / 换卷",
        description=("插入会重编号并重命名文件，删除只标 void（正文移入 archives/cold）。"
                     "带 --dry-run 先看会动什么。"),
        epilog="示例：novelctl --book wuyin chapter\n"
               "      novelctl --book wuyin chapter --move 5 --volume 2\n"
               "      novelctl --book wuyin chapter --insert-after 3 --dry-run",
        formatter_class=F, parents=[common])
    g2 = s.add_argument_group("操作")
    g2.add_argument("--insert-after", type=int, help="在这一章之后插入空位")
    g2.add_argument("--remove", type=int, help="标 void 删这一章")
    g2.add_argument("--merge", dest="merge_num", type=int, nargs=2, help="合并相邻两章")
    g2.add_argument("--move", type=int, help="换卷的章号")
    g2.add_argument("--volume", dest="volume_no", type=int, help="目标卷号")
    g2.add_argument("--dry-run", action="store_true", help="只预演不写")

    s = sub.add_parser(
        "volume", help="卷管理：加卷 / 调区间 / 删卷 / 重算",
        description="改卷区间不会动正文。删卷要求该卷没有已写的章。",
        epilog="示例：novelctl --book wuyin volume\n"
               "      novelctl --book wuyin volume --add --title 卷二 --chapter-span 30\n"
               "      novelctl --book wuyin volume --expand 1 --to 40 --dry-run",
        formatter_class=F, parents=[common])
    g = s.add_argument_group("操作")
    g.add_argument("--add", action="store_true", help="加一卷")
    g.add_argument("--title", help="新卷标题")
    g.add_argument("--chapter-span", type=int, default=30, help="新卷章数，默认 30")
    g.add_argument("--vol-goal", help="卷目标")
    g.add_argument("--expand", type=int, help="扩这一卷")
    g.add_argument("--shrink", type=int, help="缩这一卷")
    g.add_argument("--to", type=int, help="新的末章号")
    g.add_argument("--remove", type=int, help="删这一卷")
    g.add_argument("--roll", action="store_true", help="重算各卷章节数")
    g.add_argument("--dry-run", action="store_true", help="只预演不写")

    s = sub.add_parser(
        "diff", help="对比同一章的两个版本",
        description=("版本来自 archives/cold/CN-NNN.vN.md（每次归档留一份）。"
                     "版本号写 0 表示当前正文。"),
        epilog="示例：novelctl --book wuyin diff --a 5:1 --b 5:2\n"
               "      novelctl --book wuyin diff --a 5:1 --b 5:0",
        formatter_class=F, parents=[common])
    s.add_argument("--a", required=True, help="旧版，格式 章号:版本")
    s.add_argument("--b", required=True, help="新版，格式 章号:版本")

    s = sub.add_parser(
        "review", help="出六视角检查包 / 下审核结论",
        description=("机器能判的三项（节奏/文风/连续性）直接给结论，"
                     "另三项（人物/剧情逻辑/读者视角）列清依据待判。"
                     "结论写成 reviews/CN-NNN.review6.md，再跑 --conclude 把结论写进 manifest。"
                     "不下结论（passed 一直是 null）下一章归档会被 E_REVIEW_NOT_CONCLUDED 拦；"
                     "conclude 后 review6/正文再被改，结论算过期（D_REVIEW_STALE）。"),
        epilog="示例：顺序不能反（先出包 → 写 review6.md → 再 conclude）：\n"
               "      novelctl --book wuyin review --chapter 11\n"
               "      # 按检查包逐项判，把结论写进 reviews/CN-011.review6.md（六段标题齐）\n"
               "      novelctl --book wuyin review --chapter 11 --conclude pass "
               "--note \"节奏偏慢但人物立住\"\n"
               "      novelctl --book wuyin review --chapter 11 --conclude degraded "
               "--note \"有硬伤但放行\"（degraded 记 passed=false）",
        formatter_class=F, parents=[common])
    s.add_argument("--chapter", type=int, required=True, help="章号")
    s.add_argument("--conclude", choices=["pass", "fail", "degraded"],
                   help="下六视角结论：pass 通过 / fail 未过 / degraded 降级通过"
                        "（degraded 与 fail 都写 passed=false，另记 conclusion 存原词）")
    s.add_argument("--note", help="配合 --conclude，一句结论（必填）")

    s = sub.add_parser(
        "style", help="看 / 重算文风指纹",
        description=("看文风指纹。--learn 从已写章自算；--src 从参考书样本学并可加权重；"
                     "--preview 看合并结果，--compare 看两本差异，--reset 清空参考书。"),
        epilog="示例：novelctl --book wuyin style\n      novelctl --book wuyin style --learn",
        formatter_class=F, parents=[common])
    s.add_argument("--learn", action="store_true", help="从已写正文重算")
    s.add_argument("--src", help="参考书文件，逗号分隔多个")
    s.add_argument("--labels", help="参考书名字，逗号分隔，与 --src 对应")
    s.add_argument("--weights", help="权重，逗号分隔，与 --src 对应")
    s.add_argument("--preview", action="store_true", help="显示加权合并后的指令")
    s.add_argument("--compare", type=int, help="对比前两本参考书（或参考书与本书实写）")
    s.add_argument("--reset", action="store_true", help="清空参考书")

    s = sub.add_parser(
        "context", help="算出写这一章该注入什么",
        description=(
            "按 §6.5 选出本章相关设定（reveal_plan 命中 + must_happen 点名 + 上章摘要出现的实体），"
            "再按 05-writing 的八项配额与 6000 字符预算拼成输入包。"
            "写章前跑这个，不要凭记忆注入。"),
        epilog="示例：novelctl --book wuyin context --chapter 11",
        formatter_class=F, parents=[common])
    s.add_argument("--chapter", type=int, required=True, help="章号")

    s = sub.add_parser(
        "facts", help="事实提取：查看 / 导入 / 合并 delta",
        description=(
            "管理每章的事实 delta。field 只六种：level/location/alive/holds/known/relations。"
            "holds/known/relations 写「变更后的完整值」，不是增量。"
            "delta 由模型读正文后产出，本命令负责校验与合并。"),
        epilog="示例：novelctl --book wuyin facts --chapter 1\n"
               "      novelctl --book wuyin facts --chapter 1 --import d1.json\n"
               "      novelctl --book wuyin facts --merge\n"
               "      novelctl --book wuyin facts --merge --confirm-hard CHAR-001.alive "
               "--confirm-reason \"推翻原设定：他确实死了\"\n"
               "      novelctl --book wuyin facts --state",
        formatter_class=F, parents=[common])
    s.add_argument("--chapter", type=int, help="章号")
    s.add_argument("--import", dest="import_from", help="导入一份 delta JSON 文件")
    s.add_argument("--merge", action="store_true", help="把 delta 应用进 state.json")
    s.add_argument("--state", action="store_true", help="显示当前 state")
    s.add_argument("--evidence-patch", metavar="FILE",
                   help="给已生效的结论补正文依据（JSON 数组），任一条不过整批不写盘")
    s.add_argument("--evidence-source", choices=["human", "model"], default="human",
                   help="补证据的来源，默认 human；写进 logs/evidence.jsonl，便于事后按来源抽查")
    s.add_argument("--confirm-hard", action="append", metavar="ENTITY.field",
                   help="确认一条 lock=hard 设定改动，可重复（如 CHAR-001.level）；"
                        "不许通配 ENTITY.* 或 all")
    s.add_argument("--confirm-reason", metavar="TEXT",
                   help="放行理由（修正 / 推翻原设定），给了 --confirm-hard 就必须给")

    s = sub.add_parser(
        "impact", help="改设定之前，看会牵动哪些章",
        description="只读。扫正文、章节目录的 deliver/forbid、标题，列出被这个实体影响的章并分级。",
        epilog="示例：novelctl --book wuyin impact --id CHAR-002\n"
               "      novelctl --book wuyin impact --id ITEM-001 --field desc",
        formatter_class=F, parents=[common])
    s.add_argument("--id", required=True, help="实体 ID，如 CHAR-002")
    s.add_argument("--field", help="只看某个字段（当前仅作提示，扫的仍是整个实体）")

    s = sub.add_parser(
        "rename", help="改实体名字（默认只改 bible）",
        description="改一个实体的名字与别名。默认只动 bible，不碰正文——"
                    "加 --in-text 才级联改正文与章节合同（会把这些章标 dirty）。"
                    "不加 --yes 时只预览。",
        epilog="示例：novelctl --book wuyin rename --from 罗海川 --to 罗海（预览）\n"
               "      novelctl --book wuyin rename --from 罗海川 --to 罗海 --yes\n"
               "      novelctl --book wuyin rename --from 罗海川 --to 罗海 --yes --in-text",
        formatter_class=F, parents=[common])
    s.add_argument("--from", dest="from_name", required=True, help="旧名")
    s.add_argument("--to", required=True, help="新名")
    s.add_argument("--yes", action="store_true", help="确认执行（不加只预览）")
    s.add_argument("--in-text", action="store_true", help="连正文与章节合同一起改")
    s.add_argument("--text-only", action="store_true",
                   help="只改正文与章节合同，不碰 bible（bible 已改过时用）")

    s = sub.add_parser(
        "set", help="改章状态，或确认/回退四道闸门",
        description="手动改一章的状态，或确认/回退一道闸门（g0 选型 / g1 设定 / "
                    "g2 大纲 / g3 每批验收）。改成 void 后要跑一次 rebuild 重编展示号。",
        epilog="示例：novelctl --book wuyin set --chapter 5 --status dirty\n"
               "      novelctl --book wuyin set --chapter 5 --status void\n"
               "      novelctl --book wuyin set --gate g0 --confirm\n"
               "      novelctl --book wuyin set --gate g3 --confirm --to 20 --note \"第 11–20 章验收通过\"\n"
               "      novelctl --book wuyin set --gate g2 --reset（连带清 g3，已有章不受影响）",
        formatter_class=F, parents=[common])
    s.add_argument("--chapter", type=int, help="章号")
    s.add_argument("--status",
                   choices=["draft", "ok", "dirty", "blocked", "orphan", "void"],
                   help="目标状态")
    s.add_argument("--gate", choices=["g0", "g1", "g2", "g3"],
                   help="闸门：g0 选型 / g1 设定 / g2 大纲 / g3 每批验收")
    s.add_argument("--confirm", action="store_true", help="配合 --gate，确认（校验判据）")
    s.add_argument("--reset", action="store_true", help="配合 --gate，回退（连带清下游闸门）")
    s.add_argument("--note", help="配合 --gate，确认/回退时的自述，写进 gates 与日志")
    s.add_argument("--to", type=int, help="配合 --gate g3 --confirm，覆盖验收结束章（补登历史批用）")
    s.add_argument("--backfill", action="store_true",
                   help="配合 --gate g3 --confirm：把区间内「事实未抽」（delta_ok=false）的章"
                        "记账放行，写进 gates.g3.backfilled 与 logs/gates.jsonl（note 仍是 --note 的原话）。"
                        "不放宽判据（脏章/未结论照样拦）")

    s = sub.add_parser(
        "doctor", help="体检：找出目录缺失、hash 不一致、报告缺失",
        description="检查 11 项。可修项（如目录缺失）加 --fix 自动补"
                    "（--fix 会写 manifest 与 config，取写锁；不带为只读，取读锁）。",
        epilog="示例：novelctl --book wuyin doctor\n"
               "      novelctl --book wuyin doctor --fix",
        formatter_class=F, parents=[common])
    s.add_argument("--fix", action="store_true", help="自动修可修项")
    return p


def _fail(args, code, msg):
    """异常路径的统一出口：与 emit() 的 P2-8 口径对齐。

    `--json` 时给 `{"error": code, "msg": …}`（机器读得到码），否则照旧打 stderr。
    以前异常（E_LOCKED / E_MANIFEST_BROKEN / E_CONFIG_BROKEN …）只打人话，
    `--json` 拿到空 stdout——「程序怎么知道是 E_LOCKED 还是 E_IO」没答案。
    """
    if getattr(args, "json", False):
        print(json.dumps({"error": code, "msg": msg}, ensure_ascii=False, indent=2))
    else:
        print(msg, file=sys.stderr)
    return EXIT_ERR


def main(argv=None):
    args = build_parser().parse_args(argv)
    # 本次进程的等锁上限（P2-4）：全局 --lock-timeout 落到 state 模块级默认上，
    # 各命令里的 state.acquire(...) 不用逐个传。
    state.LOCK_TIMEOUT = args.lock_timeout
    if args.cmd == "selftest":
        return cmd_selftest(args, None)
    if not args.book:
        print("✗ 要指定哪本书：`--book <目录名>`（novels/ 下的目录）", file=sys.stderr)
        return EXIT_ERR
    try:
        ctx = Ctx(args.root, args.book, args.json)
    except config.ConfigError as e:
        if args.cmd == "init":
            cfg_path = os.path.join(os.path.abspath(args.root), "novels",
                                    args.book, "book.config.json")
            if not os.path.exists(cfg_path):
                try:
                    create_default_config(os.path.abspath(args.root), args.book, args)
                except config.ConfigError as ce:
                    return _fail(args, ce.code, ce.msg)
                try:
                    ctx = Ctx(args.root, args.book, args.json)
                except config.ConfigError as e2:
                    return _fail(args, e2.code, e2.msg)
            else:
                return _fail(args, e.code, e.msg)
        else:
            return _fail(args, e.code, e.msg)

    handlers = {
        "init": cmd_init, "view": cmd_view, "check": cmd_check,
        "archive": cmd_archive, "doctor": cmd_doctor, "export": cmd_export,
        "rebuild": cmd_rebuild, "set": cmd_set, "complete": cmd_complete, "migrate": cmd_migrate,
    "selftest": cmd_selftest, "chapter": cmd_chapter, "volume": cmd_volume, "diff": cmd_diff, "review": cmd_review, "style": cmd_style, "context": cmd_context, "facts": cmd_facts, "impact": cmd_impact, "rename": cmd_rename,
    }
    try:
        return handlers[args.cmd](args, ctx)
    except state.StateError as e:
        return _fail(args, e.code, e.msg)
    except config.ConfigError as e:
        return _fail(args, e.code, e.msg)
    except EncodingError as e:
        return _fail(args, e.code, e.msg)
    except PermissionError as e:
        where = e.filename or "目标路径"
        print(f"✗ 没有写入权限：{where}。请检查目录权限，或换一个有写权限的位置", file=sys.stderr)
        return EXIT_ERR
    except OSError as e:
        where = e.filename or "目标路径"
        print(f"✗ 文件操作失败（{e.strerror or e.__class__.__name__}）：{where}。"
              f"请检查磁盘空间、路径是否存在、是否有只读挂载", file=sys.stderr)
        return EXIT_ERR


if __name__ == "__main__":
    sys.exit(main())
