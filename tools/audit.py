#!/usr/bin/env python3
"""四方法代码审计器。一跑一轮，输出结构化发现。

四种方法：
  1 static  静态：语法、码表齐全、吞异常、未用函数、路径
  2 dynamic 运行：正例跑通、反例必报、边界值
  3 diff    差分：幂等、重生成一致、索引同步
  4 cross   交叉：台账 vs 正文、canon vs 章节、timeline vs delta

用法：
  python3 jiangbujiang-novel-writer/tools/audit.py --round 1
"""
import argparse, ast, datetime, glob, hashlib, json, os, platform, re, shutil, subprocess, sys, tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WS = os.path.dirname(ROOT)
CTL = os.path.join(ROOT, "scripts", "novelctl.py")
SRC = [os.path.join(ROOT, "scripts", "novelctl.py")] + \
      [f for f in glob.glob(os.path.join(ROOT, "lib", "*.py"))]
BOOKS = [b for b in ("xuanyi-001", "chuju-001", "dundao-001", "huoli-001")
         if os.path.isdir(os.path.join(WS, "novels", b))]

findings = []


def add(kind, item, ok, detail):
    findings.append({"method": kind, "item": item, "ok": ok, "detail": detail})


def run(args, root=None, book=None, timeout=60):
    cmd = [sys.executable, CTL]
    if root:
        cmd += ["--root", root]
    if book:
        cmd += ["--book", book]
    cmd += args
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    return p.returncode, (p.stdout + p.stderr).strip()


# ---------- 0 造数 ----------
def seed_min(book_dir):
    """给审计临时书补最小设定/大纲，让 g0/g1/g2 的判据有东西可判。

    为什么审计要造数据：闸门是硬拦，新书不过 g0/g1/g2 就 archive 不动。
    不补这一步，"反例·空正文" 拿到的是闸门的错，字数码（B_WORD_TOO_SHORT）根本
    没跑——那条用例会变成假绿。补数据不加审计项，只是把被测路径恢复回去。
    """
    def dump(rel, obj):
        p = os.path.join(book_dir, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)

    dump("bible/index.json", [{"id": "CHAR-001", "name": "审计用", "type": "CHAR",
                               "lock": "soft", "one_liner": "审计用角色"}])
    dump("bible/detail.json", {"entities": [{"id": "CHAR-001", "type": "CHAR",
                                             "name": "审计用", "level": "未定",
                                             "alive": True, "known": [], "relations": {}}]})
    dump("outline/volumes.json", [
        {"volume_no": 1, "title": "卷一", "status": "writing", "chapter_from": 1,
         "chapter_to": 30, "vol_goal": "审计卷目标", "opening_conflict": "审计开场冲突",
         "end_state": {"protagonist_level": "未定", "strongest_enemy": "无"}},
        {"volume_no": 2, "title": "卷二", "status": "planning", "chapter_from": 31,
         "chapter_to": 60, "vol_goal": "审计卷二骨架"}])
    dump("outline/chapters.json",
         [{"chapter": n, "volume_no": 1, "title": f"第{n}章", "goal": f"目标{n}",
           "must_happen": ["主角出场", "抛出目标", "留下钩子"] if n == 1 else [],
           "void": False} for n in range(1, 31)])
    dump("facts/foreshadow.json", {"items": [{"id": "FS-001", "thread_type": "ultimate",
                                              "planted_chapter": 1, "desc": "审计用终极悬念",
                                              "status": "open", "plan_resolve": None}]})
    return book_dir


def pass_gates(root, book, gates=("g0", "g1", "g2")):
    """逐道确认闸门。返回第一道没过的 (码, 输出)，全过返回 (0, "")。"""
    for g in gates:
        c, o = run(["set", "--gate", g, "--confirm"], root=root, book=book)
        if c != 0:
            return c, f"{g}: {o}"
    return 0, ""


