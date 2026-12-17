"""M0/M1 检查码。

script 可判：B_WORD_TOO_SHORT / B_SENSITIVE / W_WORDCOUNT / W_BANNED_WORD
            W_PARA_TOO_LONG / W_POV_BREAK / W_AI_PATTERN / W_QUOTE_UNCLOSED
            I_DIALOGUE_RATIO / I_MODIFIER_DENSITY / I_HOOK_REPEAT
"""
import os
import re

from .util import count_words, parse_paragraphs, read_text

DATA_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), "data")

WORD_HARD_MIN = 1000          # 低于此值平台无法发布
WORD_PLATFORM_MAX = 50000     # 平台单章上限，超过不好发也难读
PARA_TOO_LONG = 300
DIALOGUE_MIN, DIALOGUE_MAX = 0.30, 0.50
MODIFIER_PER_K = 30


def _load_pairs(name, has_suggestion=True):
    """读 `词|建议` 形式的表（用于不含正则的词表）。"""
    path = os.path.join(DATA_DIR, name)
    out = []
    if not os.path.exists(path):
        return out
    for line in read_text(path).splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        parts = line.split("|")
        key = parts[0].strip()
        if key:
            out.append((key, parts[1].strip() if len(parts) > 1 and has_suggestion else ""))
    return out


def _load_tsv(name):
    """读制表符分隔的表：`类别<TAB>正则<TAB>建议` 或 `正则<TAB>说明`。

    正则里允许出现 `|`，所以不能用竖线分隔。
    """
    path = os.path.join(DATA_DIR, name)
    out = []
    if not os.path.exists(path):
        return out
    for line in read_text(path).splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        cols = [c.strip() for c in line.split("\t")]
        level = "warn"
        if len(cols) >= 4:
            pattern, suggestion, level = cols[1], cols[2], cols[3] or "warn"
        elif len(cols) == 3:
            pattern, suggestion = cols[1], cols[2]
        elif len(cols) == 2:
            pattern, suggestion = cols[0], cols[1]
        else:
            continue
        if pattern:
            out.append((pattern, suggestion, level))
    return out


def load_banned():
    return _load_pairs("banned_words.txt")


def load_sensitive():
    return _load_pairs("sensitive_words.txt")


def load_ai_patterns():
    return _load_tsv("ai_patterns.txt")


def load_pov_patterns():
    return _load_tsv("pov_patterns.txt")


def item(code, severity, by, loc, msg):
    return {"code": code, "severity": severity, "by": by, "loc": loc, "msg": msg}


def _chk_words(body, words, paras, cfg, extra, items):
    cw = cfg.get("chapter_words") or {"min": 2500, "max": 3000}
    # 1. 字数硬下限（<1000 阻断）与区间外（警告）
    if words < WORD_HARD_MIN:
        items.append(item(
            "B_WORD_TOO_SHORT", "block", "script", {"para": None},
            f"✗ 字数 {words}，低于平台可发布下限 {WORD_HARD_MIN}。请补写或合并章节",
        ))
    elif words < cw["min"] or words > cw["max"]:
        items.append(item(
            "W_WORDCOUNT", "warn", "script", {"para": None},
            f"! 字数 {words}，偏离项目区间 {cw['min']}–{cw['max']}。可接受，但会拉低节奏一致性",
        ))
    if words > WORD_PLATFORM_MAX:
        items.append(item(
            "W_WORD_TOO_LONG", "warn", "script", {"para": None},
            f"! 字数 {words}，超过平台单章上限 {WORD_PLATFORM_MAX}。建议拆成两章再发",
        ))


def _chk_banned(body, words, paras, cfg, extra, items, banned=None):
    # 2. 硬禁词
    for w, suggestion in (banned if banned is not None else load_banned()):
        for pos in _find_all(body, w):
            if _is_false_positive(body, pos, w):
                continue
            para_no = _para_of(body, pos, paras)
            items.append(item(
                "W_BANNED_WORD", "warn", "script", {"word": w, "para": para_no},
                f"! 第 {para_no} 段出现「{w}」"
                + (f"，建议改为{suggestion}" if suggestion else "") + "。可保留，但需确认是否必要",
            ))


