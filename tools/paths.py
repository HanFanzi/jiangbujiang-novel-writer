#!/usr/bin/env python3
"""从代码里抽数据路径，重新生成 references/paths.md。

为什么要这个工具：验证数据时手写路径出过错 6 次
（facts/style_profile.json 实际在 style/style.json 之类）。
路径只认代码里的 ctx.rel(...)，不认记忆。

两种模式：
  python3 jiangbujiang-novel-writer/tools/paths.py            重写 references/paths.md（唯一写盘模式）
  python3 jiangbujiang-novel-writer/tools/paths.py --check    只比对不写盘：一致 exit 0，过期 exit 1
      加 --book <id> 再核对文件型路径在当前书里有没有实例

`--check` 不写盘是硬约定（P1-17 / P2-11）：审计工具会调它，审计不该改仓库文件。
"""
import difflib
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 留痕文件名的兜底清单：与 novelctl.py 的 LOG_FILES 一致。
# 正常走静态扫描（_append_log 调用 + LOG_FILES 常量），这条只在两者都扫不到时兜底。
LOGS_FALLBACK = ("gates.jsonl", "version.jsonl", "evidence.jsonl",
                 "hard_lock.jsonl", "review.jsonl")


def _log_names(src):
    """从 novelctl.py 源码里抽 logs/*.jsonl 的文件名（P1-12）。

    两个来源取并集：`_append_log(ctx, "x.jsonl", ...)` 的实际写点 + `LOG_FILES` 常量。
    只抄 LOG_FILES 会漏掉「常量没登记但真在写」的日志；只扫调用会漏掉「常量列了还没写」的。
    """
    names = set(re.findall(r'_append_log\(\s*ctx\s*,\s*"([^"]+\.jsonl)"', src))
    m = re.search(r"LOG_FILES\s*=\s*\(([^)]*)\)", src, re.S)
    if m:
        names |= set(re.findall(r'"([^"]+\.jsonl)"', m.group(1)))
    return names or set(LOGS_FALLBACK)


def collect():
    srcs = [os.path.join(ROOT, "scripts", "novelctl.py")]
    libdir = os.path.join(ROOT, "lib")
    srcs += [os.path.join(libdir, f) for f in os.listdir(libdir) if f.endswith(".py")]
    paths = {}
    for f in srcs:
        t = open(f, encoding="utf-8").read()
        for m in re.finditer(r'ctx\.rel\(\s*([^)]+)\)', t):
            parts = re.findall(r'"([^"]+)"|f"([^"]+)"', m.group(1))
            seg = [re.sub(r"\{[^}]*\}", "{N}", a or b) for a, b in parts]
            p = "/".join(x for x in seg if x and x != "/")
            if not p or p == "{N}" or p.startswith("/") or "//" in p:
                continue
            paths.setdefault(p, set()).add(os.path.basename(f))
    # logs/ 下的留痕文件是拼出来的（"logs" 目录 + 文件名），ctx.rel 只抓到目录，
    # 单独从 _append_log / LOG_FILES 抽文件名补成 logs/<name>。
    main_src = open(srcs[0], encoding="utf-8").read()
    for name in sorted(_log_names(main_src)):
        paths.setdefault(f"logs/{name}", set()).add("novelctl.py")
    return sorted((p, "文件" if "." in p.split("/")[-1] else "目录",
                   ",".join(sorted(w))) for p, w in paths.items())


def render(rows):
    out = ["# 数据路径清单（从代码自动提取，勿手写）", "",
           "**用途**：验证数据时必须照这份清单查，不靠记忆猜路径。", "",
           "重新生成：`python3 jiangbujiang-novel-writer/tools/paths.py`",
           "只校对不改盘：`python3 jiangbujiang-novel-writer/tools/paths.py --check`", "",
           "| 路径 | 类型 | 用到它的代码 |", "|---|---|---|"]
    out += [f"| `{p}` | {k} | {w} |" for p, k, w in rows]
    out += ["", "**历史上猜错过的**", "",
            "| 猜成 | 实际 |", "|---|---|",
            "| `facts/style_profile.json` | `style/style.json` |",
            "| `facts/style_notes.json` | `style/user_profile.json` |", ""]
    return "\n".join(out)


def check_instances(rows, book):
    """--book：文件型且带 {N} 的路径，在这本书里应有至少一个实例。只报告，不改退出码。"""
    base = os.path.join(os.path.dirname(ROOT), "novels", book)
    miss = []
    for p, k, _ in rows:
        if k != "文件" or "{N}" not in p:
            continue
        pat = os.path.join(base, re.sub(r"\{N\}", "*", p))
        if not glob.glob(pat):
            miss.append(p)
    print(f"  未找到实例的路径 {len(miss)} 个（可能是可选文件）：{miss[:6]}")


if __name__ == "__main__":
    rows = collect()
    dst = os.path.join(ROOT, "references", "paths.md")
    new = render(rows)
    old = open(dst, encoding="utf-8").read() if os.path.exists(dst) else ""
    book = None
    if "--book" in sys.argv:
        i = sys.argv.index("--book")
        book = sys.argv[i + 1] if len(sys.argv) > i + 1 else None

    if "--check" in sys.argv:
        # 只比对，不写盘。审计会调这条路——审计不该改仓库文件。
        if old == new:
            print(f"一致 · references/paths.md（{len(rows)} 个路径）")
            rc = 0
        else:
            diff = "".join(difflib.unified_diff(
                old.splitlines(True), new.splitlines(True),
                "references/paths.md（盘上）", "references/paths.md（从代码提取）"))
            print(diff.rstrip() or "（只有空白/换行差异）")
            print(f"✗ references/paths.md 与代码不一致（代码里有 {len(rows)} 个路径）。"
                  f"修法：跑 `python3 jiangbujiang-novel-writer/tools/paths.py` 重写；"
                  f"--check 只比对，不会替你改文件")
            rc = 1
        if book:
            check_instances(rows, book)
        sys.exit(rc)

    # 默认模式才写盘：先写同目录临时文件再 replace，避免写一半留下残缺清单
    tmp = dst + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(new)
    os.replace(tmp, dst)
    print(f"已生成 {os.path.relpath(dst, ROOT)}：{len(rows)} 个路径")
    if book:
        check_instances(rows, book)