# ---------- 1 static ----------
def m_static():

    # 语法
    bad = []
    for f in SRC:
        try:
            compile(open(f, encoding="utf-8").read(), f, "exec")
        except SyntaxError as e:
            bad.append(f"{os.path.basename(f)}:{e.lineno}")
    add("static", "语法编译", not bad, "全部通过" if not bad else f"失败 {bad}")

    # 吞异常
    src = "".join(open(f, encoding="utf-8").read() for f in SRC)
    n1 = len(re.findall(r"except Exception\s*:\s*\n\s*pass", src))
    n2 = len(re.findall(r"^\s*except\s*:", src, re.M))
    add("static", "静默吞异常", n1 == 0 and n2 == 0, f"Exception:pass={n1} 裸except={n2}")

    # 码表：五类都要有，且每个 E_ 码（novelctl + lib 全域）都得登记进 EXIT_OF 单点表（P0-4）。
    # 之前这里恒 True（只报个数），等于「加码不用登记、退出码随便返」没人管。
    codes = set(re.findall(r'"(B_[A-Z_]+|W_[A-Z_]+|I_[A-Z_]+|D_[A-Z_]+|E_[A-Z_]+)"', src))
    main_src = open(SRC[0], encoding="utf-8").read()
    by = {k: sum(1 for c in codes if c.startswith(k + "_")) for k in ("B", "W", "I", "D", "E")}
    # E_ 码扫全量（novelctl + lib/*.py）：lib 抛的 E_LOCKED / E_MANIFEST_BROKEN 也是 E_ 码，
    # 退出码同样走这张表（B4 尾巴）。E_X 是文档里的占位例子，不算。
    e_codes = set(re.findall(r'"(E_[A-Z_]+)"', src)) - {"E_X"}
    m_exit = re.search(r"EXIT_OF\s*=\s*\{(.*?)\n\}", main_src, re.S)
    declared = set(re.findall(r'"(E_[A-Z_]+)"\s*:', m_exit.group(1))) if m_exit else set()
    no_table = sorted(e_codes - declared)
    add("static", "检查码总数",
        bool(codes) and all(by.values()) and not no_table,
        f"{len(codes)} 个（B{by['B']}/W{by['W']}/I{by['I']}/D{by['D']}/E{by['E']}）；"
        f"E 码未进 EXIT_OF 表 {len(no_table)}：{no_table[:5]}")

    # 未调用函数
    tree = ast.parse(open(SRC[0], encoding="utf-8").read())
    defs, calls = set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef):
            defs.add(node.name)
        elif isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            calls.add(node.id)
        elif isinstance(node, ast.Attribute):
            calls.add(node.attr)
    dead = sorted(f for f in defs if f not in calls and not f.startswith("_")
                  and not f.startswith("cmd_"))
    add("static", "未调用函数", len(dead) == 0, f"{len(dead)} 个：{dead[:6]}")

    # 路径清单：只校对不写盘（--check）。审计不该改仓库文件（P2-11）——
    # 之前这里调无参 paths.py，每跑一轮审计就顺手重写 references/paths.md。
    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "paths.py"), "--check"],
                       capture_output=True, text=True)
    out = (p.stdout + p.stderr).strip().splitlines()
    add("static", "路径清单一致", p.returncode == 0, (out[-1] if out else "")[:60])

    # paths.py --check 必须只读（P1-17 / P2-11）：审计调它不该改仓库文件。
    # 断言方式：跑前跑后比 references/paths.md 的 sha——文件被动过就是失败。
    pp = os.path.join(ROOT, "references", "paths.md")
    before = hashlib.sha256(open(pp, "rb").read()).hexdigest() if os.path.exists(pp) else ""
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "paths.py"), "--check"],
                   capture_output=True, text=True)
    after = hashlib.sha256(open(pp, "rb").read()).hexdigest() if os.path.exists(pp) else ""
    add("static", "paths --check 不写盘", bool(before) and before == after,
        f"sha {before[:12]} → {after[:12]}")


