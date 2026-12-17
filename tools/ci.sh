#!/usr/bin/env bash
# CI 一把抓：先跑 tests/（纯 unittest 子进程用例），再跑四方法审计（42 项）。
# 用法：bash jiangbujiang-novel-writer/tools/ci.sh（在哪个目录跑都行，脚本自己 cd 到工作区根）
#
# 说明：audit.py 会往 .workbuddy/audit-log.v2.jsonl 追加一行、并在自己的临时目录里
# 造书跑动态用例，属预期；它不碰工作区里的四本真书（只读）。
set -euo pipefail
cd "$(dirname "$0")/../.."
python3 -m unittest discover -s tests -v
python3 jiangbujiang-novel-writer/tools/audit.py
