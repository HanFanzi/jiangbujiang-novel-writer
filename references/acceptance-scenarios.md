# 验收通路：照着跑（主线 8 步 + 可选 1 步 + 回归 13 条）

**这是可粘贴执行的通路，不是场景说明。** 每条 = 一句目的 + 可复制命令 + 期望输出一行。
全部命令只写 `/tmp/nw-walk` 这一个临时根与书名 `demo` —— **不碰工作区里的 `novels/` 真书**：

- 本文没有一条写命令把 `--root` 指向工作区（`--root` 永远是 `/tmp/nw-walk`）；
- 只有「回归 12」会在工作区根跑 `tools/*.py`，那是只读自检（`audit.py` 会往 `.workbuddy/audit-log.v2.jsonl` 追加一行、并在自己的临时目录里造书，属预期）。

**前提**

- 当前目录 = 工作区根（能看见 `jiangbujiang-novel-writer/scripts/novelctl.py` 的那一层）。本文在 macOS 默认 zsh + Python 3.13.12 下逐条实跑过（3.9+ 应可）。
- 退出码口径（`EXIT_OF` 单点表）：`0` 成 · `1` 提示 · `2` 拦（判据没过，改完能继续）· `3` 错（参数/数据不对）。
- 新书主线要的最小夹具在 `jiangbujiang-novel-writer/references/walkthrough-`（5 个 JSON：bible 的 index/detail、outline 的 volumes/chapters、facts 的 foreshadow）；够过 g0 4/4、g1 4/4、g2 6/6。
- 路径、书名、章号全写成**字面量**（`/tmp/nw-walk`、`demo`、`1`），不用 shell 变量——macOS 默认 zsh 不做词分割，`$C="…"` 那套写法在这里会失效。
- 一条条粘着跑，别整段复制：有的步骤是「先看它被拦，再修好放行」。
- 条数：`grep -c '^## '` = **23** = 「当前状态」1 + 主线 8 + 可选 A 1 + 回归 0–12 共 13 条（回归 0 是预备，回归 1–12 是场景）。
- 清理在文末：`rm -rf /tmp/nw-walk /tmp/nw-walk-escape`。

---

## 当前状态（四本真书，2026-12-16 22:3x 起读四本 manifest / metrics 实测）

**一句话**：四本都已开 **g0 / g1 / g3**，**g2 是 `null`（未确认）** —— 进新卷（写卷二的第 1 章）之前要先把卷二骨架补进 `outline/`，再 `set --gate g2 --confirm`。

| 书（book_id） | 题材 | 章数 | 卷一（区间 / 状态） | g0 | g1 | g2 | g3 覆盖 | metrics（章 / 字 / 均） | review |
|---|---|---|---|---|---|---|---|---|---|
| 雾隐之城 `xuanyi-001` | 悬疑 | 41（ok 41 / void 0） | 江上雾 1–30 `done`；卷二「白露为霜」31–60 `planning`（`vol_goal` 空） | ✓ | ✓ | **null** | 1–41（第 5 批） | 41 / 104,637 / 2,552 | 41 章 `passed=true` 且 `legacy=true` |
| 被踢出局那天 `chuju-001` | 都市 | 10（ok 10 / void 0） | 落款 1–30 `planning` | ✓ | ✓ | **null** | 1–10（第 1 批） | 10 / 25,794 / 2,579 | 10 章 `passed=true` 且 `legacy=true` |
| 钝刀（暂定）`dundao-001` | 玄幻 | 10（ok 10 / void 0） | 斩仙台 1–40 `writing` | ✓ | ✓ | **null** | 1–10（第 1 批） | 10 / 26,110 / 2,611 | 10 章 `passed=true` 且 `legacy=true` |
| 火里走出来的人 `huoli-001` | 言情 | 10（ok 10 / void 0） | 缺页 1–30 `planning` | ✓ | ✓ | **null** | 1–10（第 1 批） | 10 / 25,252 / 2,525 | 10 章 `passed=true` 且 `legacy=true` |

（`✓` 的时间：g0/g1/g3 均为 `2026-12-16T17:56:23+08:00`（xuanyi-001 / chuju-001）与 `2026-12-16T17:56:24+08:00`（dundao-001 / huoli-001），note 都是「第三轮修复验收后开闸 2026-12-16」。`last_live_chapter`：xuanyi 41，其余三本 10。）

还要知道的几件事（都读自真实文件，不是估计）：