# ---------- 2 dynamic ----------
def m_dynamic():
    p = subprocess.run([sys.executable, CTL, "selftest"], capture_output=True, text=True)
    ok = "失败 0 步" in p.stdout
    add("dynamic", "selftest 全流程", ok, p.stdout.strip().split("\n")[0][:60])

    T = tempfile.mkdtemp()
    os.makedirs(os.path.join(T, "novels"))
    try:
        run(["init", "--title", "审"], root=T, book="a")
        B = os.path.join(T, "novels", "a")

        # 闸门是硬拦：不先过 g0/g1/g2，下面每条 archive 用例都停在闸门上，
        # 拿到的是 E_GATE_UNCONFIRMED 而不是它本来要测的码（假绿）。
        # 这里不加审计项（保持 39 项）：闸门没过会在下面用例的 detail 里显出来。
        seed_min(B)
        gc, gmsg = pass_gates(T, "a")

        # 反例：空正文（要测的是字数码，所以判据必须锁在 B_WORD_TOO_SHORT + exit 2）
        open(os.path.join(B, "chapters", "CN-001.md"), "w", encoding="utf-8").write("# 第一章\n\n")
        c, o = run(["archive", "--chapter", "1"], root=T, book="a")
        detail = o.split("\n")[0][:50]
        if gc != 0:
            detail = f"闸门没过，用例作废：{gmsg[:40]}"
        add("dynamic", "反例·空正文", "B_WORD_TOO_SHORT" in o and c == 2, detail)

        # 反例：章号 0（章号校验在闸门之前，不受影响）
        c, o = run(["archive", "--chapter", "0"], root=T, book="a")
        add("dynamic", "反例·章号0", "1 开始" in o, o.split("\n")[0][:50])

        # 反例：章号 9999（同上，文件存在性在闸门之前）
        c, o = run(["archive", "--chapter", "9999"], root=T, book="a")
        add("dynamic", "反例·章号不存在", c != 0, o.split("\n")[0][:50])

        # 反例：坏 JSON（doctor 是只读命令，不受闸门管）
        open(os.path.join(B, "facts", "state.json"), "w", encoding="utf-8").write("{bad")
        c, o = run(["doctor"], root=T, book="a")
        add("dynamic", "反例·损坏JSON", "Traceback" not in o, o.split("\n")[0][:50])

        # 边界：2499 / 2500 字
        for w, want in ((2499, True), (2500, False), (3001, True)):
            body = "# 第一章\n\n" + "字" * w
            open(os.path.join(B, "chapters", "CN-001.md"), "w", encoding="utf-8").write(body)
            c, o = run(["check", "--chapter", "1"], root=T, book="a")
            got = "W_WORDCOUNT" in o      # W_ 级是 warn，verdict 仍是 pass，要看码
            add("dynamic", f"边界·{w}字", got == want, f"报字数码={got} 期望={want}")
    finally:
        shutil.rmtree(T, ignore_errors=True)


# ---------- 3 diff ----------
def m_diff():
    for b in BOOKS[:1]:
        T = tempfile.mkdtemp()
        os.makedirs(os.path.join(T, "novels"))
        try:
            shutil.copytree(os.path.join(WS, "novels", b), os.path.join(T, "novels", b))
            fp = os.path.join(T, "novels", b, "facts", "foreshadow.json")
            h1 = len(json.load(open(fp, encoding="utf-8"))["items"])
            run(["facts", "--merge"], root=T, book=b)
            h2 = len(json.load(open(fp, encoding="utf-8"))["items"])
            run(["facts", "--merge"], root=T, book=b)
            h3 = len(json.load(open(fp, encoding="utf-8"))["items"])
            add("diff", "merge 幂等", h2 == h3, f"{h1}→{h2}→{h3}")
        finally:
            shutil.rmtree(T, ignore_errors=True)

    p = subprocess.run([sys.executable, os.path.join(ROOT, "tools", "sync_index.py")],
                       capture_output=True, text=True)
    add("diff", "索引同步", p.returncode == 0, (p.stdout or p.stderr).split("\n")[0][:60])


# ---------- 4 cross ----------
def m_cross():
    for b in BOOKS:
        B = os.path.join(WS, "novels", b)
        # 伏笔台账：标收的是否有 resolved_chapter
        try:
            fs = json.load(open(os.path.join(B, "facts", "foreshadow.json"), encoding="utf-8"))["items"]
            bad = [x["id"] for x in fs if x.get("status") == "resolved" and not x.get("resolved_chapter")]
            add("cross", f"{b} 伏笔收有章号", not bad, f"{len(bad)} 条缺章号 {bad[:3]}")
        except (OSError, ValueError, KeyError) as e:
            add("cross", f"{b} 伏笔台账", False, f"读不了 {type(e).__name__}")

        # canon：已揭的是否有章号
        cp = os.path.join(B, "facts", "canon.json")
        if os.path.exists(cp):
            cn = json.load(open(cp, encoding="utf-8"))["items"]
            bad = [x["id"] for x in cn if x.get("revealed") and not x.get("revealed_at")]
            add("cross", f"{b} canon揭有章号", not bad, f"{len(bad)} 条缺 {bad[:3]}")

        # manifest hash 与正文
        try:
            sys.path.insert(0, ROOT)
            from lib.util import sha256_file
            m = json.load(open(os.path.join(B, "chapters", ".manifest.json"), encoding="utf-8"))
            bad = []
            for c in m["chapters"]:
                fp2 = os.path.join(B, "chapters", f"CN-{c['chapter']:03d}.md")
                if not os.path.exists(fp2):
                    continue
                if sha256_file(fp2) != (c.get("chapter_file") or {}).get("sha256"):
                    bad.append(c["chapter"])
            add("cross", f"{b} hash一致", not bad, f"{len(bad)} 章不符 {bad[:4]}")
        except (OSError, ValueError, KeyError, ImportError) as e:
            add("cross", f"{b} hash检查", False, f"{type(e).__name__}")


