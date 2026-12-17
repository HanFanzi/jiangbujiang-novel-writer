"""manifest 读写、锁、初始化骨架。"""
import json
import os
import socket
import time

from .util import NovelError, atomic_write_json, now_iso, read_json

SCHEMA_VERSION = 1

EMPTY_MANIFEST_KEYS = {
    "schema_version": SCHEMA_VERSION,
    "book_id": "",
    "updated_at": "",
    "volumes": [],
    "chapters": [],
    "batches": [],
    "gates": {"g0": None, "g1": None, "g2": None, "g3": None},
    "meta": {
        "config_mtime": 0,
        "bible_mtime": 0,
        "outline_mtime": 0,
        "snapshot_at": 20,
        "current_volume": 1,
        "last_live_chapter": 0,
        "last_display_index": 0,
    },
}

DIRS = [
    "bible", "outline", "style", "chapters", "summaries", "facts",
    "facts/delta", "lessons", "metrics", "reviews", "logs", "export",
    "export/分章", "export/分卷", "archives", "archives/cold", ".staging",
]


class StateError(NovelError):
    """manifest 与锁相关错误。"""


RECOVER_HINT = ("  恢复办法（按顺序试）：\n"
                "    1) 从 archives/manifest.force-*.json 复制回来（最完整）\n"
                "    2) 没备份就跑 `init --force` 重建骨架，再 `rebuild` 从正文登记回来\n"
                "    3) 正文文件本身没动过，不会丢")


def manifest_path(book_dir: str) -> str:
    return os.path.join(book_dir, "chapters", ".manifest.json")


def load(book_dir: str) -> dict:
    p = manifest_path(book_dir)
    try:
        m = read_json(p)
    except Exception as e:
        # 写坏了（断电、磁盘满、手工编辑）——给出可操作的恢复路径，不抛裸栈
        bak = []
        ad = os.path.join(book_dir, "archives")
        if os.path.isdir(ad):
            bak = sorted(f for f in os.listdir(ad) if f.startswith("manifest"))
        hint = (f"可用的备份：{', '.join(bak[-3:])}" if bak
                else "archives/ 里没有备份")
        raise StateError(
            "E_MANIFEST_BROKEN",
            f"✗ manifest 读不了（{type(e).__name__}），文件可能写坏了：{p}\n"
            f"  {hint}\n" + RECOVER_HINT,
        )
    if m is None:
        raise StateError(
            "E_NOT_FOUND",
            f"✗ 找不到 manifest（{p}）。这不像一个已初始化的书目录，请先 init",
        )
    # 结构校验：JSON 能解析不等于结构对。少了这层，后面 5 个命令全崩。
    if not isinstance(m, dict):
        raise StateError(
            "E_MANIFEST_BROKEN",
            f"✗ manifest 顶层应是对象（{{...}}），现在是 {type(m).__name__}：{p}\n"
            f"  多半是手改或写入中断。\n" + RECOVER_HINT,
        )
    for key, typ, name in (("chapters", list, "章记录数组"),
                           ("volumes", list, "卷数组"),
                           ("meta", dict, "meta 对象")):
        if key in m and not isinstance(m[key], typ):
            raise StateError(
                "E_MANIFEST_BROKEN",
                f"✗ manifest 的 `{key}` 应是{name}，现在是 {type(m[key]).__name__}：{p}\n"
                + RECOVER_HINT,
            )
    if "chapters" not in m:
        raise StateError(
            "E_MANIFEST_BROKEN",
            f"✗ manifest 缺 `chapters`：{p}\n"
            f"  这本书的章记录全丢了。" + "\n  恢复办法（按顺序试）：\n    1) 从 archives/manifest.force-*.json 复制回来（最完整）\n    2) 没有备份就跑 `init --force` 重建骨架，再 `rebuild` 从正文登记回来\n    3) 正文文件本身没动过，不会丢",
        )

    # gates 结构校验：四个键，值只能是 null 或「含字符串 confirmed_at 的对象」。
    # 少了这层，gates.g1 被手改成字符串时 render 会对字符串取键抛 TypeError，
    # 而 TypeError 不是可读错误——用户只会看到一坨栈。
    gates = m.get("gates")
    if gates is not None:
        if not isinstance(gates, dict):
            raise StateError(
                "E_MANIFEST_BROKEN",
                f"✗ manifest 的 `gates` 应是对象（{{\"g0\": null, ...}}），"
                f"现在是 {type(gates).__name__}：{p}\n"
                f"  四道闸门的确认记录在这里，结构不对就没法判「能不能进下一阶段」。\n"
                + RECOVER_HINT,
            )
        for gk in sorted(gates):
            gv = gates[gk]
            if gv is None:
                continue
            if not isinstance(gv, dict):
                raise StateError(
                    "E_MANIFEST_BROKEN",
                    f"✗ manifest 的 `gates.{gk}` 应是 null 或对象，"
                    f"现在是 {type(gv).__name__}（值 `{str(gv)[:40]}`）：{p}\n"
                    f"  确认记录必须写成 {{\"confirmed_at\": \"...\", \"by\": \"user\"}}。"
                    f"只写一个日期串是最常见的错法。\n" + RECOVER_HINT,
                )
            cat = gv.get("confirmed_at")
            if not isinstance(cat, str) or not cat.strip():
                raise StateError(
                    "E_MANIFEST_BROKEN",
                    f"✗ manifest 的 `gates.{gk}` 缺 `confirmed_at`（应是 ISO 8601 时间串）：{p}\n"
                    f"  没有确认时间就无法判这道闸门过没过。确认动作请走 "
                    f"`set --gate {gk} --confirm`，别手改。\n" + RECOVER_HINT,
                )

    ver = m.get("schema_version", 0)
    if ver > SCHEMA_VERSION:
        raise StateError(
            "E_SCHEMA_TOO_NEW",
            f"✗ 这本书的 schema 版本是 `{ver}`，当前代码只支持到 `{SCHEMA_VERSION}`。请升级脚本",
        )
    return m


