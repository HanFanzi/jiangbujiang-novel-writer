# 事实提取规范

```yaml
used_by: 写完一章后、或用户说「补事实」「抽事实」时
输出: facts/delta/CN-NNN.json
谁看: 写章的 agent、做审核的 agent
```

## 一、什么时候抽

| 时机 | 做什么 |
|---|---|
| 写完一章并归档后 | 抽本章 delta，导入后合并 |
| 用户说「补一下事实」「把这章的事实抽了」 | 同上，一章或一批 |
| 用户说「现在写到哪了」发现某章 `facts.delta_ok=false` | 补那几章的 delta |

**不抽的后果**：`view` 三块表一直空，`facts.delta_ok` 一直 false（`summary.dirty` 只表示正文改过未重建，与抽没抽事实无关），四个依赖数据的检查码（生死/时间倒退/伏笔逾期/等级）全部失效。

## 二、delta 长什么样

```json
{
  "chapter": 2,
  "story_day": {"start": "2026-12-11T09:40", "end": "2026-12-11T14:00"},
  "events": [
    {"at": "2026-12-11T09:40", "what": "沈默进档案室查旧卷", "precision": "确定"}
  ],
  "changes": [
    {"entity": "CHAR-001", "field": "location", "from": "LOC-001", "to": "LOC-002",
     "evidence": "第 2 段 走消防通道进档案室", "intent": "none"},
    {"entity": "CHAR-001", "field": "known", "from": ["原有条目…"], "to": ["原有条目…", "新增本体条"],
     "evidence": "第 14 段 回执上写着代号白露", "intent": "none"}
  ],
  "new_entities": [],
  "new_threads": ["回执备注的另外七页材料是什么"],
  "resolved_foreshadow": [],
  "revealed_canon": []
}
```

## 二·五、`resolved_foreshadow` 怎么填

**这是最容易漏的一项。** 只填 `new_threads` 不填 `resolved_foreshadow`，等于只记支出不记收入——台账会显示一堆 open，逾期检查失效，下一章的 context 还会把已经收掉的线索当成悬案注入。

每章抽完，过一遍 `facts/foreshadow.json` 里 status=open 的条目，逐条问：**本章有没有把这条收了？**

| 情况 | 怎么写 |
|---|---|
| 完全答清（读者和主角都知道了） | 填进 `resolved_foreshadow`，合并后 status→resolved、记 `resolved_chapter` |
| 答了一半（只答了「在哪」，没答「是谁」） | **不填** `resolved_foreshadow`，但要在 changes 里补一条 `evidence` 提到它，或手工把 `last_mentioned` 更新到本章 |
| 本章提到但没推进 | 同上，更新 `last_mentioned` |

```json
{
  "resolved_foreshadow": ["FS-009", "FS-029"]
}
```

**判据**：这条伏笔的 `desc` 问的那个问题，本章有没有给出回答？给了就收，没给就不收。不要因为「提到过」就标收。

## 三、六种 field（不得自造）

| field | from / to 写法 | 备注 |
|---|---|---|
| `level` | 等级字符串 | 玄幻用。**悬疑、都市、言情等无等级体系的书，这一项不用** |
| `location` | LOC-id | 本章主要场景。跨场景的章取主场景，其余在 evidence 里注明 |
| `alive` | true / false | 死亡后所有出场会触发 `B_ALIVE_CONFLICT` |
| `holds` | ITEM-id 数组（**全量**） | 写变更后的完整列表，不是新增的那几条 |
| `known` | 字符串数组（**全量**），每条 ≤30 字 | **悬疑最重要**：谁在什么时候知道了什么 |
| `relations` | `{对方ID: 关系词}`（**全量**） | 改一段关系要写完整映射 |

**全量字段的意思是**：`holds` 原来有 3 样，新拿到 1 样，`to` 要写 4 样的完整列表，不是只写新的那 1 样。写增量的会被当成"现在只剩这 1 样"。

## 四、story_day 与 events

| 字段 | 写法 | 用途 |
|---|---|---|
| `story_day` | `{start, end}`，ISO 或 `YYYY-MM-DD HH:MM` | 本章覆盖的时间范围 |
| `events[]` | `{at, what, precision}` | 章内具体事件；`precision` 填 确定 / 推定 / 模糊 |

两个都是**可选**。不给不报错，只是该章不进时间线、不参与时间倒退检查。

**一章跨多个时间点时**（如第 1 章包含案发、发现尸体、审讯三段），`story_day` 给首尾范围，`events` 逐条列。

## 五、硬要求

| # | 要求 | 不遵守 |
|---|---|---|
| 1 | 每条 `changes` 必须带 `evidence`，写第几段或引原文 | 校验直接拒收 |
| 2 | `entity` 必须在 bible/index.json | 拒收并列出可用 ID |
| 3 | `from` 要等于上一章结算后的值 | merge 时报 `B_LEVEL_CONFLICT` 并跳过该条 |
| 4 | `story_day.start` 不早于上一章 | `check` 报 `B_TIME_BACKWARD`（block）。整章倒叙要在 events 里标清 |
| 5 | `new_entities` 里的 ID 要先建进 bible | 导入时提示「新实体还没进 bible」 |

## 六、操作流程

```bash
# 1. 写 delta 文件（agent 读正文后自己产）
#    路径：facts/delta/CN-002.json

# 2. 导入（会校验格式、实体、evidence）
novelctl --book <id> facts --chapter 2 --import <路径>

# 3. 看明细，确认抽对了
novelctl --book <id> facts --chapter 2

# 4. 合并进 state（幂等，重复跑不会重复写）
novelctl --book <id> facts --merge

# 5. 看结果
novelctl --book <id> facts --state
novelctl --book <id> view
```

## 七、常见抽错

| 错法 | 为什么错 | 怎么改 |
|---|---|---|
| `holds` 只写新拿到的 | 全量字段被当成增量，之前的持有物全丢 | 写完整列表 |
| `from` 填本章开头的推测值 | 与 state 当前值不符，被拦截 | 先 `facts --state` 看当前值 |
| `known` 写「他知道了一些事」这种笼统描述 | 后续无法用来判「说漏嘴」 | 写成具体事实陈述：「尸检报告的时间被人改过」 |
| 把回忆写进 events | 时间线会被拉回过去，触发倒退 | 回忆不记 events，或标 `precision: "回忆"` 并在 story_day 里排除 |
| 一次抽十章不逐章校验 | 中间某章错了，后面全部连锁 | 一章一导一 merge |

## 八、给用户的话术

用户不需要知道上面这些。他只要说：

- 「把这章的事实抽了」
- 「补一下第 2 到 10 章的事实」
- 「现在写到哪了」（你发现 `delta_ok=false` 就主动补）

**具体抽什么、怎么写、走哪些命令，是你的事。** 用户说一句话，你干完全部，报结果就行。

## 九、批量抽取时

| 情况 | 怎么做 |
|---|---|
| 章数 > 5 | 分批，每批 3–5 章，每批导完立刻 merge，不要攒到最后 |
| 中途某章报错 | 修那一章再继续，别跳过——跳过后面的 `from` 全对不上 |
| 涉及 bible 里没有的角色 | 先建实体再导，否则一致性检查认不出 |
| 老章补抽 | 从最早那章开始，按顺序推进，别从后往前 |