# ---------- 5 规格逐条对照 ----------
def m_spec():
    """规格里的码表 vs 代码里的字面量。规格说有但代码没有 = 没实现。"""
    spec = os.path.join(WS, "网文写作技能 V3.9.md")
    if not os.path.exists(spec):
        add("spec", "规格文件", False, "找不到规格")
        return
    t = open(spec, encoding="utf-8").read()
    spec_codes = set(re.findall(r"`?(B_[A-Z_]+|W_[A-Z_]+|I_[A-Z_]+|D_[A-Z_]+|E_[A-Z_]+)`?",
                                t))
    src = "".join(open(f, encoding="utf-8").read() for f in SRC)

    # 判「实现了」必须看判定位置，不能只查名字出没出现。
    # 之前用 c not in src（子串）把「review 材料里提到这个码」当成实现，
    # B_HOLD_CONFLICT / B_LOC_CONFLICT / W_OPENING_* 都只在 review 的待判表格里，
    # 一个 item() 都没调，审计却报「缺 0」——假通过。
    implemented = set()
    for pat in (r'item\(\s*"((?:[BWDIE])_[A-Z_]+)"',          # item("B_X", ...)
                r'"error"\s*:\s*"((?:[BWDIE])_[A-Z_]+)"',      # {"error": "E_X"}
                r'"code"\s*:\s*"((?:[BWDIE])_[A-Z_]+)"'):      # {"code": "D_X"}
        implemented |= set(re.findall(pat, src))

    # 规格里标 by=review 的码，本来就不该有代码判定——它们靠六视角的语义判断。
    # 只看 by=script 的：那些说好「脚本判」，就必须有 item()/error 判定点。
    review_by = set(re.findall(r"\|\s*`?([BWDIE]_[A-Z_]+)`?\s*\|[^|]*\|[^|]*\|\s*review\s*\|", t))
    review_by |= set(re.findall(r"\|\s*\*\*`?([BWDIE]_[A-Z_]+)`?\*\*\s*\|\s*\*\*review\*\*", t))
    # 规格的码表还有「加粗码 + 加粗严重度 + 加粗说明 + review」的写法（如
    # `| **B_CONTRACT_LEAK** | **block** | **…** | review |`）。前两条抓不到它，
    # 于是 review 判的码被当成 script 判、要求代码里有判定点（B4 复验发现的解析漏洞）。
    review_by |= set(re.findall(
        r"\|\s*\*\*`?([BWDIE]_[A-Z_]+)`?\*\*\s*\|[^|]*\|[^|]*\|\s*review\s*\|", t))
    script_by = spec_codes - review_by
    missing = sorted(c for c in script_by if c not in implemented)
    extra = sorted(c for c in implemented if c not in spec_codes)
    # 规格附节写明「不建判定点」的码，不算缺口
    exempt = set()
    if "## 附：不在代码里建判定点的码" in t:
        tail = t.split("## 附：不在代码里建判定点的码", 1)[1]
        exempt = set(re.findall(r"(B_[A-Z_]+|W_[A-Z_]+|I_[A-Z_]+|D_[A-Z_]+|E_[A-Z_]+)", tail))
    must_have = [c for c in missing if not c.startswith("E_") and c not in exempt]
    add("spec", "规格码表 vs 实现点", not must_have,
        f"规格 {len(spec_codes)} / 标 script {len(script_by)} / 标 review {len(review_by)} / "
        f"有判定 {len(implemented)} / 规格声明不建 {len(exempt)} / "
        f"**真缺 {len(must_have)}**：{must_have[:6]}")
    # 代码多出来的码：规格没写、但代码里有判定点。新码先落代码、后补规格是常态，
    # 所以不判「必须为 0」；但这张清单必须是干净的码名（前缀合法 + 在实现集里），
    # 否则说明抓码的正则把什么脏东西当码了——那比多几个码危险。
    bad_extra = [c for c in extra if not re.fullmatch(r"(B|W|I|D|E)_[A-Z_]+", c)]
    add("spec", "代码多出的码", not bad_extra,
        f"{len(extra)} 个未写进规格（仅记账）：{extra[:6]}；非法码名 {len(bad_extra)}")

    # 规格里的命令 vs --help：规格点名的命令，实现里必须都有（子集断言）。
    # 规格点名两处：`novelctl ...` 反引号示例，以及命令表 `| init | ... |` 这类行首列。
    p = subprocess.run([sys.executable, CTL, "--help"], capture_output=True, text=True)
    m = re.search(r"\{([a-z,]+)\}", p.stdout)
    cmds = set(m.group(1).split(",")) if m else set()
    known_cmds = cmds | {"init", "view", "check", "archive", "export", "rebuild",
                         "complete", "migrate", "selftest", "chapter", "volume",
                         "diff", "review", "style", "context", "facts", "impact",
                         "rename", "set", "doctor"}
    spec_cmds = set()
    for snip in re.findall(r"`novelctl[^`]*`", t):
        spec_cmds |= {w for w in re.findall(r"[a-z]+", snip) if w in known_cmds}
    spec_cmds |= {row for row in re.findall(r"^\|\s*([a-z]+)\s*\|", t, re.M)
                  if row in known_cmds}
    missing_cmds = sorted(spec_cmds - cmds)
    add("spec", "规格命令 vs 实现", bool(cmds) and not missing_cmds,
        f"实现 {len(cmds)} 个；规格点名 {len(spec_cmds)} 个；缺 {len(missing_cmds)}：{missing_cmds[:5]}")