def _chk_sensitive(body, words, paras, cfg, extra, items):
    # 3. 平台红线词（表为空时不报，由 doctor 提示）
    for w, suggestion in (extra.get("sensitive") if extra.get("sensitive") is not None else load_sensitive()):
        pos = body.find(w)
        if pos >= 0:
            items.append(item(
                "B_SENSITIVE", "block", "script",
                {"word": w, "para": _para_of(body, pos, paras)},
                f"✗ 第 {_para_of(body, pos, paras)} 段命中平台红线词「{w}」。请改写该处",
            ))


def _chk_para(body, words, paras, cfg, extra, items):
    # 4. 单段过长
    for i, p in enumerate(paras, start=1):
        n = count_words(p, cfg.get("word_count_mode", "no_whitespace"))
        if n > PARA_TOO_LONG:
            items.append(item(
                "W_PARA_TOO_LONG", "warn", "script", {"para": i},
                f"! 第 {i} 段 {n} 字，超过 {PARA_TOO_LONG}。请拆成 2–3 段",
            ))


def _chk_pov(body, words, paras, cfg, extra, items):
    # 5. 视角越界
    for entry in (extra.get("pov") if extra.get("pov") is not None else load_pov_patterns()):
        pat, desc, lvl = (list(entry) + ["warn"])[:3] if not isinstance(entry, str) else (entry, "", "warn")
        try:
            m = re.search(pat, body)
        except re.error:
            continue
        if m:
            items.append(item(
                "W_POV_BREAK", lvl, "script",
                {"word": pat, "para": _para_of(body, m.start(), paras)},
                f"! 第 {_para_of(body, m.start(), paras)} 段疑似视角越界（{desc or pat}）。请改为当前视角可感知的写法",
            ))


def _chk_ai(body, words, paras, cfg, extra, items):
    # 6. AI 腔句式
    for entry in (extra.get("ai") if extra.get("ai") is not None else load_ai_patterns()):
        pat, suggestion, lvl = (list(entry) + ["warn"])[:3] if not isinstance(entry, str) else (entry, "", "warn")
        try:
            m = re.search(pat, body)
        except re.error:
            continue
        if m:
            hit = m.group(0)[:20]
            items.append(item(
                "W_AI_PATTERN", lvl, "script",
                {"word": pat, "para": _para_of(body, m.start(), paras)},
                f"! 第 {_para_of(body, m.start(), paras)} 段句式「{hit}」属 AI 腔"
                + (f"，建议{suggestion}" if suggestion else ""),
            ))


def _chk_quotes(body, words, paras, cfg, extra, items):
    # 7. 引号配对
    PAIRS = [("「", "」"), ("“", "”")]
    for i, p in enumerate(paras, start=1):
        bad = None
        for o, c in PAIRS:
            if p.count(o) != p.count(c):
                bad = (f"{o}…{c}", p.count(o), p.count(c))
                break
        if bad is None and p.count('"') % 2 != 0:
            bad = ('"', p.count('"'), p.count('"'))
        if bad:
            sym, no, nc = bad
            items.append(item(
                "W_QUOTE_UNCLOSED", "warn", "script", {"word": sym, "para": i},
                f"! 第 {i} 段引号 {sym} 开 {no} 个、闭 {nc} 个，配对不齐。请补齐或删掉半句",
            ))


def _chk_dialogue(body, words, paras, cfg, extra, items):
    # 8. 对话占比
    if words > 0:
        dlg = _dialogue_chars(body)
        ratio = dlg / words
        if ratio < DIALOGUE_MIN or ratio > DIALOGUE_MAX:
            items.append(item(
                "I_DIALOGUE_RATIO", "info", "script", {"para": None},
                f"i 对话占比 {ratio:.0%}，超出 {DIALOGUE_MIN:.0%}–{DIALOGUE_MAX:.0%}。全是叙述会闷，全是对话会单薄",
            ))


def _chk_modifier(body, words, paras, cfg, extra, items):
    # 9. 「的」字密度
    if words >= 500:
        per_k = body.count("的") / words * 1000
        if per_k > MODIFIER_PER_K:
            items.append(item(
                "I_MODIFIER_DENSITY", "info", "script", {"para": None},
                f"i 「的」字密度 {per_k:.0f}/千字，高于 {MODIFIER_PER_K}。长定语偏多，读着会拖",
            ))


