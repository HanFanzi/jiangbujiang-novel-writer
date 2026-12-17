# 数据路径清单（从代码自动提取，勿手写）

**用途**：验证数据时必须照这份清单查，不靠记忆猜路径。

重新生成：`python3 jiangbujiang-novel-writer/tools/paths.py`
只校对不改盘：`python3 jiangbujiang-novel-writer/tools/paths.py --check`

| 路径 | 类型 | 用到它的代码 |
|---|---|---|
| `.staging` | 文件 | novelctl.py |
| `archives` | 目录 | novelctl.py |
| `archives/cold` | 目录 | novelctl.py |
| `archives/cold/CN-{N}.void.md` | 文件 | novelctl.py |
| `archives/cold/CN-{N}.v{N}.md` | 文件 | novelctl.py |
| `archives/manifest.{N}.json` | 文件 | novelctl.py |
| `bible/detail.json` | 文件 | novelctl.py |
| `bible/index.json` | 文件 | novelctl.py |
| `bible/view.md` | 文件 | novelctl.py |
| `chapters` | 目录 | novelctl.py |
| `chapters/CN-{N}.md` | 文件 | novelctl.py |
| `facts` | 目录 | novelctl.py |
| `facts/.merge_skipped.json` | 文件 | novelctl.py |
| `facts/canon.json` | 文件 | novelctl.py |
| `facts/debts.json` | 文件 | novelctl.py |
| `facts/delta` | 目录 | novelctl.py |
| `facts/delta/CN-{N}.json` | 文件 | novelctl.py |
| `facts/foreshadow.json` | 文件 | novelctl.py |
| `facts/open_threads.json` | 文件 | novelctl.py |
| `facts/refs.json` | 文件 | novelctl.py |
| `facts/state.json` | 文件 | novelctl.py |
| `facts/timeline.json` | 文件 | novelctl.py |
| `logs` | 目录 | novelctl.py |
| `logs/evidence.jsonl` | 文件 | novelctl.py |
| `logs/gates.jsonl` | 文件 | novelctl.py |
| `logs/hard_lock.jsonl` | 文件 | novelctl.py |
| `logs/review.jsonl` | 文件 | novelctl.py |
| `logs/version.jsonl` | 文件 | novelctl.py |
| `metrics/metrics.json` | 文件 | novelctl.py |
| `outline/chapters.json` | 文件 | novelctl.py |
| `outline/volumes.json` | 文件 | novelctl.py |
| `reviews` | 目录 | novelctl.py |
| `reviews/CN-{N}.md` | 文件 | novelctl.py |
| `reviews/CN-{N}.review6.md` | 文件 | novelctl.py |
| `style/style.json` | 文件 | novelctl.py |
| `style/user_profile.json` | 文件 | novelctl.py |
| `summaries` | 目录 | novelctl.py |
| `summaries/CN-{N}.json` | 文件 | novelctl.py |
| `summaries/CN-{N}.md` | 文件 | novelctl.py |

**历史上猜错过的**

| 猜成 | 实际 |
|---|---|
| `facts/style_profile.json` | `style/style.json` |
| `facts/style_notes.json` | `style/user_profile.json` |
