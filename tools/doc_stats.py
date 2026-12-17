#!/usr/bin/env python3
"""用代码真值校对文档里的规模数字（P1-17）。

文档里写死的行数 / 命令数 / 检查码数 / selftest 步数一定会过期
（references/code-audit.md 里的 5313 / 64 / 9 就是这么烂掉的）。
这里现算一遍真值，再和文档逐处比；只有 `--fix` 才改文档。不依赖第三方库。

用法：
  python3 jiangbujiang-novel-writer/tools/doc_stats.py          打印真值 + 逐处比对（不改文件）
  python3 jiangbujiang-novel-writer/tools/doc_stats.py --check  同默认，但过期时 exit 1（给 CI/审计用）
  python3 jiangbujiang-novel-writer/tools/doc_stats.py --fix    把过期数字改写成真值

校对目标：references/code-audit.md（规模/命令/码表/selftest）、SKILL.md（selftest 步数）。
"""
import glob
import os
import re
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _count_lines(paths):
    n = 0
    for p in paths:
        with open(p, encoding="utf-8") as fh:
            n += len(fh.read().splitlines())
    return n


def stats():
    """现算代码真值。口径与 tools/audit.py 的 static 一致。"""
    main = os.path.join(ROOT, "scripts", "novelctl.py")
    libs = sorted(glob.glob(os.path.join(ROOT, "lib", "*.py")))
    tools = sorted(glob.glob(os.path.join(ROOT, "tools", "*.py")))
    src = open(main, encoding="utf-8").read()
    src_all = src + "".join(open(f, encoding="utf-8").read() for f in libs)
    codes = set(re.findall(r'"(B_[A-Z_]+|W_[A-Z_]+|I_[A-Z_]+|D_[A-Z_]+|E_[A-Z_]+)"', src_all))
    by = {k: sum(1 for c in codes if c.startswith(k + "_")) for k in ("B", "W", "I", "D", "E")}
    cmds = sorted(set(re.findall(r'sub\.add_parser\(\s*\n?\s*"([a-z]+)"', src)))
    steps = len(re.findall(r'^\s*step\("', src, re.M))
    return {
        "total": _count_lines([main] + libs + tools),
        "novelctl": _count_lines([main]),
        "lib": _count_lines(libs),
        "tools": _count_lines(tools),
        "n_tools": len(tools),
        "cmds": len(cmds),
        "codes": len(codes),
        "by": by,
        "steps": steps,
    }


# 文档里要校对的四处（每处：说明、匹配正则、期望写法）
SCALE_LINE = "**规模**：{total:,} 行（novelctl {novelctl:,} / lib {lib:,} / tools {n_tools} 个）"
CMD_LINE = ("**命令** {cmds} 个 · **检查码** {codes} 个"
            "（B {by[B]} / W {by[W]} / I {by[I]} / D {by[D]} / E {by[E]}）")
RE_SCALE = re.compile(r"^\*\*规模\*\*：.*$", re.M)
RE_CMD = re.compile(r"^\*\*命令\*\*.*$", re.M)
RE_STEP_CN = re.compile(r"(`selftest`（)\d+( 步）)")       # code-audit.md 的写法
RE_STEP_SK = re.compile(r"(`selftest`，)\d+( 步)")         # SKILL.md 的写法

DOC_AUDIT = os.path.join("references", "code-audit.md")
DOC_SKILL = os.path.join("SKILL.md")


def _fixed(text, kind):
    """把 kind 指定文档里的过期数字换成真值，返回 (新文本, 改动描述列表)。"""
    s = stats()
    out, changes = text, []
    if kind == "audit":
        for label, rx, want in (("规模行", RE_SCALE, SCALE_LINE.format(**s)),
                                ("命令行", RE_CMD, CMD_LINE.format(**s))):
            m = rx.search(out)
            if m and m.group(0) != want:
                changes.append(f"{label}：`{m.group(0)}` → `{want}`")
                out = out[:m.start()] + want + out[m.end():]
        new, n = RE_STEP_CN.subn(lambda m: m.group(1) + str(s["steps"]) + m.group(2), out)
        if n and new != out:
            changes.append(f"selftest 步数 → {s['steps']} 步（{n} 处）")
            out = new
    elif kind == "skill":
        new, n = RE_STEP_SK.subn(lambda m: m.group(1) + str(s["steps"]) + m.group(2), out)
        if n and new != out:
            changes.append(f"selftest 步数 → {s['steps']} 步（{n} 处）")
            out = new
    return out, changes


def main(argv):
    fix = "--fix" in argv
    check = "--check" in argv
    s = stats()
    print("代码真值：")
    print(f"  代码行数     {s['total']:,}（novelctl {s['novelctl']:,} / lib {s['lib']:,}"
          f" / tools {s['tools']:,}，共 {s['n_tools']} 个文件）")
    print(f"  命令数       {s['cmds']}")
    print(f"  检查码数     {s['codes']}（B {s['by']['B']} / W {s['by']['W']} / "
          f"I {s['by']['I']} / D {s['by']['D']} / E {s['by']['E']}）")
    print(f"  selftest 步数 {s['steps']}")

    targets = ((DOC_AUDIT, "audit"), (DOC_SKILL, "skill"))
    stale = 0
    for rel, kind in targets:
        path = os.path.join(ROOT, rel)
        if not os.path.exists(path):
            print(f"! 找不到 {rel}，跳过")
            continue
        text = open(path, encoding="utf-8").read()
        new, changes = _fixed(text, kind)
        if not changes:
            print(f"一致 · {rel}")
            continue
        stale += 1
        print(f"{'已更新' if fix else '过期'} · {rel}")
        for c in changes:
            print(f"    {c}")
        if fix:
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(new)
            os.replace(tmp, path)
    if stale and not fix:
        print(f"\n✗ 有 {stale} 个文档的数字与代码不一致。修法：跑 "
              f"`python3 jiangbujiang-novel-writer/tools/doc_stats.py --fix`")
        return 1 if check else 0
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
