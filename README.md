# 匠不匠 · 百万级网文写作大师（`jiangbujiang-novel-writer`）

中文长篇网文的写作技能包：设定 → 卷章大纲 → 逐章写作 → 机检 → 审核 → 归档 → 导出。维护角色状态、伏笔台账与时间线，防写到几百章时人设崩、伏笔漏、前后矛盾。

- 作者：匠不匠
- 版本：1.0.0
- 运行环境：Python ≥ 3.11，**只用标准库**，无第三方依赖
- 适配平台：番茄小说（默认）；参数可配

## 触发示例

| 说 | 做 |
|---|---|
| 「我要写一本玄幻题材 300 万字小说，你看着办」 | 开书：问八项（平台/频道/题材/单章字数/每卷章数/总字数/视角/每批确认章数）→ `init` → 填 bible → 排卷章大纲 |
| 「写第 N 章」「继续写」「写第 N 章并归档」 | 按大纲写正文 → 抽事实 → 机检 → 审核结论 → 归档 |
| 「这章有没有问题」「检查一下」 | `check` 机检 → 出六视角检查包 → `review --conclude pass\|fail` |
| 「我改了第 N 章」 | `rebuild` 标脏 → 重新 `archive` → 重抽事实 → 重审 |
| 「导出来」「我要发布」 | `export` 按平台规范导出 |
| 「现在写到哪了」「查一下」 | `view` / `doctor` |

完整路由见 `SKILL.md`。

## 目录结构

```
.
├── SKILL.md            # 技能主文件（路由 + 全流程规范）
├── references/         # 18 份参考：题材、写作手法、事实抽取、拆书、验收等
├── scripts/novelctl.py # 唯一 CLI 入口：init / outline / archive / check / review / export / selftest …
├── lib/                # CLI 内部模块
├── tools/              # audit / paths / doc_stats / sync_index / ci.sh
└── data/               # 配置与模板数据
```

## 安装

**方式一：上传 zip（WorkBuddy / 开放平台）**

1. 下载本仓库 Release 的 `jiangbujiang-novel-writer.zip`（或自行打包）。
2. 在 WorkBuddy「技能」中上传安装。

**方式二：放进技能目录**

```bash
git clone <repo-url> ~/.workbuddy/skills/jiangbujiang-novel-writer
```

**方式三：手动打包**

```bash
python3 -c "
import zipfile, pathlib
src = pathlib.Path('jiangbujiang-novel-writer'); out = 'jiangbujiang-novel-writer.zip'
with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
    for p in src.rglob('*'):
        if p.is_file() and '__pycache__' not in p.parts: z.write(p, p.relative_to(src.parent))
"
```

> 注意：上传用的 zip 要求 **最多两层目录**（`技能名/文件` 或 `技能名/子目录/文件`），且 `SKILL.md` 的 frontmatter 需 8 个必填字段（`name`/`display_name`/`display_name_en`/`description`/`description_zh`/`description_en`/`version`/`author`）。

## 自检

```bash
python3 scripts/novelctl.py selftest                       # 20 步全过才算正常
python3 tools/audit.py --round 1                           # 42 项审计
python3 tools/paths.py --check                             # 路径引用一致性
python3 tools/doc_stats.py --check                         # 文档体量
python3 -m unittest discover -s ../tests                   # 18 用例（需保留 tests 目录）
```

仓库内仅提供技能本体，`selftest` 可直接运行。

## 说明

- 不代写平台简介与封面，不承诺可签约，不改已完结作品。
- 平台联调参数以番茄小说为准；平台规则变更时按 `references/` 内对应文档调整。