- **legacy 标**：四本 `review.passed` 全 `true`，同时 `review.legacy=true`（第三轮迁移打的历史标，`meta.review_legacy_migrated_at=2026-12-16T14:43:26+08:00`）。legacy 章 `_review_fresh` 不追溯（没有 `review6_sha` 可校），所以 g3 现在认它们；重跑一次 `review --conclude` 会把 `legacy` 撤成 `false` 并钉住两个 sha。
- **metrics**：`novels/<id>/metrics/metrics.json` 四本现在都由 archive 末尾的 `_write_metrics` 重算过（`updated_at=2026-12-16T22:25:51+08:00`）。xuanyi 旧的 `totals.words=27251` 是「前 10 章快照」（27,251 恰好等于第 1–10 章 words 之和），已改成 41 章 / 104,637；其余三本是新文件。
- **卷二骨架缺**：`outline/volumes.json` 四本都**只有卷一**（xuanyi 的 manifest 里另有卷二 31–60，但 `vol_goal` 空）；`outline/chapters.json` 已铺章数：xuanyi 60 / chuju 30 / dundao 10 / huoli 20。
- **g2 未确认的影响**：`_check_gates` 只在「首归档」或「新卷第 1 章」（卷的 `chapter_from == 章号` 且 `> 1`）要求 g2 —— 继续写卷一的章不会被 g2 拦；xuanyi 下一卷第 1 章是第 31 章，归档它之前要把卷二 `vol_goal/opening_conflict/end_state`（G2-2）、卷二章纲 `title/goal`（G2-3）、下一卷骨架（G2-4）补齐，再 `set --gate g2 --confirm`。其余三本要在卷末之前把卷二写进 `outline/volumes.json` + 补齐 `outline/chapters.json`，再过 g2。
- **批末判定已改「覆盖」（2026-12-17 修，原为暂态记录）**：xuanyi 的 `gates.g3.to=41`（batch 5，默认 `--to=last_live` 打的）曾撞上旧判 `to == b`（第 41 章要 `b=40`）→ 重归档第 41 章被 g3 拦（`E_GATE_UNCONFIRMED`）。现 `_check_gates` / `_diag_gate_unreachable` 统一按 **`g3.to >= b`**（已验收覆盖到 b 或更后即放行；闸门契约 V1.1 §3.5 G3-3）：副本实测 `gates.g3.to=41` 时 `archive --chapter 41 --force` **exit 0**，`archive 51`（`b=50`）仍拦 exit 2（`g3.to=41，应 ≥ 50`）。

---

## 主线 1/8 · init：先把 5 份夹具放好，再建书

目的：在 `/tmp/nw-walk` 建一本新书 `demo`（悬疑 / 男频），init 会把 `outline/volumes.json` 同步成 manifest 的 2 个卷。

```bash
rm -rf /tmp/nw-walk
mkdir -p /tmp/nw-walk/novels/demo/bible /tmp/nw-walk/novels/demo/outline /tmp/nw-walk/novels/demo/facts
cp jiangbujiang-novel-writer/references/walkthrough-bible-index.json /tmp/nw-walk/novels/demo/bible/index.json
cp jiangbujiang-novel-writer/references/walkthrough-bible-detail.json /tmp/nw-walk/novels/demo/bible/detail.json
cp jiangbujiang-novel-writer/references/walkthrough-outline-volumes.json /tmp/nw-walk/novels/demo/outline/volumes.json
cp jiangbujiang-novel-writer/references/walkthrough-outline-chapters.json /tmp/nw-walk/novels/demo/outline/chapters.json
cp jiangbujiang-novel-writer/references/walkthrough-foreshadow.json /tmp/nw-walk/novels/demo/facts/foreshadow.json
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo init --title 走查样书 --genre 悬疑 --audience 男频
```

期望：exit 0 · `已完成 · init` + 第二行 `建目录 14 个；manifest 已写，卷 2 个`（第三行打印书籍目录，macOS 上是 realpath `/private/tmp/nw-walk/novels/demo`）。

---

## 主线 2/8 · g0（选型）：4/4 过

目的：确认四道闸的第一道 g0；没过就归档不了第 1 章。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --gate g0 --confirm
```

期望：exit 0 · `已完成 · 闸门 g0（选型） 已确认` + `判据 4/4 通过：G0-1✓ G0-2✓ G0-3✓ G0-4✓`。

---

## 主线 3/8 · g1（设定）：4/4 过（bible index/detail 来自夹具）

目的：确认 g1；判据读 `bible/index.json`（4 项 id/name/type/lock 齐、hard 实体在 detail 里有一行）。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --gate g1 --confirm
```

期望：exit 0 · `已完成 · 闸门 g1（设定） 已确认` + `判据 4/4 通过：G1-1✓ G1-2✓ G1-3✓ G1-4✓`。

---

## 主线 4/8 · g2（大纲）：6/6 过（卷纲 + 章纲 + 终极悬念）

目的：确认 g2；判据读 `outline/volumes.json`（含卷二骨架）、`outline/chapters.json`（卷一 30 章都有 title/goal、第 1 章 `must_happen` ≥3 条）、`facts/foreshadow.json`（ultimate 落在第 1 章）。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --gate g2 --confirm
```

期望：exit 0 · `已完成 · 闸门 g2（大纲） 已确认` + `判据 6/6 通过：G2-1✓ G2-2✓ G2-3✓ G2-4✓ G2-5✓ G2-6✓` + `覆盖卷：第 1 卷`。

---

## 主线 5/8 · 写第 1 章正文 + 它的事实 delta，再 check 一遍

目的：落 `chapters/CN-001.md`（2772 字，落在 2500–3000 区间）与 `facts/delta/CN-001.json`（一条软实体的 known 追加），然后机检。

```bash
python3 - <<'PY'
import json
B = '/tmp/nw-walk/novels/demo'
narr = '他推开门。屋里没人。桌上有一杯水。\n\n'
dia = '"谁来过。"他问。\n\n"没人。"对方说，"一直没人在。"\n\n'
act = '他把杯子拿起来。杯底是温的。\n\n'
open(B + '/chapters/CN-001.md', 'w', encoding='utf-8').write(
    '# 第1章 雾里问路\n\n' + narr * 28 + dia * 70 + act * 34)