# ---------- 6 SKILL 约束可执行性 ----------
def m_skill():
    sk = os.path.join(ROOT, "SKILL.md")
    if not os.path.exists(sk):
        add("skill", "SKILL 文件", False, "找不到")
        return
    t = open(sk, encoding="utf-8").read()
    cons = re.findall(r"^(\d+)\. \*\*(.+?)\*\*", t, re.M)
    add("skill", "约束条数", bool(cons), f"{len(cons)} 条")
    src = "".join(open(f, encoding="utf-8").read() for f in SRC)
    # 约束里点名的码/命令，代码里必须存在
    broken = []
    for num, body in cons:
        for code in re.findall(r"`([BWDIE]_[A-Z_]+)`", body):
            if f'"{code}"' not in src:
                broken.append(f"{num}:{code}")
        for cmd in re.findall(r"`novelctl [^`]*?([a-z]+)", body):
            if f'"{cmd}"' not in src and cmd not in ("novelctl",):
                pass
    add("skill", "约束引用的码存在", not broken, f"失效引用 {len(broken)}：{broken[:5]}")


# ---------- 7 错误信息质量 ----------
def m_errmsg():
    src = open(SRC[0], encoding="utf-8").read()
    # 抓所有 emit 的第三参数（人读的那句）
    msgs = re.findall(r'f?"([^"]{8,})"\s*,\s*EXIT_', src)
    # 判据：报错里有没有「能照着做的东西」——参数、示例、现有可选值、从X开始
    hint_words = ("改", "补", "请", "→", "先", "跑", "加", "删", "查", "用",
                  "要", "不能", "例如", "现有", "从", "--", "：")
    no_hint = [m for m in msgs if m.startswith("✗") and not any(w in m for w in hint_words)]
    add("errmsg", "错误信息带动作", not no_hint,
        f"{len(no_hint)}/{len(msgs)} 条只说不做什么：{no_hint[:3]}")


# ---------- 8 参数 fuzz ----------
CODE_RE = re.compile(r"\b[BWDIE]_[A-Z_]+\b")


