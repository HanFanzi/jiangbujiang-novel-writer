"""view.md 九区块渲染。"""
import os

from .util import read_json

BLOCK_TITLES = [
    "卷状态", "章节状态", "角色状态", "伏笔台账", "未闭合线索",
    "时间线", "设定索引", "我的风格", "批次记录",
]


def _pos(it) -> str:
    """机检项的位置写法。loc 有两种：{"para": N} 这类结构化定位，或 checker 直接
    给的可读串（如「第57段」）。串就照用——之前两处都当字典调 .get，遇到串就抛
    AttributeError，归档在写完 manifest 之后崩，留下一半新一半旧的报告。
    """
    loc = it.get("loc")
    if isinstance(loc, dict):
        return f"第 {loc.get('para')} 段" if loc.get("para") else "全章"
    if isinstance(loc, str) and loc.strip():
        return loc.strip()
    return "全章"


def _rv_mech(L, cfg, m, chapter, items, words, prev_chapter, planned):
    blocks = [x for x in items if x.get("severity") == "block"]
    warns = [x for x in items if x.get("severity") == "warn"]
    infos = [x for x in items if x.get("severity") == "info"]
    L.append("## 一、机检摘要")
    L.append("")
    if items:
        L.append("| 级别 | 码 | 位置 | 说明 |")
        L.append("|---|---|---|---|")
        for it in items:
            pos = _pos(it)
            L.append(f"| {it['severity']} | {it['code']} | {pos} | "
                     f"{it['msg'].lstrip('✗!i ')} |")
        L.append("")
        L.append(f"合计 {len(items)} 项：阻断 {len(blocks)} / 警告 {len(warns)} / 提示 {len(infos)}")
    else:
        L.append("无命中项。")
    L.append("")


def _rv_six(L, cfg, m, chapter, items, words, prev_chapter, planned):
    L.append("## 二、六视角审查")
    L.append("")
    L.append("| 视角 | 结论 |")
    L.append("|---|---|")
    for v in ("连续性", "人物", "节奏", "文风", "剧情逻辑", "读者视角"):
        L.append(f"| {v} | 未审 |")
    L.append("")
    L.append("> 本报告由归档流程生成，当前版本只做机检，六视角需接入模型审核后补。"
             "此处如实标「未审」，不伪造结论。")
    L.append("")


def _rv_contract(L, cfg, m, chapter, items, words, prev_chapter, planned):
    L.append("## 三、合同履行")
    L.append("")
    chapters_plan = {}
    L.append("| 类型 | 条目 | 结果 |")
    L.append("|---|---|---|")
    pc = (planned or {}).get(chapter) or {}
    for d in (pc.get("deliver") or []):
        L.append(f"| deliver | {d} | 未判 |")
    for f in (pc.get("forbid") or []):
        L.append(f"| forbid | {f} | 未判 |")
    if not (pc.get("deliver") or pc.get("forbid")):
        L.append("| — | 本章未设写前合同 | — |")
    L.append("")
    L.append("语义兑现与否需审核判定，当前一律标「未判」，不做机检替代。")
    L.append("")


def _rv_fix(L, cfg, m, chapter, items, words, prev_chapter, planned):
    blocks = [x for x in items if x.get("severity") == "block"]
    L.append("## 四、必改与申诉")
    L.append("")
    if blocks:
        L.append("| 编号 | 类别 | 位置 | 问题 | 处理 |")
        L.append("|---|---|---|---|---|")
        for i, b in enumerate(blocks, start=1):
            pos = _pos(b)
            L.append(f"| M{i} | 机检 | {pos} | {b['code']} | 未处理 |")
    else:
        L.append("无必改项。")
    L.append("")


def _rv_link(L, cfg, m, chapter, items, words, prev_chapter, planned):
    L.append("## 五、与上章衔接")
    L.append("")
    if prev_chapter is None or not prev_chapter:
        L.append("本章为首章，无上章可衔接。")
    else:
        L.append(f"上章为第 {prev_chapter} 章。衔接方式需人工判断（场景承接 / 时间跳跃 / 视角切换）。")
    L.append("")