def _chk_hook(body, words, paras, cfg, extra, items):
    # 10. 钩子类型连三章相同
    hook = extra.get("hook_type")
    prev_hooks = extra.get("prev_hooks") or []
    if hook and len(prev_hooks) >= 2 and all(h == hook for h in prev_hooks[-2:]):
        items.append(item(
            "I_HOOK_REPEAT", "info", "script", {"para": None},
            f"i 连续 3 章钩子同为「{hook}」。请换一种，读者会疲劳",
        ))



def _chk_level(body, words, paras, cfg, extra, items):
    """等级体系检查。没有 level_ladder 的书（如悬疑）直接跳过。

    W_UNDECLARED_LEVEL：正文出现了阶梯里的等级名，但本章 delta 没声明这个等级。
    B_LEVEL_REGRESS：某实体的等级 index 比上一章低，且没标 regress/seal 意图。
    """
    ladder = cfg.get("level_ladder") or []
    if not ladder:
        return
    alias = cfg.get("level_aliases") or {}
    # 正文里出现的等级名 → 归一化到 index
    idx_of = {name: i for i, name in enumerate(ladder)}
    for a, tgt in alias.items():
        if tgt in idx_of:
            idx_of[a] = idx_of[tgt]
    seen = {}
    for name, i in idx_of.items():
        if len(name) < 2:
            continue
        pos = body.find(name)
        if pos >= 0:
            seg = body.count("\n", 0, pos) + 1
            seen.setdefault(i, (name, seg))

    declared = set(extra.get("level_declared") or [])     # 本章 delta 声明过的 index
    for i, (name, seg) in seen.items():
        if i not in declared:
            items.append(item("W_UNDECLARED_LEVEL", "warn", "script", f"第{seg}段",
                              f"正文出现「{name}」（第 {i+1} 级），但本章 delta 没声明这个等级。"
                              f"等级变化要写进 changes 的 level 字段，否则前后对不上"))

    prev_idx = extra.get("level_prev")                    # {实体: 上一章的 index}
    cur_idx = extra.get("level_cur")                      # {实体: 本章的 index}
    intent = str(extra.get("level_intent") or "none")
    if prev_idx and cur_idx and intent not in ("regress", "seal"):
        for ent, pi in prev_idx.items():
            ci = cur_idx.get(ent)
            if ci is None or not isinstance(pi, int):
                continue
            if ci < pi:
                items.append(item("B_LEVEL_REGRESS", "warn", "script", "",
                                  f"{ent} 的等级从第 {pi+1} 级退到第 {ci+1} 级，"
                                  f"但没标退境或封印的意图。若非刻意，是写漏了"))



def _chk_water(body, words, paras, cfg, extra, items):
    """注水：连续多段既没对话、也没人物出场、也没动作动词。"""
    names = extra.get("entity_names") or []
    act = ("走", "跑", "看", "说", "推", "拉", "拿", "放", "坐", "站", "转",
           "抬", "低", "伸", "收", "开", "关", "打", "抓", "递", "接")
    streak, worst = 0, 0
    for i, para in enumerate(paras):
        t = para if isinstance(para, str) else str(para)
        has_dlg = ('"') in t or ("「" in t) or ("”" in t)
        has_name = any(n and n in t for n in names)
        has_act = any(a in t for a in act)
        if has_dlg or has_name or has_act:
            streak = 0
        else:
            streak += 1
            worst = max(worst, streak)
    if worst >= 5:
        items.append(item("W_WATER_WORD", "warn", "script", {"para": None},
                          f"连续 {worst} 段没有对话、没有人物、也没有动作——"
                          f"是纯环境或纯说明，读者会跳。砍掉一半，或把信息塞进人物动作里"))