def m_fuzz():
    """非法参数：不崩，而且每条都要「按预期报错」（P1-11）。

    期望三种：
      "err"   退出码非 0（argparse 级用法错误 / 没字段可断言的）
      "E_XXX" 退出码非 0 且 --json 的 payload.error 就是它（报对码，不是「随便报个错」）
      "ok"    这条本来就该成功（空库 facts --merge 是合法操作）
    """
    T = tempfile.mkdtemp()
    os.makedirs(os.path.join(T, "novels"))
    try:
        run(["init", "--title", "f"], root=T, book="f")
        cases = [
            (["check"], "check缺章号", "E_SCHEMA_MISSING"),
            (["check", "--chapter", "abc"], "章号非数字", "err"),
            (["archive"], "archive缺章号", "err"),
            (["context", "--chapter", "0"], "context章号0", "E_SCHEMA_RANGE"),
            (["review", "--chapter", "0"], "review章号0", "E_NOT_FOUND"),
            (["export", "--format", "pdf"], "export非法格式", "err"),
            (["facts", "--merge"], "merge空库", "ok"),
            (["impact", "--id", "NOPE-999"], "impact不存在实体", "E_NOT_FOUND"),
        ]
        crash, missed = [], []
        for args, label, want in cases:
            try:
                c, o = run(["--json"] + args, root=T, book="f")
            except subprocess.TimeoutExpired:
                crash.append(label + ":超时")
                continue
            if "Traceback" in o:
                crash.append(label)
                continue
            try:
                pl = json.loads(o)
            except ValueError:
                pl = None
            if want == "ok":
                if c != 0:
                    missed.append(f"{label}(exit={c})")
            elif want == "err":
                # 「缺参数 / 类型错」停在 argparse：没有 payload 码，只要求非零
                if c == 0:
                    missed.append(f"{label}(exit=0)")
            else:
                got = pl.get("error") if isinstance(pl, dict) else None
                if c == 0 or got != want:
                    missed.append(f"{label}(exit={c},error={got},期望 {want})")
        add("fuzz", "非法参数不崩", not crash and not missed,
            f"{len(crash)} 崩 / {len(missed)} 未按预期报错：{(crash + missed)[:3]}")
    finally:
        shutil.rmtree(T, ignore_errors=True)


# ---------- 9 深坏数据 ----------
def m_baddata():
    """坏数据：不崩，且「要么非零、要么输出里有码」——不能静默当没事发生。"""
    T = tempfile.mkdtemp()
    os.makedirs(os.path.join(T, "novels"))
    try:
        run(["init", "--title", "b"], root=T, book="b")
        B = os.path.join(T, "novels", "b")
        cases = [
            ("chapters/.manifest.json", "{bad"),
            ("bible/index.json", "[]"),
            ("facts/foreshadow.json", '{"items": [{"id": 1}]}'),
            ("facts/canon.json", '{"items": "notalist"}'),
            ("outline/chapters.json", '{"not": "list"}'),
        ]
        crash, silent = [], []
        for rel, content in cases:
            dst = os.path.join(B, rel)
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            open(dst, "w", encoding="utf-8").write(content)
            for cmd in (["doctor"], ["view"], ["check", "--all"]):
                try:
                    c, o = run(["--json"] + cmd, root=T, book="b")
                except subprocess.TimeoutExpired:
                    crash.append(f"{rel}>{cmd[0]}:超时")
                    continue
                if "Traceback" in o:
                    crash.append(f"{rel}>{cmd[0]}")
                elif c == 0 and not CODE_RE.search(o):
                    # 坏数据上还退 0 且一个码都不报 = 当没看见，比崩更坏
                    silent.append(f"{rel}>{cmd[0]}(exit=0,无码)")
        add("baddata", "坏数据不崩", not crash and not silent,
            f"{len(crash)} 处崩 / {len(silent)} 处静默：{(crash + silent)[:3]}")
    finally:
        shutil.rmtree(T, ignore_errors=True)