def _rv_left(L, cfg, m, chapter, items, words, prev_chapter, planned):
    ch = next((c for c in m["chapters"] if c.get("chapter") == chapter), {})
    vol = next((v for v in m["volumes"] if v.get("volume_no") == ch.get("volume_no")), {})
    L.append("## 六、遗留")
    L.append("")
    leftovers = []
    # 这里不列「正文改过未重建」：本报告只在 archive 成功后生成，那时本章刚回写
    # status=ok，正文漂移不可能存在；要看漂移用 `rebuild`/doctor。
    # 事实抽没抽只看 facts.delta_ok（summary.dirty 已不表达这件事，P0-1 语义拆分）。
    fa = ch.get("facts") or {}
    if not fa.get("delta_ok"):
        leftovers.append("- 事实未提取（`facts.delta_ok=false`）")
    debts = ch.get("debt_ids") or []
    if debts:
        leftovers.append(f"- 登记债务 {len(debts)} 条")
    if not leftovers:
        leftovers.append("无。")
    L.extend(leftovers)
    L.append("")



def render_review(cfg, m, chapter, items, words, prev_chapter=None, planned=None):
    """生成 reviews/CN-xxx.md 六区块报告。

    原则：有数据的填，没数据的写「未审」。不伪造六视角结论。
    """
    ch = next((c for c in m["chapters"] if c["chapter"] == chapter), {})
    vol = next((v for v in m["volumes"] if v["volume_no"] == ch.get("volume_no")), {})
    blocks = [it for it in items if it["severity"] == "block"]
    warns = [it for it in items if it["severity"] == "warn"]
    infos = [it for it in items if it["severity"] == "info"]

    # verdict 跟 manifest 的 review.passed 三态走：null=还没人下结论（只有机检），
    # true=已结论通过，false=已审未过（含 degraded）。未结论时保留 machine_only 字样，
    # doctor 靠这个字样决定要不要去找 review6.md。
    rev = ch.get("review") if isinstance(ch.get("review"), dict) else {}
    passed = rev.get("passed")
    if blocks:
        verdict = "机检未通过"
    elif passed is True:
        verdict = "已审核通过"
    elif passed is None:
        verdict = "仅机检（未结论 machine_only）"
    else:
        verdict = "审核未过"

    L = []
    L.append(f"# 第 {chapter} 章 · 审查报告")
    L.append("")
    L.append("| 项 | 值 |")
    L.append("|---|---|")
    L.append(f"| 章号 | {chapter}（展示号 {ch.get('display_index', '—')}） |")
    L.append(f"| 卷 | 第 {ch.get('volume_no')} 卷《{vol.get('title','')}》 |")
    L.append(f"| 标题 | {ch.get('title_snapshot','')} |")
    L.append(f"| 版本 | v{ch.get('version',1)} |")
    L.append(f"| 字数 | {words} |")
    L.append(f"| 归档时间 | {ch.get('archived_at','')} |")
    L.append(f"| 审核结论 | {verdict} |")
    L.append("")
    _rv_mech(L, cfg, m, chapter, items, words, prev_chapter, planned)
    _rv_six(L, cfg, m, chapter, items, words, prev_chapter, planned)
    _rv_contract(L, cfg, m, chapter, items, words, prev_chapter, planned)
    _rv_fix(L, cfg, m, chapter, items, words, prev_chapter, planned)
    _rv_link(L, cfg, m, chapter, items, words, prev_chapter, planned)
    _rv_left(L, cfg, m, chapter, items, words, prev_chapter, planned)
    return "\n".join(L)


def _blk_volume(out, book_dir, cfg, m):
    out.append("## 1. 卷状态")
    out.append("")
    vols = m.get("volumes") or []
    if vols:
        out.append("| 卷号 | 卷名 | 状态 | 区间 | 已写章数 | 复盘时间 |")
        out.append("|---|---|---|---|---|---|")
        for v in vols:
            out.append(
                f"| {v.get('volume_no')} | {v.get('title','')} | {v.get('status','')} | "
                f"{v.get('chapter_from')}–{v.get('chapter_to')} | {v.get('chapter_count',0)} | "
                f"{v.get('review_done_at') or '未复盘'} |"
            )
    else:
        out.append("（无）")
    out.append("")