def save(book_dir: str, m: dict) -> None:
    """写 manifest。**必须持有写锁**（P0-6c）：没锁就写 = 两个进程互相覆盖。

    这是程序顺序错误（调用方必须先 acquire(..., "write")），宁可当场报错也别静默写坏：
    一次无锁写入丢掉的可能是别人刚确认的闸门/刚归档的一章，事后查不出来。
    """
    if not holds_write_lock(book_dir):
        raise StateError(
            "E_LOCK_REQUIRED",
            f"✗ 写 manifest 前没有持有写锁（pid={os.getpid()}）：{manifest_path(book_dir)}\n"
            f"  这是程序内部顺序错误（调用方应先 acquire(..., \"write\")）。"
            f"请重跑刚才那条命令；若反复出现，把这段报错原文反馈给维护者",
        )
    m["updated_at"] = now_iso()
    atomic_write_json(manifest_path(book_dir), m)


def new_manifest(book_id: str) -> dict:
    import copy
    m = copy.deepcopy(EMPTY_MANIFEST_KEYS)
    m["book_id"] = book_id
    m["updated_at"] = now_iso()
    return m


def ensure_dirs(book_dir: str) -> list:
    created = []
    for d in DIRS:
        p = os.path.join(book_dir, d)
        if not os.path.isdir(p):
            os.makedirs(p, exist_ok=True)
            created.append(d)
    return created


# ---------------- 锁 ----------------
#
# 设计要点：
# 1. 锁文件「内容与存在性一起出现」：同目录写唯一临时文件 → os.link(tmp, 目标) → 删 tmp。
#    link(2) 目标已存在就失败 = 原子抢占；不像 O_CREAT|O_EXCL 那样先出现一个空文件
#    （空窗期内容读不出来，会被 _alive 判成过期再被 reap 清掉，锁就丢了）。
# 2. 读锁一人一文件（.lock.read.<pid>），并发读者互不覆盖。
# 3. 拿到锁后再复核一次反向条件，把跨类型竞争的窗口压到毫秒级。
# 4. 过期锁按 ts 判定，30 分钟自动回收。
# 5. 每把锁带 pid + nonce（随机 8 字节）：release 只删「写着我的 pid 和 nonce」的那把——
#    租约到期后锁可能已被别人拿走，无脑 unlink 会把别人的锁删了。

