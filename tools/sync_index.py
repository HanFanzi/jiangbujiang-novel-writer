#!/usr/bin/env python3
"""检查 INDEX.md 是否落后于 memory 的轮次。

索引不会自己更新。没有检查的话，它一定会过期——
靠人记得更新，历史上已经失败过（猜路径 6 次就是同类问题）。

用法：
  python3 jiangbujiang-novel-writer/tools/sync_index.py           只检查
  python3 jiangbujiang-novel-writer/tools/sync_index.py --stamp   把标记改成当前最新轮次
"""
import os, re, sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WS = os.path.dirname(ROOT)                 # 工作区根
MEM = os.path.join(WS, ".workbuddy", "memory")
IDX = os.path.join(WS, "novels", "xuanyi-001", "reviews", "INDEX.md")


def latest_round():
    """memory 里最大的轮次号。"""
    if not os.path.isdir(MEM):
        return None
    best = 0
    for fn in os.listdir(MEM):
        if not fn.endswith(".md"):
            continue
        try:
            t = open(os.path.join(MEM, fn), encoding="utf-8").read()
        except OSError:
            continue
        # 只认「### 58 轮：xxx」这种。别把「### 99 轮复检」当成轮次 99。
        for m in re.finditer(r"^###\s*(\d+)\s*轮[：:]", t, re.M):
            best = max(best, int(m.group(1)))
    return best or None


def stamped_round():
    if not os.path.exists(IDX):
        return None
    t = open(IDX, encoding="utf-8").read()
    m = re.search(r"updated_to_round:\s*(\d+)", t)
    return int(m.group(1)) if m else None


if __name__ == "__main__":
    cur, old = latest_round(), stamped_round()
    if "--stamp" in sys.argv:
        if cur is None:
            print("✗ 找不到 memory 轮次")
            sys.exit(1)
        t = open(IDX, encoding="utf-8").read()
        t = re.sub(r"updated_to_round:\s*\d+", f"updated_to_round: {cur}", t, count=1)
        open(IDX, "w", encoding="utf-8").write(t)
        print(f"已更新标记：第 {cur} 轮")
        sys.exit(0)
    if cur is None:
        print("! 没有 memory 文件，跳过")
        sys.exit(0)
    if old is None:
        print("✗ INDEX.md 没有 updated_to_round 标记")
        sys.exit(2)
    # 容忍 1 轮：同一轮里 memory 和索引谁先写不确定，
    # 差 1 轮是时序问题，差 2 轮以上才是真的没更新。
    if cur - old > 1:
        print(f"✗ 索引过期：更新到第 {old} 轮，实际已到第 {cur} 轮（差 {cur-old} 轮）\n"
              f"  每轮最后一步更新索引：先把要求/改动/犯错三项真补进去，再 --stamp。\n"
              f"  不是只改数字——数字对了内容空着，等于假账")
        sys.exit(2)
    print(f"已完成 · 索引同步（第 {old} 轮）")