def _blk_chapters(out, book_dir, cfg, m):
    out.append("## 2. 章节状态")
    out.append("")
    chs = m.get("chapters") or []
    if chs:
        out.append("| 展示号 | 物理号 | 卷 | 标题 | 版本 | 状态 | 字数 |")
        out.append("|---|---|---|---|---|---|---|")
        for c in chs:
            f = c.get("chapter_file") or {}
            out.append(
                f"| {c.get('display_index') if c.get('display_index') is not None else '—'} | "
                f"{c.get('chapter')} | {c.get('volume_no')} | {c.get('title_snapshot','')} | "
                f"v{c.get('version',0)} | {c.get('status','')} | {f.get('words','')} |"
            )
    else:
        out.append("（无）")
    out.append("")

def _blk_chars(out, book_dir, cfg, m):
    out.append("## 3. 角色状态")
    out.append("")
    st = read_json(os.path.join(book_dir, "facts", "state.json"), {}) or {}
    ents = (st.get("entities") or {})
    chars = [(k, v) for k, v in ents.items() if str(k).startswith("CHAR-")]
    if chars:
        out.append("| ID | 名 | 等级 | 位置 | 最后变更章 |")
        out.append("|---|---|---|---|---|")
        for k, v in chars:
            # 整行一个 f-string（P2-6）：原来把 `if/else` 接在 f-string 后面，条件为假时
            # 整行只剩 `位置 | — |`——ID/名/等级三列凭空没了，表也错位。
            ch_txt = (f"第 {v.get('last_changed_chapter')} 章"
                      if v.get("last_changed_chapter") else "—")
            out.append(f"| {k} | {v.get('name','')} | {v.get('level','未定')} | "
                       f"{v.get('location','—')} | {ch_txt} |")
    else:
        out.append("（无。state.json 尚未由归档生成）")
    out.append("")

def _blk_foreshadow(out, book_dir, cfg, m):
    out.append("## 4. 伏笔台账")
    out.append("")
    fs = (read_json(os.path.join(book_dir, "facts", "foreshadow.json"), {}) or {}).get("items") or []
    if fs:
        out.append("| ID | 类型 | 线索 | 埋设章 | 计划回收 | 状态 |")
        out.append("|---|---|---|---|---|---|")
        for f in fs:
            out.append(f"| {f.get('id')} | {f.get('thread_type','normal')} | {f.get('desc') or f.get('carrier','')} | "
                       f"{f.get('planted_chapter')} | {f.get('plan_resolve') or '—'} | {f.get('status')} |")
    else:
        out.append("（无）")
    out.append("")

def _blk_threads(out, book_dir, cfg, m):
    out.append("## 5. 未闭合线索")
    out.append("")
    ot = (read_json(os.path.join(book_dir, "facts", "open_threads.json"), {}) or {}).get("items") or []
    if ot:
        out.append("| ID | 描述 | 埋设章 | 状态 |")
        out.append("|---|---|---|---|")
        for t in ot:
            flag = "dormant" if t.get("dormant") else ("orphan" if t.get("orphan") else "open")
            out.append(f"| {t.get('id')} | {t.get('desc','')} | {t.get('opened_chapter')} | {flag} |")
    else:
        out.append("（无）")
    out.append("")

def _blk_timeline(out, book_dir, cfg, m):
    out.append("## 6. 时间线")
    out.append("")
    tj = read_json(os.path.join(book_dir, "facts", "timeline.json"), {}) or {}
    evs = tj.get("events") or []
    chs = tj.get("chapters") or {}
    if evs or chs:
        if chs:
            out.append("| 章 | 起 | 止 |")
            out.append("|---|---|---|")
            for k in sorted(chs, key=lambda x: (len(x), x)):
                sd = chs[k] or {}
                out.append(f"| {k} | {sd.get('start') or '—'} | {sd.get('end') or '—'} |")
            out.append("")
        if evs:
            out.append("| 章 | 时间 | 事件 | 精度 |")
            out.append("|---|---|---|---|")
            for e in evs:
                out.append(f"| {e.get('chapter')} | {e.get('at') or '—'} | "
                           f"{e.get('what') or ''} | {e.get('precision') or ''} |")
    else:
        out.append("（无。delta 里补 story_day 与 events 后会自动出现）")
    out.append("")