def _chk_contract(body, words, paras, cfg, extra, items):
    """合同「未兑现」（W_CONTRACT_MISS）：只在 extra 里给了可判的关键词时才判。

    为什么默认不判：deliver 写的是自然语言（「不得让贺兰硎打赢」），从里面抽词去比正文，
    会把「提及对象」当成「禁止词」，大面积误报（实测玄幻 6 章、言情 1 章全被误判）。
    所以这里只做**弱提示**：抽得出关键词、且一个都没出现，提一句 warn；提不出词就不判。

    `forbid` 泄露（B_CONTRACT_LEAK）由六视角用语义判——原来这里有一段靠
    `contract_forbid_exact` 开关的 forbid 判定，从来没人打开过（等于死代码），
    已删（P2-6）；别再把它加回来：自然语言 forbid 抽词必误报。
    """
    must = extra.get("contract_deliver") or []
    for label, keys in must:
        # 提不出关键词就不判——条款是自然语言，硬判会误报
        if keys and not any(k in body for k in keys):
            items.append(item("W_CONTRACT_MISS", "warn", "script", {"para": None},
                              f"本章 deliver「{label[:24]}」里的 {keys[:3]} 一个都没出现，"
                              f"可能没兑现。要么补上，要么把这条挪到下一章"))

def check_text(body, cfg, chapter=None, banned=None, extra=None):
    """对正文跑 script 类检查，返回 (verdict, items, words)。

    extra 可传 {"sensitive":[...], "ai":[...], "pov":[...], "hook_type":str}
    """
    extra = extra or {}
    items = []
    words = count_words(body, cfg.get("word_count_mode", "no_whitespace"))
    cw = cfg.get("chapter_words") or {"min": 2500, "max": 3000}
    paras = parse_paragraphs(body)
    _chk_words(body, words, paras, cfg, extra, items)
    _chk_banned(body, words, paras, cfg, extra, items, banned)
    _chk_sensitive(body, words, paras, cfg, extra, items)
    _chk_para(body, words, paras, cfg, extra, items)
    _chk_pov(body, words, paras, cfg, extra, items)
    _chk_ai(body, words, paras, cfg, extra, items)
    _chk_quotes(body, words, paras, cfg, extra, items)
    _chk_dialogue(body, words, paras, cfg, extra, items)
    _chk_modifier(body, words, paras, cfg, extra, items)
    _chk_hook(body, words, paras, cfg, extra, items)
    _chk_level(body, words, paras, cfg, extra, items)
    _chk_water(body, words, paras, cfg, extra, items)
    _chk_contract(body, words, paras, cfg, extra, items)

    verdict = "fail" if any(it["severity"] == "block" for it in items) else "pass"
    return verdict, items, words


def _dialogue_chars(body: str) -> int:
    """引号内字符数（不计引号本身）。"""
    total = 0
    for m in re.finditer(r"「([^」]*)」|“([^”]*)”|\"([^\"]*)\"", body):
        total += sum(len(g) for g in m.groups() if g)
    return total


def _find_all(text, word):
    """找出所有出现位置。空词直接返回 []（P2-6）：空串能在任意位置「命中」，
    原来的 while 会 start += 0 → 死循环。"""
    if not word:
        return []
    out, start = [], 0
    while True:
        i = text.find(word, start)
        if i < 0:
            return out
        out.append(i)
        start = i + len(word)


# 这些词在不同语境下含义完全不同，命中后须做上下文排除后再判。
# 例：「十分」表程度是 AI 腔，但「四小时二十分」是时间。
AMBIGUOUS = {"十分", "一分", "一刻", "一秒", "半分", "半晌", "瞬间"}

TIME_CTX = ("时", "点", "刻", "分", "秒", "钟")
NUM_CTX = "零一二三四五六七八九十百千两几0-9"


def _is_false_positive(body, pos, word):
    """判断是否为误报。目前只处理时间表达这一类。"""
    if word not in AMBIGUOUS:
        return False
    left = body[max(0, pos - 4):pos]
    # 前文出现时间单位，或前文是数字且后文接时间单位 → 时间表达
    if any(c in left for c in TIME_CTX):
        return True
    right = body[pos + len(word): pos + len(word) + 2]
    if any(c in right for c in TIME_CTX):
        return True
    if left and left[-1] in NUM_CTX and any(c in right for c in TIME_CTX):
        return True
    return False