json.dump({"chapter": 1, "changes": [{
    "chapter": 1, "entity": "CHAR-002", "field": "known",
    "from": [], "to": ["有人来过"], "evidence": "第 1 段"}]},
    open(B + '/facts/delta/CN-001.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('wrote CN-001.md（2772 字）+ facts/delta/CN-001.json')
PY
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo check --chapter 1
```

期望：python 那步打 `wrote CN-001.md（2772 字）+ facts/delta/CN-001.json`；`check` exit 0 · `通过 · 第 1 章 · 2772 字 · 0 项`。

（多一句：把 `narr/dia/act` 的个数改坏，`check` 会先报 `W_WORDCOUNT` / `W_WATER_WORD`；低于 1000 字则 `B_WORD_TOO_SHORT` 阻断，`archive` 会 `E_BLOCKED` exit 2。）

---

## 主线 6/8 · archive 第 1 章：机检 → 硬锁 → 版本核对 → 事务写盘 → 留痕

目的：把第 1 章归档成 `status=ok`（v1 冷备 + 派生 + 闸门记录）。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo archive --chapter 1
```

期望：exit 0 · `已完成 · archive 第 1 章` + `字数 2772，sha256 518a819c1e214d77…` + `事务 9/9 步：staging → summaries.md → … → manifest → review.md` + `事实已提取，四写点齐`。

---

## 主线 7/8 · review：出六视角检查包 → 写 review6 → conclude pass

目的：六视角结论只能由 `review --conclude` 写进 `review.passed`（archive 只写 `null`）；没有 review6 或没 conclude，下一章归档会被拦。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo review --chapter 1
```

期望：exit 0 · 首行 `# 第 1 章 · 六视角检查包` + `机器能判的三项已给结论，另三项附依据待你判断。`（整份 152 行，要逐项判完写进 `reviews/CN-001.review6.md`）。

```bash
cat > /tmp/nw-walk/novels/demo/reviews/CN-001.review6.md <<'EOF'
# 第 1 章 六视角

### 连续性

开篇无前章可对照；死亡时间落在主角失忆的三年里，与 bible 一致。

### 人物

沈默想弄清自己失去的三年，动机成立；罗海川的回避有铺垫。

### 节奏

对话占比 33%、平均段长 13.7 字，中段略慢但可接受。

### 文风

短句为主，未出现 AI 腔句式；无文风指纹，暂按默认判。

### 剧情逻辑

尸检报告上的名字来源在章末给出，无硬伤。

### 读者视角

章末抛出「名字为什么出现在报告上」，钩子成立。
EOF
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo review --chapter 1 --conclude pass --note "第 1 章六视角通过：设定落地、章末留钩子"
```

期望：cat 无输出；`review --conclude` exit 0 · `已完成 · 第 1 章审核结论：pass（审核通过）` + `写入 chapters/.manifest.json 的 review.passed=true` + `留痕 logs/review.jsonl`。

（六个 `## 连续性/人物/节奏/文风/剧情逻辑/读者视角` 一个都不能少，少了 `E_REVIEW_SHALLOW` exit 3；`--note` 必填，少了 `E_SCHEMA_MISSING` exit 3。）

---

## 主线 8/8 · export：导出 txt（写完第 1 章就能导）

目的：机检清零 + 伏笔硬校验 + 越界护栏都过了，才把正文写成 `export/全书.txt` 与 `export/分章/*.txt`。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo export
```

期望：exit 0 · `已完成 · export：1 章，全书 3189 字符` + `下一步：把 分章/ 里的 txt 逐章粘贴到平台后台`。

到这里主线 8 步就走完了（`init → g0 → g1 → g2 → 写第 1 章 → archive → review/conclude → export`）。下一节是**可选**的第四道闸。

---

## 可选 A · g3 批末确认：1 章也算一批，盖了之后第 11 章才写得进去

目的：g3 按批验收（`batch_size=10`）：第 N 章归档前要求 `gates.g3.to >= N-1`（覆盖判定：已验收区间到 N-1 或更后即可）；1 章的书 `set --gate g3 --confirm`（默认 `--to` 取 `last_live_chapter`）就能盖。**不做这一步也不影响主线 8 步与 export**；回归 0 会先把它复位，所以做没做都能接着往下跑。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --gate g3 --confirm
```

期望：exit 0 · `已完成 · 闸门 g3（每批验收） 已确认` + `判据 1/1 通过：G3-4✓` + `覆盖区间：第 1–1 章（第 1 批）` + `批次台账已回填 confirmed_at：['1–1']（本批区间没有批记录，已补一条）`。

---

## 回归 0 · 预备：把 demo 推到 10 章（g3 复位）

目的：回归 1–11 要在「10 章已归档、六视角已下、g3 未确认」的书上跑。这一段是**造数**，一条 heredoc 做完：g3 复位（幂等）→ 第 2–10 章逐章 写正文+delta → archive → 写 review6 → `review --conclude pass`。

```bash
python3 - <<'PY'
import json, subprocess, sys
CTL = 'jiangbujiang-novel-writer/scripts/novelctl.py'
ROOT, BOOK = '/tmp/nw-walk', 'demo'
B = ROOT + '/novels/' + BOOK

def run(*args):
    r = subprocess.run([sys.executable, CTL, '--root', ROOT, '--book', BOOK] + list(args),
                       capture_output=True, text=True)
    assert r.returncode == 0, (args, r.returncode, r.stdout[-400:], r.stderr[-400:])
    return r

narr = '他推开门。屋里没人。桌上有一杯水。\n\n'
dia = '"谁来过。"他问。\n\n"没人。"对方说，"一直没人在。"\n\n'
act = '他把杯子拿起来。杯底是温的。\n\n'
R6 = ('# 第 {n} 章 六视角\n\n## 连续性\n\n接第 {p} 章时间线。\n\n## 人物\n\n动机成立。\n\n'
      '## 节奏\n\n略慢可接受。\n\n## 文风\n\n短句为主。\n\n## 剧情逻辑\n\n无硬伤。\n\n## 读者视角\n\n章末有钩子。\n')

run('set', '--gate', 'g3', '--reset')          # 幂等：可选 A 做没做，都先回到「g3 未确认」
for n in range(2, 11):
    open(f'{B}/chapters/CN-{n:03d}.md', 'w', encoding='utf-8').write(
        f'# 第{n}章 雾里{n}\n\n' + narr * 28 + dia * 70 + act * 34)
    json.dump({"chapter": n, "changes": [{
        "chapter": n, "entity": "CHAR-002", "field": "known",
        "from": [], "to": [f"第{n}章知道的事"], "evidence": "第 1 段"}]},
        open(f'{B}/facts/delta/CN-{n:03d}.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
    run('archive', '--chapter', str(n))
    open(f'{B}/reviews/CN-{n:03d}.review6.md', 'w', encoding='utf-8').write(R6.format(n=n, p=n - 1))
    run('review', '--chapter', str(n), '--conclude', 'pass', '--note', f'预备：第 {n} 章六视角通过')
print('prep ok: 第 2–10 章已归档 + 六视角已下；gates.g3 已复位为 null')
PY
```

期望：exit 0 · `prep ok: 第 2–10 章已归档 + 六视角已下；gates.g3 已复位为 null`（`assert` 里任一命令非 0 会抛 `AssertionError` 并带出那一步的输出）。

---

## 回归 1 · void：作废章自动跳过（exit 0）；整批全 void 不给确认（exit 2）

目的：void 章不进 g3 的 bad、也不进期望章号集合；但 `expected` 为空时不能拿空集换「验收通过」。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --chapter 2 --status void
```

期望：exit 0 · `已完成 · 第 2 章状态 ok → void` + `提示：展示号已变，请跑一次 rebuild 重编`。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json set --gate g3 --confirm
```

期望：exit 0 · JSON 里 `"checks": {"G3-4": true}`、`"from": 1`、`"to": 10`、`"batch": 1`、`"void_skipped": [2]`（同一条也写进 `manifest.gates.g3.void_skipped` 与 `logs/gates.jsonl` 的 `"action": "void_skipped"` 行）。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --gate g3 --reset
for n in 1 2 3 4 5 6 7 8 9 10; do python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --chapter $n --status void > /dev/null; done
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --gate g3 --confirm
```

期望：reset exit 0（`已完成 · 闸门 g3（每批验收） 已回退，连带清空：g3`）；循环 10 次全 exit 0；最后一条 **exit 2** · `✗ 闸门 g3（每批验收） 的判据有 1 条没过，不能确认：` + `区间内全部作废，没有可验收的章；先把至少一章恢复到 status=ok（set --chapter N --status ok 再 archive）再确认` + `区间内 10 章已作废（void），不参与验收：[1, 2, 3, 4, 5, 6, 7, 8, 9, 10]`（`--json` 的 `error` 是 `E_GATE_UNCONFIRMED`；失败不落 `gates.g3`）。

```bash
for n in 1 2 3 4 5 6 7 8 9 10; do python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --chapter $n --status ok > /dev/null; done
```

期望：exit 0（10 章回到 ok、`void` 清掉、`passed` 仍是 true；`gates.g3` 还是 `null`）。

---

## 回归 2 · `--backfill`：note 恒字符串，明细单独进 `backfilled`

目的：g3 判据不看 `facts.delta_ok`（看了就会死锁），但「这批有章事实没抽」必须记账；`--backfill` 只对 g3 有效。

```bash
rm /tmp/nw-walk/novels/demo/facts/delta/CN-007.json
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo archive --chapter 7 --force
```

期望：exit 0 · 末行 `注意：facts.delta_ok=false，本章还没提取事实。跑 `facts --chapter N --import` 补上`（第 7 章现在是「事实未抽」的欠账章）。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json set --gate g3 --confirm --backfill --note "第 1–10 章验收通过"
```

期望：exit 0 · JSON：`"from": 1`、`"to": 10`、`"checks": {"G3-4": true}`、`"backfilled": [7]`。

```bash
python3 - <<'PY'
import json
g = json.load(open('/tmp/nw-walk/novels/demo/chapters/.manifest.json', encoding='utf-8'))['gates']['g3']
print('note:', type(g['note']).__name__, g['note'])
print('backfilled:', g['backfilled'])
PY
grep '"action": "backfill"' /tmp/nw-walk/novels/demo/logs/gates.jsonl | tail -1
```

期望：`note: str 第 1–10 章验收通过`；`backfilled: [{'chapter': 7, 'reason': 'facts.delta_ok=false（事实未抽取的存量欠账，验收放行并记账）'}]`；`logs/gates.jsonl` 多一行 `"action": "backfill"`、`"chapters": [7]`。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json set --gate g1 --confirm --backfill
```

期望：**exit 3** · `"error": "E_SCHEMA_RANGE"` + `✗ `--to` / `--backfill` 只对 g3 有效，闸门 g1（设定） 不收这两个参数。`。

---

## 回归 3 · 硬锁：拦住（exit 3）→ 逐条确认放行（exit 0）

目的：夹具里 `CHAR-001` 是 `lock=hard`；改它的 `alive`（状态型）不带确认 → `E_HARD_LOCKED`；带 `--confirm-hard ENTITY.field --confirm-reason` 才放行，两次都进 `logs/hard_lock.jsonl`。

```bash
python3 - <<'PY'
import json
json.dump({"chapter": 10, "changes": [{
    "chapter": 10, "entity": "CHAR-001", "field": "alive",
    "from": True, "to": False, "evidence": "第 2 段"}]},
    open('/tmp/nw-walk/novels/demo/facts/delta/CN-010.json', 'w', encoding='utf-8'),
    ensure_ascii=False, indent=2)
print('delta CN-010 已改：CHAR-001.alive True → False（CHAR-001 是 lock=hard）')
PY
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json archive --chapter 10 --force
```

期望：**exit 3** · JSON：`"error": "E_HARD_LOCKED"`、`"hits": [{"chapter": 10, "entity": "CHAR-001", "field": "alive"}]`（人读版第二行：`第10章 CHAR-001.alive：True → False  ｜alive 是状态型字段，任何变化都要确认`）。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo archive --chapter 10 --force --confirm-hard CHAR-001.alive --confirm-reason "修正笔误：这一章他没死"
```

期望：exit 0 · `已完成 · archive 第 10 章` + `事务 9/9 步：…` + `事实已提取，四写点齐`；`logs/hard_lock.jsonl` 现在两行：一行 `"allowed": false`（拦截）、一行 `"allowed": true` 且带 `"reason": "修正笔误：这一章他没死"`。

（`--confirm-hard CHAR-001.*` 或 `all` 通配会被拒 `E_SCHEMA_RANGE`；确认只能来自用户，别替他点头。再次不带确认归档第 10 章仍会 `E_HARD_LOCKED` —— 凭据不从 delta 里读。）

---

## 回归 4 · g3 批末：没确认 / 确认区间不对，下一批的章写不进去

目的：`batch_size=10` 时第 11 章归档前必须 `gates.g3.to >= 10`（覆盖判定）；`--force` 越不过闸门。

```bash
python3 - <<'PY'
import json
B = '/tmp/nw-walk/novels/demo'
narr = '他推开门。屋里没人。桌上有一杯水。\n\n'
dia = '"谁来过。"他问。\n\n"没人。"对方说，"一直没人在。"\n\n'
act = '他把杯子拿起来。杯底是温的。\n\n'
open(B + '/chapters/CN-011.md', 'w', encoding='utf-8').write('# 第11章 雾里11\n\n' + narr * 28 + dia * 70 + act * 34)
json.dump({"chapter": 11, "changes": [{"chapter": 11, "entity": "CHAR-002", "field": "known",
           "from": [], "to": ["第11章知道的事"], "evidence": "第 1 段"}]},
          open(B + '/facts/delta/CN-011.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('wrote CN-011.md + facts/delta/CN-011.json')
PY
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --gate g3 --reset
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo archive --chapter 11
```

期望：reset exit 0；`archive` **exit 2** · `✗ 闸门 g3（每批验收） 未确认，不能进入下一阶段。请先完成当前阶段的确认` + `第 1–10 章的批次还没验收（g3.to=None，应 ≥ 10）。确认完再写第 11 章：set --gate g3 --confirm`。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo set --gate g3 --confirm
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo archive --chapter 11
```

期望：confirm exit 0 · `已完成 · 闸门 g3（每批验收） 已确认` + `覆盖区间：第 1–10 章（第 1 批）`（另带一句 `注意：区间内 1 章事实未抽（第 [7] 章）…`——回归 2 留下的欠账，不拦）；`archive` exit 0 · `已完成 · archive 第 11 章` + `字数 2772，sha256 2ae42dfc6308c52b…`。

---

## 回归 5 · 六视角：缺 `--note` 拒、缺 review6 拒、有 review6 没 conclude 就拦下一章

目的：`passed` 只有 `--conclude` 能写；`review6` 写了没下结论 → `E_REVIEW_NOT_CONCLUDED`；conclude pass 后放行。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json review --chapter 11 --conclude pass
```

期望：**exit 3** · `"error": "E_SCHEMA_MISSING"` + `✗ `--conclude` 必须带 `--note "一句结论"`。`。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json review --chapter 11 --conclude pass --note "先给个结论"
```

期望：**exit 3** · `"error": "E_REVIEW_SHALLOW"`、`"missing": ["review6"]`。

```bash
python3 - <<'PY'
import json
B = '/tmp/nw-walk/novels/demo'
narr = '他推开门。屋里没人。桌上有一杯水。\n\n'
dia = '"谁来过。"他问。\n\n"没人。"对方说，"一直没人在。"\n\n'
act = '他把杯子拿起来。杯底是温的。\n\n'
n = 12
open(f'{B}/chapters/CN-{n:03d}.md', 'w', encoding='utf-8').write(f'# 第{n}章 雾里{n}\n\n' + narr * 28 + dia * 70 + act * 34)
json.dump({"chapter": n, "changes": [{"chapter": n, "entity": "CHAR-002", "field": "known",
           "from": [], "to": [f"第{n}章知道的事"], "evidence": "第 1 段"}]},
          open(f'{B}/facts/delta/CN-{n:03d}.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('wrote CN-012.md + facts/delta/CN-012.json')
PY
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json archive --chapter 12
```

期望：python 打一行；`archive` **exit 2** · `"error": "E_PREV_INCOMPLETE"`、`"prev": 11`、`"review_state": "missing"`、`"gaps": ["六视角没审（缺 review6）"]`。

```bash
cat > /tmp/nw-walk/novels/demo/reviews/CN-011.review6.md <<'EOF'
# 第 11 章 六视角

### 连续性

接第 10 章同一夜，时间线未倒退。

### 人物

沈默去问罗海川，符合他此刻的疑心。

### 节奏

对话占比 33%，中段略慢但可接受。

### 文风

短句为主，与前章一致。

### 剧情逻辑

罗海川的回避有前文铺垫，无硬伤。

### 读者视角

章末留下「卷宗第二页去哪了」的钩子。
EOF
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json archive --chapter 12
```

期望：`archive` **exit 2** · `"error": "E_REVIEW_NOT_CONCLUDED"`、`"prev": 11`、`"review_state": "pending"`、`"gaps": ["六视角没下结论（review6 已有，没跑 `review --conclude`）"]`。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json review --chapter 11 --conclude pass --note "第 11 章六视角通过"
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo archive --chapter 12
```

期望：conclude exit 0 · `"passed": true`、`"conclusion": "pass"`、`"action": "conclude"`；`archive` exit 0 · `已完成 · archive 第 12 章`。

---

## 回归 6 · 结论过期：conclude 之后改 review6 → doctor 报、g3 拦、上章闸门拦；重下结论才放行

目的：`--conclude` 会把 review6 与正文的 sha256 钉进 `review.review6_sha/chapter_sha`；之后任一文件被改，这条结论就不算数（`_review_fresh`）。

```bash
cat > /tmp/nw-walk/novels/demo/reviews/CN-012.review6.md <<'EOF'
# 第 12 章 六视角

### 连续性

接第 11 章，地点仍在档案室。

### 人物

罗海川的沉默与他的立场一致。

### 节奏

对话占比 33%，中段略慢但可接受。

### 文风

短句为主，与前章一致。

### 剧情逻辑

卷宗缺页的解释能自洽。

### 读者视角

章末留下一句未说完的话，钩子成立。
EOF
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo review --chapter 12 --conclude pass --note "第 12 章六视角通过"
printf '\n补一句：重看后觉得节奏可以再快一点。\n' >> /tmp/nw-walk/novels/demo/reviews/CN-012.review6.md
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo doctor
```

期望：conclude exit 0（`已完成 · 第 12 章审核结论：pass（审核通过）`）；`doctor` **exit 1** · 首行 `部分完成 · doctor：7 项`，中间含 `[D_REVIEW_STALE] 1 章的审核结论过期（`review --conclude` 之后 review6.md 或正文被改过）：第 12 章。第 12 章：review6.md 改过。结论是给旧版本下的，g3 与上章闸门会把它当未通过。…`（这本最小样书还差 canon/timeline 等，另外 6 条提示不用管）。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json set --gate g3 --confirm
```

期望：**exit 2** · `"error": "E_GATE_UNCONFIRMED"`、`"checks": {"G3-4": false}`、`"failed": ["G3-4"]`（区间 11–12 里第 12 章结论过期）。

```bash
python3 - <<'PY'
import json
B = '/tmp/nw-walk/novels/demo'
narr = '他推开门。屋里没人。桌上有一杯水。\n\n'
dia = '"谁来过。"他问。\n\n"没人。"对方说，"一直没人在。"\n\n'
act = '他把杯子拿起来。杯底是温的。\n\n'
n = 13
open(f'{B}/chapters/CN-{n:03d}.md', 'w', encoding='utf-8').write(f'# 第{n}章 雾里{n}\n\n' + narr * 28 + dia * 70 + act * 34)
json.dump({"chapter": n, "changes": [{"chapter": n, "entity": "CHAR-002", "field": "known",
           "from": [], "to": [f"第{n}章知道的事"], "evidence": "第 1 段"}]},
          open(f'{B}/facts/delta/CN-{n:03d}.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=2)
print('wrote CN-013.md + facts/delta/CN-013.json')
PY
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json archive --chapter 13
```

期望：`archive` **exit 2** · `"error": "E_REVIEW_NOT_CONCLUDED"`、`"prev": 12`、`"review_state": "stale"`、`"gaps": ["六视角结论过期（review6.md 改过，结论是对旧版本下的）"]`。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo review --chapter 12 --conclude pass --note "重看 review6 后重下结论：节奏偏慢但不挡读，通过"
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo archive --chapter 13
```

期望：conclude exit 0（重钉当前两个 sha）；`archive` exit 0 · `已完成 · archive 第 13 章`。

```bash
cat > /tmp/nw-walk/novels/demo/reviews/CN-013.review6.md <<'EOF'
# 第 13 章 六视角

### 连续性

接第 12 章，仍是同一天夜里。

### 人物

沈默与罗海川的对话没有跳脱各自的立场。

### 节奏

对话占比 33%，中段略慢但可接受。

### 文风

短句为主，与前章一致。

### 剧情逻辑

缺页的线索往前推了一格，无硬伤。

### 读者视角

章末指向旧案卷宗，钩子成立。
EOF
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json review --chapter 13 --conclude pass --note "第 13 章六视角通过"
```

期望：exit 0 · `"passed": true`（把第 13 章也补齐，回归 10 要用它当前章）。

---

## 回归 7 · 越界路径：入参必须落在 `--root` 里，出界 exit 3 + `E_PATH_ESCAPE`

目的：`--src` / `--import` / `--evidence-patch` / `--out` / `--book` 越出 `--root` 一律拒，且不落盘。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json check --src /etc/hosts
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json facts --import /etc/hosts
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json facts --evidence-patch /etc/hosts
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json style --src /etc/hosts
```

期望：四条都 **exit 3** · `"error": "E_PATH_ESCAPE"` + `✗ --src 的路径 `/etc/hosts` 落在工作区根 `/private/tmp/nw-walk` 之外（解析后 `/private/etc/hosts`）。请把文件放进工作区再用相对路径…`（`--import` / `--evidence-patch` 的文案把 `--src` 换成对应参数名）。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json export --out /tmp/nw-walk-escape
```

期望：**exit 3** · `"error": "E_PATH_ESCAPE"` + `✗ 路径 `/private/tmp/nw-walk-escape` 越出了工作根目录…`；`/tmp/nw-walk-escape` **没有被建出来**。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book ../x --json init
```

期望：**exit 3** · `"error": "E_PATH_ESCAPE"` + `✗ book_id `../x` 不能含路径分隔符（/ \）或 `..`，也不能为空。…`；`/tmp/nw-walk/x` 不存在（先判后建，一个空目录都不留）。

---

## 回归 8 · 并发抢锁：8 个同时归档，恒 1 成功 + 7 个 `E_LOCKED`

目的：写锁是「内容与存在性一起出现」的原子 link；锁默认不等待（`--lock-timeout 0`），拿不到立刻 `E_LOCKED`。

```bash
python3 - <<'EOF'
import subprocess, sys, json
CTL = 'jiangbujiang-novel-writer/scripts/novelctl.py'
ps = [subprocess.Popen([sys.executable, CTL, '--root', '/tmp/nw-walk', '--book', 'demo', '--json',
                        'archive', '--chapter', '9', '--force'],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
      for _ in range(8)]
res = [p.communicate(timeout=60) for p in ps]
codes = [p.returncode for p in ps]
errs = []
for (o, e), c in zip(res, codes):
    try:
        errs.append(json.loads(o).get('error'))
    except Exception:
        errs.append(None)
print('codes', codes, 'E_LOCKED', sum(1 for x in errs if x == 'E_LOCKED'))
EOF
ls -a /tmp/nw-walk/novels/demo/.staging
```

期望：exit 0 · `codes` 里**恰 1 个 0、7 个 3**（顺序随机）、`E_LOCKED 7`、无 Traceback；`ls -a .staging` 只有 `.` 与 `..`（没有 `archive-tx-*` 残留）。

（要等就显式给 `--lock-timeout 2`；这条用第 9 章是因为它的 delta 是软的、上一章已 conclusion —— 第 10 章的 delta 有硬锁改动，不带 `--confirm-hard` 重归档会先被 `E_HARD_LOCKED` 拦。）

---

## 回归 9 · 留痕可见：doctor 的「留痕」段 + 坏行不当没看见

目的：jsonl 是 append-only，断电/磁盘满会留半截行；doctor 要报出来、且把「留痕」单独成段（不计入项数）。

```bash
printf '{"at":"2026-01-01T00:00:00+08:00","action":"x"}\n{broken\n' >> /tmp/nw-walk/novels/demo/logs/gates.jsonl
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo doctor
```

期望：**exit 1** · 输出含 `[D_LOG_BROKEN] logs/gates.jsonl 尾部 14 行里有 1 行不是合法 JSON。…`，靠后的独立一段 `留痕：gates.jsonl 尾部 14 行，含 1 行坏行，最后一条 2026-01-01T00:00:00+08:00（x）；version.jsonl 无记录；…`（留痕不计入项数）。

---

## 回归 10 · view 物化出的 draft：首次 archive 就是 v1（不撞 V-1/V-2/V-3）

目的：`view` 会把「outline 里有 + 正文文件在」的新章补成 `status=draft` 条目；draft 从没归档过，首次 `archive` 按首归档处理（`version=1`，不查冷备）。

```bash
python3 - <<'PY'
B = '/tmp/nw-walk/novels/demo'
narr = '他推开门。屋里没人。桌上有一杯水。\n\n'
dia = '"谁来过。"他问。\n\n"没人。"对方说，"一直没人在。"\n\n'
act = '他把杯子拿起来。杯底是温的。\n\n'
open(B + '/chapters/CN-014.md', 'w', encoding='utf-8').write('# 第14章 雾里14\n\n' + narr * 28 + dia * 70 + act * 34)
print('wrote CN-014.md only（还没 archive）')
PY
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo view > /dev/null
python3 - <<'PY'
import json
m = json.load(open('/tmp/nw-walk/novels/demo/chapters/.manifest.json', encoding='utf-8'))
c = [x for x in m['chapters'] if x['chapter'] == 14][0]
print('ch14 after view:', c['status'], 'version', c['version'], 'archived_at', c.get('archived_at'))
PY
```

期望：`view` exit 0（输出是一份 `## 1. 卷状态` 开头的 md）；最后打印 `ch14 after view: draft version 1 archived_at None`。

```bash
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo archive --chapter 14
python3 - <<'PY'
import json
m = json.load(open('/tmp/nw-walk/novels/demo/chapters/.manifest.json', encoding='utf-8'))
c = [x for x in m['chapters'] if x['chapter'] == 14][0]
print('ch14 after archive:', c['status'], 'version', c['version'], 'passed', c['review'].get('passed'))
PY
```

期望：`archive` exit 0 · `已完成 · archive 第 14 章` + `注意：facts.delta_ok=false，本章还没提取事实。…`（这一步没写 delta）；最后打印 `ch14 after archive: ok version 1 passed None`，且 `archives/cold/CN-014.v1.md` 已生成。

---

## 回归 11 · 版本断链：冷备缺一版 + 正文改过 → 拒绝归档（保住回滚能力）

目的：涨版本前要 V-1/V-2/V-3 核对；`archives/cold/CN-NNN.vN.md` 缺了，这一版就再也回滚不了，宁可拦下。

```bash
rm /tmp/nw-walk/novels/demo/archives/cold/CN-011.v1.md
printf '\n他把杯子放下。\n\n' >> /tmp/nw-walk/novels/demo/chapters/CN-011.md
python3 jiangbujiang-novel-writer/scripts/novelctl.py --root /tmp/nw-walk --book demo --json archive --chapter 11 --force
```

期望：**exit 3** · JSON：`"error": "E_VERSION_GAP"`、`"chapter": 11`、`"prev_ver": 1`、`"new_ver": 2`、`"reason": "missing"` + `✗ 第 11 章要涨到 v2，但 archives/cold/CN-011.v1.md 不存在。没有这一版就无法回滚，本次归档已拒绝，磁盘未改。…`。

（修法：从备份/别处把那一版放回 `archives/cold/CN-011.v1.md`，不是删了重来。这条把 demo 的第 11 章留在「冷备缺失 + 正文改脏」状态，是故意的，回归 12 不读它。）

---

## 回归 12 · 仓库自检：audit 42 项 0 未过 / paths --check / doc_stats --check

目的：三条尺子量「仓库自己的口径」——代码/码表/规格、路径清单、文档里的规模数字，任一过期都算回归。

```bash
python3 jiangbujiang-novel-writer/tools/audit.py
```

期望：exit 0 · 首行 `=== 第 1 轮：42 项，未过 0 ===`（42 行 `✓`、无 `✗`、无「未过项」段）。

```bash
python3 jiangbujiang-novel-writer/tools/paths.py --check
```

期望：exit 0 · `一致 · references/paths.md（39 个路径）`。

```bash
python3 jiangbujiang-novel-writer/tools/doc_stats.py --check
```

期望：exit 0 · 末两行 `一致 · references/code-audit.md`、`一致 · SKILL.md`（中间没有 `过期` 字样）。

---

**清理**

```bash
rm -rf /tmp/nw-walk /tmp/nw-walk-escape
```

（回归 11 故意删了 demo 的 `CN-011.v1.md` 并把 11 章正文改脏——**别在真书上照做**。整份通路里 `novels/` 四本真书只被读：`--root` 从没指向工作区；只有回归 12 的 `audit.py` 会读四本真书并往 `.workbuddy/audit-log.v2.jsonl` 追加一行，属预期。）