# ---------- 10 并发 ----------
def m_concurrent():
    T = tempfile.mkdtemp()
    os.makedirs(os.path.join(T, "novels"))
    try:
        run(["init", "--title", "c"], root=T, book="c")
        B = os.path.join(T, "novels", "c")
        # 同上：不先过闸门，两个进程都停在 g0 上，「并发抢写锁」这条路径根本没跑
        seed_min(B)
        pass_gates(T, "c")
        open(os.path.join(B, "chapters", "CN-001.md"), "w", encoding="utf-8").write(
            "# 第一章\n\n" + "字" * 2600)
        procs = []
        for _ in range(2):
            procs.append(subprocess.Popen(
                [sys.executable, CTL, "--root", T, "--book", "c",
                 "archive", "--chapter", "1"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        outs = [pr.communicate(timeout=90) for pr in procs]
        crash = [o for o in outs if "Traceback" in (o[0] + o[1])]
        codes = [p.returncode for p in procs]
        # 一个成功一个被锁挡住是对的；两个都崩才叫问题
        add("concurrent", "并发归档不崩", not crash,
            f"{len(crash)} 个崩；退出码 {codes}")
        # 残留检查
        st = os.path.join(B, ".staging")
        leftover = os.listdir(st) if os.path.isdir(st) else []
        add("concurrent", "staging 无残留", not leftover, f"{len(leftover)} 个残留")
    finally:
        shutil.rmtree(T, ignore_errors=True)


# ---------- 11 规模 ----------
def m_scale():
    T = tempfile.mkdtemp()
    os.makedirs(os.path.join(T, "novels"))
    try:
        run(["init", "--title", "s"], root=T, book="s")
        B = os.path.join(T, "novels", "s")
        for n in range(1, 101):
            open(os.path.join(B, "chapters", f"CN-{n:03d}.md"), "w", encoding="utf-8").write(
                f"# 第{n}章\n\n" + "字" * 2600)
        m = json.load(open(os.path.join(B, "chapters", ".manifest.json"), encoding="utf-8"))
        for n in range(1, 101):
            m["chapters"].append({"chapter": n, "volume_no": 1, "display_index": n,
                                  "status": "ok", "void": False,
                                  "chapter_file": {"words": 2600, "sha256": "x" * 64},
                                  "summary": {}})
        json.dump(m, open(os.path.join(B, "chapters", ".manifest.json"), "w",
                          encoding="utf-8"), ensure_ascii=False)
        import time
        t0 = time.time()
        c, o = run(["doctor"], root=T, book="s", timeout=120)
        dt = time.time() - t0
        add("scale", "100章 doctor 耗时", dt < 20, f"{dt:.1f}s（阈值 20s）")
        t0 = time.time()
        c, o = run(["check", "--all"], root=T, book="s", timeout=120)
        dt2 = time.time() - t0
        add("scale", "100章 check 耗时", dt2 < 60, f"{dt2:.1f}s（阈值 60s）")
    finally:
        shutil.rmtree(T, ignore_errors=True)


def m_gates():
    """B1 新行为：void 章不卡 g3（P0-1）、但整批全 void 也不许空过（B1 尾巴）。

    直接写 manifest 造两章（1 ok / 2 void），走真命令 `set --gate g3 --confirm` 判：
    单 void → exit 0 且 payload.void_skipped==[2]；把 1 也作废 → exit 2（没有可验收的章）。
    不走 archive：归档路径另有 dynamic 用例；这里要测的是 g3 判据本身。
    """
    T = tempfile.mkdtemp()
    os.makedirs(os.path.join(T, "novels"))
    try:
        run(["init", "--title", "闸"], root=T, book="g")
        B = os.path.join(T, "novels", "g")
        seed_min(B)
        pass_gates(T, "g")
        mp = os.path.join(B, "chapters", ".manifest.json")
        m = json.load(open(mp, encoding="utf-8"))
        ok_rev = {"rounds": 1, "passed": True, "conclusion": "pass",
                  "concluded_at": "2026-01-01T00:00:00+08:00", "degraded": False,
                  "disputed": False, "note": "审计用", "legacy": False}
        m["chapters"] = [
            {"chapter": 1, "volume_no": 1, "display_index": 1, "status": "ok", "void": False,
             "version": 1, "title_snapshot": "第1章", "summary": {}, "facts": {},
             "chapter_file": {"words": 2600, "sha256": "x" * 64}, "review": ok_rev},
            {"chapter": 2, "volume_no": 1, "display_index": None, "status": "void", "void": True,
             "version": 1, "title_snapshot": "第2章", "summary": {}, "facts": {},
             "chapter_file": {"words": 0, "sha256": ""}, "review": {}},
        ]
        m.setdefault("meta", {})["last_live_chapter"] = 2
        json.dump(m, open(mp, "w", encoding="utf-8"), ensure_ascii=False)
        c, o = run(["--json", "set", "--gate", "g3", "--confirm"], root=T, book="g")
        try:
            pl = json.loads(o)
        except ValueError:
            pl = {}
        one_void_ok = c == 0 and pl.get("void_skipped") == [2]
        # 反向：第 1 章也作废 → 区间内没有可验收的章，不得拿空集换一张「验收通过」
        run(["set", "--chapter", "1", "--status", "void"], root=T, book="g")
        run(["set", "--gate", "g3", "--reset"], root=T, book="g")
        c2, _o2 = run(["set", "--gate", "g3", "--confirm"], root=T, book="g")
        add("dynamic", "void 章 g3 可确认", one_void_ok and c2 == 2,
            f"单 void exit={c} void_skipped={pl.get('void_skipped')}；全 void exit={c2}")
    finally:
        shutil.rmtree(T, ignore_errors=True)


def code_sha():
    """代码指纹：scripts/novelctl.py + lib/*.py（排序）拼接后的 SHA256 前 12 位。

    有了它，「第 N 轮审计的是哪一版代码」才查得回来——旧日志只有 round 号，
    代码改过几轮之后，光看「第 120 轮 0 未过」根本不知道当时跑的是什么。
    """
    h = hashlib.sha256()
    files = [os.path.join(ROOT, "scripts", "novelctl.py")] + sorted(
        glob.glob(os.path.join(ROOT, "lib", "*.py")))
    for f in files:
        h.update(open(f, "rb").read())
    return h.hexdigest()[:12]


def env_info():
    """最小环境信息：出问题时先要能排除「你这台机器的 Python / 系统不一样」。"""
    return f"python {platform.python_version()} / {platform.system()} {platform.machine()}"


AUDIT_LOG = os.path.join(WS, ".workbuddy", "audit-log.v2.jsonl")


def audit_log_rows():
    """读 audit-log v2 现有行（坏行当空对象，不让一行烂数据拖死整个检查）。"""
    rows = []
    if os.path.exists(AUDIT_LOG):
        for ln in open(AUDIT_LOG, encoding="utf-8"):
            if ln.strip():
                try:
                    rows.append(json.loads(ln))
                except ValueError:
                    rows.append({})
    return rows


def new_record(round_no, rows):
    """构造本轮的 audit-log 记录（total/failed 先占位，等所有审计项跑完再填）。

    每行：ts / round / seq / code_sha / total / failed / failed_items / env。
    seq 从 1 开始、等于行序：旧 v1 里 round 号是乱序的（第 230 轮排在 122 后面），
    拿 round 当序号根本查不出「中间漏没漏」。
    """
    return {"ts": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
            "round": round_no, "seq": len(rows) + 1, "code_sha": code_sha(),
            "total": 0, "failed": 0, "failed_items": [], "env": env_info()}


def write_record(rec):
    os.makedirs(os.path.dirname(AUDIT_LOG), exist_ok=True)
    with open(AUDIT_LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def m_logcheck(rec, rows):
    """audit-log v2 自洽（P1-16 新增）：seq 从 1 连续、本轮 seq 接得上、code_sha 是这版代码。

    在写盘之前对「即将落盘的那条」做断言（所以 total/failed 能如实含本项）。
    验的是机制：seq 接得上、指纹算的是当前代码、字段齐。
    """
    seqs = [r.get("seq") for r in rows]
    contiguous = seqs == list(range(1, len(rows) + 1))
    need = ("ts", "round", "seq", "code_sha", "total", "failed", "failed_items", "env")
    miss = [k for k in need if k not in rec]
    cur = code_sha()
    ok = (contiguous and rec.get("seq") == len(rows) + 1
          and rec.get("code_sha") == cur and not miss)
    add("diff", "audit-log v2 自洽", ok,
        f"已有 {len(rows)} 行 seq连续={contiguous} 本轮 seq={rec.get('seq')} "
        f"sha={str(rec.get('code_sha'))[:12]}=={cur[:12]} 缺键{miss}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--round", type=int, default=1)
    a = ap.parse_args()
    # 每块独立兜底（P1-16）：一个 m_* 崩了只记一条 [crash] 失败项，别的块照跑。
    # 之前一处异常直接 Traceback 退出，整轮什么都没落盘，也看不出别的块好坏。
    blocks = (m_static, m_dynamic, m_diff, m_cross, m_spec, m_skill, m_errmsg,
              m_fuzz, m_baddata, m_concurrent, m_scale, m_gates)
    for fn in blocks:
        try:
            fn()
        except Exception as e:      # 审计器自己要扛得住被审代码的任意状态
            add("crash", fn.__name__, False, f"{type(e).__name__}: {e}"[:120])
    # 日志自洽项在写盘之前对「即将写的那条」断言：这样 total/failed 能如实含它自己
    rows = audit_log_rows()
    rec = new_record(a.round, rows)
    try:
        m_logcheck(rec, rows)
    except Exception as e:
        add("crash", "m_logcheck", False, f"{type(e).__name__}: {e}"[:120])
    bad = [f for f in findings if not f["ok"]]
    rec["total"] = len(findings)
    rec["failed"] = len(bad)
    rec["failed_items"] = [{"m": f["method"], "i": f["item"], "d": f["detail"]} for f in bad]
    write_record(rec)
    print(f"=== 第 {a.round} 轮：{len(findings)} 项，未过 {len(bad)} ===")
    for f in findings:
        mark = "✓" if f["ok"] else "✗"
        print(f"  {mark} [{f['method']:<7}] {f['item']:<22} {f['detail'][:54]}")
    if bad:
        print(f"\n未过项：")
        for f in bad:
            print(f"  · [{f['method']}] {f['item']}：{f['detail'][:80]}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