def _para_of(body: str, pos: int, paras) -> int:
    """按字符位置反查段落号（从 1 起）。"""
    cursor = 0
    for i, p in enumerate(paras, start=1):
        idx = body.find(p, cursor)
        if idx < 0:
            continue
        if idx <= pos <= idx + len(p):
            return i
        cursor = idx + len(p)
    return 1

# ---------------- 依赖 state / foreshadow 的一致性检查 ----------------

ALIVE_VERBS = ("说", "道", "问", "答", "笑", "哭", "喊", "叫", "骂",
               "走", "站", "坐", "起身", "抬头", "低头", "伸手", "拿下", "推", "拉",
               "看向", "盯", "回头", "点头", "摇头", "抽烟", "吐")
ALIVE_MENTION = ("的", "身上", "尸体", "照片", "名字", "案", "报告", "指甲",
                 "骨", "卷", "笔录", "口供", "伤", "死亡", "死", "生前")
# 记忆/回顾类动词：出现在名字前面时，说明是在回想，不是活人出场
ALIVE_MEMORY = ("想起", "记得", "梦见", "梦到", "梦里", "梦", "回忆", "回想", "念起",
                "记起", "说过", "问过", "提过")


def _dt_of(v):
    """把时间串解析成可比较对象。日期补零格式直接字符串比也行，这里统一走解析。"""
    from datetime import datetime as _dt
    t = str(v).strip().replace(" ", "T")
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return _dt.strptime(t, fmt)
        except ValueError:
            continue
    raise ValueError(f"不可解析的时间: {v!r}")


def _inside_quote(body, pos):
    """判断某个位置是否落在成对的引号（「」“”""）之内。"""
    seg = body[:pos]
    for op, cl in (("「", "」"), ("“", "”"), ('"', '"')):
        n = seg.count(op) - seg.count(cl)
        if op == cl:
            n = seg.count(op)
        if n % 2 == 1:
            return True
    return False


def _alive_conflict_at(body, name):
    """名字出现在正文里，判断是「活人出场」还是「正常提及」。

    只看名字后 15 字：跟着对话/活人动作词才算出场；跟着「的/尸体/照片」这类算提及。
    找不到任何一处像出场就返回 None——宁可漏报，不误杀正常写作。
    """
    start = 0
    while True:
        pos = body.find(name, start)
        if pos < 0:
            return None
        tail = body[pos + len(name): pos + len(name) + 15]
        head = body[max(0, pos - 8): pos]
        if any(m in head for m in ALIVE_MEMORY):
            start = pos + len(name)
            continue          # 名字前是「想起/说过/梦里」，是回想不是出场
        if _inside_quote(body, pos):
            start = pos + len(name)
            continue          # 名字在引号内 = 有人提到他，不是他出场
        if not any(m in tail for m in ALIVE_MENTION) and any(v in tail for v in ALIVE_VERBS):
            return pos
        start = pos + len(name)