def _blk_settings(out, book_dir, cfg, m):
    out.append("## 7. 设定索引")
    out.append("")
    idx = read_json(os.path.join(book_dir, "bible", "index.json"), []) or []
    if idx:
        out.append("| ID | 名称 | 分级 | 锁 | 一句话 |")
        out.append("|---|---|---|---|---|")
        for e in idx:
            grade = e.get("role_level") or e.get("importance") or "—"
            out.append(f"| {e.get('id')} | {e.get('name')} | {grade} | "
                       f"{e.get('lock','—')} | {e.get('one_liner','')} |")
    else:
        out.append("（无）")
    out.append("")

def _blk_style(out, book_dir, cfg, m):
    out.append("## 8. 我的风格")
    out.append("")
    up = read_json(os.path.join(book_dir, "style", "user_profile.json"), {}) or {}
    stl = read_json(os.path.join(book_dir, "style", "style.json"), {}) or {}
    met = stl.get("metrics") or {}
    if met or stl.get("directives") or up.get("aggregated"):
        if met:
            out.append("| 指标 | 值 |")
            out.append("|---|---|")
            for k, lab in (("avg_sentence_len", "平均句长"), ("median_sentence_len", "句长中位"),
                           ("short_sentence_ratio", "10 字内短句占比"), ("avg_para_len", "平均段长"),
                           ("dialogue_ratio", "对话占比"), ("longest_sentence", "最长句")):
                if met.get(k) is not None:
                    out.append(f"| {lab} | {met[k]} |")
        if stl.get("directives"):
            out.append("")
            out.append("写作要求：")
            for x in stl["directives"]:
                out.append(f"- {x}")
        if stl.get("avoid"):
            out.append("")
            out.append("要避免：")
            for x in stl["avoid"]:
                out.append(f"- {x}")
        if up.get("aggregated"):
            out.append("")
            out.append(f"从改稿中学到的倾向：{up['aggregated']}")
        if stl.get("source"):
            out.append("")
            out.append(f"（来源：{stl['source']}）")
    else:
        out.append("（无。跑 `style --learn` 从已写正文算一份）")
    out.append("")

def _blk_batches(out, book_dir, cfg, m):
    out.append("## 9. 批次记录")
    out.append("")
    bs = m.get("batches") or []
    if bs:
        out.append("| 卷 | 区间 | 确认时间 | 降级后新批 |")
        out.append("|---|---|---|---|")
        for b in bs:
            out.append(f"| {b.get('volume_no')} | {b.get('from')}–{b.get('to')} | "
                       f"{b.get('confirmed_at','')} | {'是' if b.get('after_blocked') else '否'} |")
    else:
        out.append("（无）")
    out.append("")

    gates = m.get("gates") or {}
    out.append("---")
    out.append("")
    # 值对象是 {confirmed_at, by, note, ...}；被手改成字符串时别去取键（会抛 TypeError），
    # 兜不住的一律按「未确认」显示。
    done = [(k, v) for k, v in gates.items()
            if isinstance(v, dict) and v.get("confirmed_at")]
    if done:
        out.append("闸门：" + " · ".join(f"{k.upper()}={v['confirmed_at']}" for k, v in done))
    else:
        out.append("闸门：g0 选型 / g1 设定 / g2 大纲 / g3 每批验收 均未确认")
    out.append("")


def render(book_dir: str, cfg: dict, m: dict) -> str:
    out = []
    _blk_volume(out, book_dir, cfg, m)
    _blk_chapters(out, book_dir, cfg, m)
    _blk_chars(out, book_dir, cfg, m)
    _blk_foreshadow(out, book_dir, cfg, m)
    _blk_threads(out, book_dir, cfg, m)
    _blk_timeline(out, book_dir, cfg, m)
    _blk_settings(out, book_dir, cfg, m)
    _blk_style(out, book_dir, cfg, m)
    _blk_batches(out, book_dir, cfg, m)
    return "\n".join(out)