LOCK_TTL_MIN = 30
# 等锁默认 0：拿不到就立刻 E_LOCKED（不等待）。为什么要改默认——
# 并发写者 N 个时，「等」会让它们依次全成功（都写一遍），复评判据「N 个并发恰好 1 个成功」
# 直接过不了；而且默认 8 秒让「锁」在体感上不像锁。要等就显式给 --lock-timeout N。
DEFAULT_LOCK_TIMEOUT = 0.0
LOCK_TIMEOUT = DEFAULT_LOCK_TIMEOUT  # main() 用全局 --lock-timeout 覆盖它
_LOCK_PREFIX = ".lock."
_LOCKTMP_PREFIX = ".locktmp."       # 正在 link 的临时文件（不是锁）


def _staging(book_dir: str) -> str:
    p = os.path.join(book_dir, ".staging")
    os.makedirs(p, exist_ok=True)
    return p


def _write_lock_path(book_dir: str) -> str:
    return os.path.join(_staging(book_dir), _LOCK_PREFIX + "write")


def _read_lock_path(book_dir: str, pid=None) -> str:
    return os.path.join(_staging(book_dir), f"{_LOCK_PREFIX}read.{pid or os.getpid()}")


def _read_locks(book_dir: str) -> list:
    d = _staging(book_dir)
    out = []
    for f in os.listdir(d):
        if f.startswith(_LOCK_PREFIX + "read."):
            out.append(os.path.join(d, f))
    return out


def _create_exclusive(path: str, payload: dict) -> bool:
    """原子出锁（P0-6a）：写唯一临时文件 → os.link(tmp, path) → 删 tmp。已存在返回 False。

    为什么不用 O_CREAT|O_EXCL：那个是「先建空文件、再写内容」两步。两步之间
    锁文件存在但读不出 payload：`_alive()` 读不到 ts 判它过期，`reap_stale` 顺手清掉，
    另一个进程随即拿到锁——两个进程同时以为自己是唯一持有者。
    link(2) 的语义是「目标名已存在就失败」，把内容与存在性合成一个原子动作。
    """
    d = os.path.dirname(path) or "."
    tmp = os.path.join(d, f"{_LOCKTMP_PREFIX}{os.getpid()}.{os.urandom(6).hex()}")
    try:
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, ensure_ascii=False))
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.link(tmp, path)
            return True
        except FileExistsError:
            return False
    finally:
        # 临时文件只是垫脚石：link 成功与否都要删（目标名已持有同一 inode）
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _entry() -> dict:
    return {"pid": os.getpid(), "nonce": os.urandom(8).hex(),
            "host": socket.gethostname(), "since": now_iso(), "ts": time.time()}


def _alive(path: str) -> bool:
    """锁文件是否仍有效（未过期）。"""
    try:
        data = read_json(path) or {}
    except Exception:
        return False
    return (time.time() - data.get("ts", 0)) / 60 <= LOCK_TTL_MIN


def reap_stale(book_dir: str) -> list:
    """清过期锁（TTL 30 分钟）。读得到 payload 且未过期的一律不动。

    顺带清「写了一半就死掉的」locktmp 临时文件（只清 mtime 超过 10 分钟的——
    刚创建的是另一个进程正在 link，不能碰）。
    """
    removed = []
    d = _staging(book_dir)
    for p in [_write_lock_path(book_dir)] + _read_locks(book_dir):
        if os.path.exists(p) and not _alive(p):
            try:
                os.unlink(p)
                removed.append(p)
            except OSError:
                pass
    try:
        for f in os.listdir(d):
            p = os.path.join(d, f)
            if f.startswith(_LOCKTMP_PREFIX) and (time.time() - os.path.getmtime(p)) > 600:
                try:
                    os.unlink(p)
                    removed.append(p)
                except OSError:
                    pass
    except OSError:
        pass
    return removed