def check_state_consistency(body, chapter, book_dir):
    """已死角色出场、伏笔逾期。没有对应数据就静默跳过，不误报。"""
    import json as _json
    import os as _os
    items = []
    if chapter is None:
        return items

    # 1. 已死角色出场（B_ALIVE_CONFLICT）
    sp = _os.path.join(book_dir, "facts", "state.json")
    if _os.path.exists(sp):
        try:
            st = _json.load(open(sp, encoding="utf-8"))
        except Exception as e:
            items.append(item("W_CHECK_SKIPPED", "warn", "script", {"para": None},
                              f"! state.json 读不了（{type(e).__name__}），生死检查已跳过。跑 doctor 修"))
            st = {}
        for eid, ent in (st.get("entities") or {}).items():
            if not str(eid).startswith("CHAR-"):
                continue
            if ent.get("alive", True) is not False:
                continue
            names = [ent.get("name")] + list(ent.get("aliases") or [])
            for nm in dict.fromkeys(n for n in names if n):
                hit = _alive_conflict_at(body, nm)
                if hit is not None:
                    items.append(item(
                        "B_ALIVE_CONFLICT", "block", "script",
                        {"para": _para_of(body, hit, parse_paragraphs(body))},
                        f"✗ `{nm}` 在 state 里已死亡，本章却像活人一样动了："
                        f"「{body[max(0,hit-6):hit+14].replace(chr(10),' ')}」。"
                        f"回忆、指认、看照片属正常提及，改写成那一类即可",
                    ))
                    break

    # 2. 时间倒退（B_TIME_BACKWARD）：本章时间范围早于上一章
    tp = _os.path.join(book_dir, "facts", "timeline.json")
    if _os.path.exists(tp):
        try:
            tl = _json.load(open(tp, encoding="utf-8")) or {}
        except Exception as e:
            items.append(item("W_CHECK_SKIPPED", "warn", "script", {"para": None},
                              f"! timeline.json 读不了（{type(e).__name__}），时间倒退检查已跳过"))
            tl = {}
        chs = tl.get("chapters") or {}
        cur = chs.get(str(chapter)) or {}
        prevs = [(int(k), v) for k, v in chs.items() if str(k).isdigit() and int(k) < chapter]
        if cur.get("start") and prevs:
            prevs.sort(key=lambda x: x[0])
            pn, pv = prevs[-1]
            if pv.get("start"):
                try:
                    t_cur = _dt_of(cur["start"])
                    t_prev = _dt_of(pv["start"])
                except Exception:
                    t_cur = t_prev = None
                # 解析失败就不比，避免拿不可比的东西当结论
                if t_cur is not None and t_prev is not None and t_cur < t_prev:
                    items.append(item(
                        "B_TIME_BACKWARD", "block", "script", {"para": None},
                        f"✗ 本章时间从 {cur['start']} 开始，早于第 {pn} 章的 {pv['start']}。"
                        f"整章倒叙的话请在 story_day 里标出，否则是时间线倒退",
                    ))

    # 3. 伏笔逾期（W_FORESHADOW_OVERDUE）
    fp = _os.path.join(book_dir, "facts", "foreshadow.json")
    if _os.path.exists(fp):
        try:
            fs = (_json.load(open(fp, encoding="utf-8")) or {}).get("items") or []
        except Exception as e:
            items.append(item("W_CHECK_SKIPPED", "warn", "script", {"para": None},
                              f"! foreshadow.json 读不了（{type(e).__name__}），伏笔逾期检查已跳过"))
            fs = []
        for f in fs:
            plan = f.get("plan_resolve")
            if not isinstance(plan, int):
                continue
            if f.get("status") != "open":
                continue
            if chapter > plan + 5:
                items.append(item(
                    "W_FORESHADOW_OVERDUE", "warn", "script", {"para": None},
                    f"! 伏笔 {f.get('id')}「{str(f.get('desc'))[:16]}」计划第 {plan} 章回收，"
                    f"已到第 {chapter} 章还没收。要么本章处理，要么调 plan_resolve",
                ))
    return items

# ---------------- 需要数据的检查 ----------------

def check_data_codes(body, chapter, book_dir, m=None):
    """需要摘要/bible/历史记录的码。没数据就跳过，不误报。"""
    import json as _json
    import os as _os
    items = []
    if chapter is None:
        return items

    # I_UNKNOWN_NAME 已放弃：中文没有人名标记，「我想说」与「张三说」字面无法区分，
    # 正则版误报率接近 100%。这个码只能交给模型判，不在这里硬做。

    # 2. W_SUMMARY_MD_DRIFT / W_SUMMARY_MISMATCH：摘要与 json/正文对不上
    md = _os.path.join(book_dir, "summaries", f"CN-{chapter:03d}.md")
    js = _os.path.join(book_dir, "summaries", f"CN-{chapter:03d}.json")
    if _os.path.exists(js):
        try:
            rec = _json.load(open(js, encoding="utf-8")) or {}
        except Exception as e:
            # 摘要读不了 = 摘要漂移/条数两项没跑；不阻断，但要让上层看得见（P2-5）
            items.append(item("W_CHECK_SKIPPED", "warn", "script", {"para": None},
                              f"! summaries/CN-{chapter:03d}.json 读不了（{type(e).__name__}），"
                              f"摘要漂移与条数检查已跳过。跑 doctor 看它怎么了"))
            rec = {}
        if rec and _os.path.exists(md):
            try:
                import hashlib as _h
                cur_hash = _h.sha256(open(md, "rb").read()).hexdigest()
                rec_md = (rec.get("summary_md_sha256") or rec.get("sha256"))
                if rec_md and rec_md != cur_hash and len(str(rec_md)) == 64:
                    items.append(item(
                        "W_SUMMARY_MD_DRIFT", "warn", "script", {"para": None},
                        f"! 第 {chapter} 章摘要 md 被改过（hash 对不上 json 记录）。"
                        f"跑 `archive --chapter {chapter} --force` 重建，或确认改动是有意的",
                    ))
            except (OSError, ValueError, TypeError):
                # 摘要 md 读不了，等于这项检查没跑；不阻断但要让上层知道
                items.append(item("W_SUMMARY_MD_UNREADABLE", "info", "script", {"para": None},
                                  f"第 {chapter} 章摘要 md 读不了，摘要漂移检查没跑"))
            # events 条数：摘要记了 N 件事，但章节 has_events 标记不符
            ev = rec.get("events")
            if isinstance(ev, list):
                if len(ev) > 12:
                    items.append(item(
                        "W_SUMMARY_MISMATCH", "warn", "script", {"para": None},
                        f"! 第 {chapter} 章摘要记了 {len(ev)} 件事，超过单章上限 12。"
                        f"摘要过细，压缩到 3–5 件",
                    ))

    # 3. I_REPEAT_ERROR：同码最近 3 章里出现 ≥3 次
    if m:
        hist = {}
        for c in (m.get("chapters") or []):
            n = c.get("chapter")
            if n is None or not (chapter - 3 <= n < chapter):
                continue
            for cd in ((c.get("last_check") or {}).get("codes") or []):
                hist.setdefault(cd, []).append(n)
        for cd, ns in hist.items():
            if len(ns) >= 3:
                items.append(item(
                    "I_REPEAT_ERROR", "info", "script", {"para": None},
                    f"i 最近 3 章里「{cd}」出现 {len(ns)} 次（第 {ns} 章）。"
                    f"同一个毛病反复出现，值得专门改一次写法",
                ))

    # 4. B_VOID_REF：正文提到已删（void）章的标题
    if m:
        for vc in (m.get("chapters") or []):
            if vc.get("status") != "void":
                continue
            vn = vc.get("chapter")
            # 先把「第N章」前缀剥掉（阿拉伯数字与中文数字都算），只留标题本体
            title = re.sub(r"^第[零一二三四五六七八九十百千0-9]+章\s*", "",
                           (vc.get("title_snapshot") or "")).strip()
            if title and len(title) >= 3 and title in body:
                items.append(item(
                    "B_VOID_REF", "block", "script", {"para": None},
                    f"✗ 正文提到「{title}」，但第 {vn} 章已标 void 删除。"
                    f"引用已删章的内容读者会对不上",
                ))

    # 5. B_TIME_CONFLICT：同一天多章跨度之和超 24 小时
    tl_path = _os.path.join(book_dir, "facts", "timeline.json")
    if _os.path.exists(tl_path):
        try:
            tl = _json.load(open(tl_path, encoding="utf-8")) or {}
        except Exception as e:
            # 时间线读不了 = 同日跨章时长检查没跑；不阻断但要说出来（P2-5）
            items.append(item("W_CHECK_SKIPPED", "warn", "script", {"para": None},
                              f"! facts/timeline.json 读不了（{type(e).__name__}），"
                              f"同日多章跨 24 小时检查已跳过。跑 doctor 看它怎么了"))
            tl = {}
        chs = tl.get("chapters") or {}
        cur = chs.get(str(chapter)) or {}
        day = (cur.get("start") or "")[:10]
        if day:
            same = [v for k, v in chs.items()
                    if str(k).isdigit() and (v.get("start") or "")[:10] == day]
            total = sum(v.get("span_hours") or 0 for v in same
                        if isinstance(v.get("span_hours"), (int, float)))
            if len(same) > 1 and total > 24:
                items.append(item(
                    "B_TIME_CONFLICT", "block", "script", {"para": None},
                    f"✗ {day} 这一天 {len(same)} 章合计跨 {total:.0f} 小时，超过 24。"
                    f"把某章挪到别的日子，或调 span_hours",
                ))
    return items