def acquire(book_dir: str, mode: str, blocking: bool = False, timeout=None):
    """抢锁。mode: 'write'（排他）或 'read'（共享）。失败抛 E_LOCKED。

    timeout：最多等几秒；None → 模块级 `LOCK_TIMEOUT`（默认 0，main() 用全局
    `--lock-timeout` 覆盖）。**默认 0 = 不等待**：第一次抢不到就抛 E_LOCKED，
    不进重试循环（deadline = now）。要等锁就 `--lock-timeout 2`（最多等 2 秒）。
    blocking=False 时等同 timeout=0。
    """
    _staging(book_dir)
    wp = _write_lock_path(book_dir)
    wait = LOCK_TIMEOUT if timeout is None else float(timeout)
    if not blocking:
        wait = 0.0
    deadline = time.time() + max(0.0, wait)

    while True:
        reap_stale(book_dir)

        if mode == "write":
            ent = _entry()
            if _create_exclusive(wp, ent):
                # 复核：此刻若有活跃读者，让出写锁重试
                if any(_alive(r) for r in _read_locks(book_dir)):
                    try:
                        os.unlink(wp)
                    except OSError:
                        pass
                else:
                    return {"mode": "write", "path": wp,
                            "pid": ent["pid"], "nonce": ent["nonce"]}
        else:
            rp = _read_lock_path(book_dir)
            if not os.path.exists(wp) or not _alive(wp):
                ent = _entry()
                if _create_exclusive(rp, ent):
                    # 复核：创建后有写者进来则退出
                    if os.path.exists(wp) and _alive(wp):
                        try:
                            os.unlink(rp)
                        except OSError:
                            pass
                    else:
                        return {"mode": "read", "path": rp,
                                "pid": ent["pid"], "nonce": ent["nonce"]}

        if time.time() >= deadline:
            # wait=0（默认）时 deadline 就是「现在」：第一次抢不到立刻走这里，不 sleep。
            age = 0
            for p in [wp] + _read_locks(book_dir):
                if os.path.exists(p) and _alive(p):
                    try:
                        age = int((time.time() - (read_json(p) or {}).get("ts", time.time())) / 60)
                    except Exception:
                        age = 0
                    break
            raise StateError(
                "E_LOCKED",
                f"✗ 这本书正被另一个会话占用（锁持有 {age} 分钟）。"
                f"请等它结束，或确认无进程后删除 `.staging/.lock.*`；"
                f"默认不等待（拿不到锁立刻报错），确实要等就加 `--lock-timeout 2`（最多等 2 秒）",
            )
        time.sleep(0.05)


def release(token) -> bool:
    """释放锁：只有锁文件里的 pid + nonce 都跟 token 对得上才删（P0-6b）。

    租约到期后锁可能已被别人拿走（reap_stale 清掉、另一个进程重建）。这时无脑
    unlink 会删掉别人的锁——两个进程从此都以为自己是唯一持有者。返回 False 表示
    「没删」（调用方一般不关心，但排查和单测要看得出）。
    """
    if not token:
        return False
    p = token.get("path")
    if not p or not os.path.exists(p):
        return False
    try:
        data = read_json(p) or {}
    except Exception:
        return False        # 读不出 payload 的锁文件不归我：不删
    if data.get("pid") != token.get("pid") or data.get("nonce") != token.get("nonce"):
        return False
    try:
        os.unlink(p)
        return True
    except OSError:
        return False


def holds_write_lock(book_dir: str) -> bool:
    """当前进程是否持有这本书的写锁（锁文件里的 pid 是自己）。"""
    try:
        d = read_json(_write_lock_path(book_dir)) or {}
    except Exception:
        return False
    return d.get("pid") == os.getpid()


# ---------------- 日志（append-only jsonl） ----------------

def append_jsonl(book_dir: str, rel_path: str, obj) -> None:
    """向 book_dir/rel_path 追加一行 JSON（append-only，不重写历史行）。

    为什么不用 atomic_write：日志是「发生过什么」的流水，整份重写会把并发写入
    的另一行覆盖掉。append 模式 + fsync 是唯一能保证「已记账的不会丢」的写法。

    写失败一律向上抛，由调用方决定降级方式（通常是「主结果照旧，但降级报错并
    在输出里说明留痕失败」）。这里不吞异常——吞掉等于「放行了但没记账」，比报错更坏。
    """
    path = os.path.join(book_dir, rel_path)
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    line = json.dumps(obj, ensure_ascii=False) + "\n"
    with open(path, "a", encoding="utf-8", newline="\n") as f:
        f.write(line)
        f.flush()
        os.fsync(f.fileno())

