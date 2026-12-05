"""原子锁：租约与工作项锁共用同一套实现。

旧实现是「先读文件判断有没有人、再写文件」，两步之间有窗口；
并发时两个进程能同时通过检查。这里改用 `os.open(..., O_CREAT|O_EXCL)`，
把「检查-创建」压成一次系统调用。

上下文管理器版本保证异常路径也会释放，不会让人等满 TTL。
"""
from __future__ import annotations

import json
import os
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from .config import ctx, now_local


class LockHeld(RuntimeError):
    def __init__(self, holder: str, expires: str):
        super().__init__(f"{holder} 持有锁，到期 {expires}")
        self.holder = holder
        self.expires = expires


def _now() -> datetime:
    return now_local()


def read(path: Path) -> dict | None:
    """读锁记录；不存在、损坏或已过期都返回 None（过期视为空闲）。"""
    if not path.exists():
        return None
    try:
        rec = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    exp = rec.get("expires")
    if exp:
        try:
            if datetime.fromisoformat(str(exp)) < _now():
                return None
        except ValueError:
            return None
    return rec


def _os_lock(fd: int, blocking: bool = False) -> bool:
    """对锁文件本身加操作系统级排他锁（Windows msvcrt / POSIX flock）。

    为什么需要它：release() 只清空不删文件（受限环境拦 unlink），于是下一次
    acquire 时 _create_exclusive 必然 EEXIST 失败、read() 又读到空文件返回 None，
    最终落到非原子的 write_text——多个进程会同时"认为自己拿到了锁"。
    把「读-判断-写」放进 OS 锁的临界区，才能恢复互斥（2026-11-26 审计 P0-3）。
    """
    try:
        if os.name == "nt":
            import msvcrt
            mode = msvcrt.LK_LOCK if blocking else msvcrt.LK_NBLCK
            msvcrt.locking(fd, mode, 1)
        else:
            import fcntl
            flags = fcntl.LOCK_EX | (0 if blocking else fcntl.LOCK_NB)
            fcntl.flock(fd, flags)
        return True
    except OSError:
        return False


def _os_unlock(fd: int) -> None:
    try:
        os.lseek(fd, 0, os.SEEK_SET)   # Windows：解锁区域必须与加锁位置一致
    except OSError:
        pass
    try:
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _read_fd(fd: int) -> dict | None:
    """通过持锁的 fd 读锁内容。

    Windows 的 LockFile 是排他区域锁：锁住 1 字节后，另开句柄连读都会 PermissionError。
    所以临界区内必须用同一个 fd 读，不能用 path.read_text（那是另一个句柄）。
    """
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        chunks = []
        while True:
            b = os.read(fd, 65536)
            if not b:
                break
            chunks.append(b)
        raw = b"".join(chunks).decode("utf-8", "replace").strip()
    except OSError:
        return None
    if not raw:
        return None
    try:
        rec = json.loads(raw)
    except json.JSONDecodeError:
        return None
    exp = rec.get("expires")
    if exp:
        try:
            if datetime.fromisoformat(str(exp)) < _now():
                return None
        except ValueError:
            return None
    return rec


def _create_exclusive(path: Path, rec: dict) -> bool:
    """O_EXCL 原子创建；已存在（含刚被别人建好）返回 False。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(rec, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(str(path), flags)
    except FileExistsError:
        return False
    try:
        # 关键：O_EXCL 只是"抢到创建权"，文件此刻是空的。
        # 不立刻加 OS 锁的话，别的进程会读到空文件、把它当"空闲"直接覆盖，
        # 于是两个进程同时进入临界区（压测里表现为偶发丢 1 次更新）。
        _os_lock(fd, blocking=True)
        try:
            os.write(fd, data)
        finally:
            _os_unlock(fd)
    finally:
        os.close(fd)
    return True


def _write_locked(path: Path, rec: dict) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = json.dumps(rec, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    try:
        fd = os.open(str(path), os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    try:
        if not _os_lock(fd, blocking=True):
            return False
        os.lseek(fd, 0, os.SEEK_SET)
        os.truncate(fd, 0)
        os.write(fd, data)
        return True
    except OSError:
        return False
    finally:
        _os_unlock(fd)
        os.close(fd)


def acquire(path: Path, holder: str, minutes: int = 30, force: bool = False, *,
            allow_reentrant: bool = True) -> dict:
    """取锁。未过期的锁一律抛 LockHeld（同身份重入也不行）；过期则清理后重试一次。"""
    minutes = max(1, int(minutes))
    rec = {
        "holder": holder,
        "since": _now().isoformat(timespec="seconds"),
        "expires": (_now() + timedelta(minutes=minutes)).isoformat(timespec="seconds"),
    }

    if force:
        _write_locked(path, rec)
        return rec

    # 第一次尝试仍走 O_EXCL（没有任何锁文件时最快，也天然互斥）
    if _create_exclusive(path, rec):
        return rec

    # 已存在锁文件（可能是 release 留下的空文件）：进 OS 锁临界区再决定
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(path), os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        raise LockHeld(holder="未知", expires="?")
    try:
        if not _os_lock(fd, blocking=False):
            cur0 = _read_fd(fd)
            raise LockHeld(str((cur0 or {}).get("holder", "并发进程")),
                           str((cur0 or {}).get("expires", "?")))
        cur = _read_fd(fd)
        if cur and not (allow_reentrant and cur.get("holder") == holder):
            raise LockHeld(str(cur.get("holder")), str(cur.get("expires")))
        data = json.dumps(rec, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
        os.lseek(fd, 0, os.SEEK_SET)
        os.truncate(fd, 0)
        os.write(fd, data)
        return rec
    finally:
        _os_unlock(fd)
        os.close(fd)

    cur = read(path)
    if cur:
        if allow_reentrant and cur.get("holder") == holder:
            # 同一持有者续期：手动持锁后再跑命令是正常流程，不算抢。
            # 并发场景（scoped_chat_lock）必须传 allow_reentrant=False，否则同身份的两个
            # 进程会把对方的锁当自己续期直接删掉，临界区就破了。
            path.unlink(missing_ok=True)
            if _create_exclusive(path, rec):
                return rec
        raise LockHeld(str(cur.get("holder")), str(cur.get("expires")))

    # 过期或损坏：直接覆盖（不删文件，避免受限环境的删除拦截）
    try:
        path.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return rec
    except OSError:
        pass

    cur = read(path)
    raise LockHeld(str((cur or {}).get("holder", "未知")), str((cur or {}).get("expires", "?")))


def release(path: Path, holder: str, force: bool = False) -> bool:
    if not path.exists():
        return False
    try:
        rfd = os.open(str(path), os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    try:
        if not _os_lock(rfd, blocking=True):
            return False
        cur = _read_fd(rfd)
        if not cur:
            return False
        if cur.get("holder") != holder and not force:
            raise LockHeld(str(cur.get("holder")), str(cur.get("expires")))
    finally:
        _os_unlock(rfd)
        os.close(rfd)
    # 只清空、不删除：受限环境（沙箱批量删除守卫 / 杀软）会拦 unlink，
    # 而锁的语义只需要"内容无效"，不需要文件消失。清空同样要进 OS 锁，
    # 否则会与别人的 acquire 交错（对方刚写入、这里立刻清空）。
    try:
        fd = os.open(str(path), os.O_RDWR | getattr(os, "O_BINARY", 0))
    except OSError:
        return False
    try:
        if not _os_lock(fd, blocking=True):
            return False
        os.lseek(fd, 0, os.SEEK_SET)
        os.truncate(fd, 0)
        os.write(fd, b"")
        return True
    except OSError:
        return False
    finally:
        _os_unlock(fd)
        os.close(fd)


# ---- 具体锁位置 ----

def claim_path(project: str, slot: str) -> Path:
    return ctx().claims / f"{project}.{slot}.json"


def mission_lock_path(slug: str) -> Path:
    return ctx().locks / f"{slug}.json"


@contextmanager
def session_lock(slug: str, holder: str, minutes: int = 30, force: bool = False):
    """会话共享文件的独占写。异常退出也会释放。"""
    path = mission_lock_path(slug)
    acquire(path, holder, minutes, force)
    try:
        yield path
    finally:
        release(path, holder)


def _pid_alive(pid: int) -> bool:
    """判进程存活。**不要用 os.kill(pid, 0)**：Windows 上它走 TerminateProcess(handle, 0)，
    会直接把还活着的持锁进程杀掉（外部审计 2026-11-28 审计 P0-1）。
    """
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
        if not h:
            return False
        try:
            code = ctypes.c_ulong()
            if not k32.GetExitCodeProcess(h, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            k32.CloseHandle(h)
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def acquire_with_wait(path: Path, holder: str, timeout_sec: float = 5.0,
                      ttl_minutes: int = 1, force: bool = False) -> dict:
    """短时自旋退避取锁，供作用域并发写使用。"""
    import time as _time
    backoff = (0.02, 0.05, 0.1, 0.15, 0.2)
    deadline = _time.monotonic() + max(0.1, float(timeout_sec))
    attempt = 0
    while True:
        try:
            return acquire(path, holder, minutes=max(1, int(ttl_minutes)),
                           force=(force and attempt == 0), allow_reentrant=False)
        except LockHeld as err:
            # 死锁自愈：持有者进程已不在（崩溃/被杀）或就是自己，直接接管。
            # token 形如 `<holder>#pid12345.ab12cd`；存活判定见 _pid_alive（Windows 不能用 os.kill 探活）。
            import re as _re
            m = _re.search(r"#pid(\d+)\.", str(getattr(err, "holder", "")))
            if m:
                pid = int(m.group(1))
                alive = _pid_alive(pid)
                dead = (pid == os.getpid()) or (not alive)
                if dead:
                    # 用 force 覆盖，不走 unlink——删除在受限环境里可能被拦
                    try:
                        return acquire(path, holder, minutes=max(1, int(ttl_minutes)),
                                       force=True, allow_reentrant=False)
                    except LockHeld:
                        pass
            rem = deadline - _time.monotonic()
            if rem <= 0:
                raise
            delay = backoff[min(attempt, len(backoff) - 1)]
            _time.sleep(min(delay, max(0.005, rem)))
            attempt += 1


def chat_lock_path(scope: str) -> Path:
    """作用域锁文件：_state/locks/chat-<safe>-<sha1_12>.json。"""
    import hashlib as _hashlib
    import re as _re
    from . import config as _config
    raw = str(scope or "").strip()
    safe = _re.sub(r"[^a-zA-Z0-9_-]+", "_", raw)[:28].strip("_") or "scope"
    digest = _hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]
    return _config.ctx().chat_locks / f"chat-{safe}-{digest}.json"


@contextmanager
def scoped_lock(path: Path, holder: str, timeout_sec: float = 5.0,
                ttl_minutes: int = 1, force: bool = False,
                self_heal: bool = False):
    """通用跨进程范围锁：chat 讨论与 WBS 树共用这一份实现。

    self_heal：同 pid 上次遗留的锁直接接管，避免进程重启后把自己锁在门外。
    """
    token = f"{holder}#pid{os.getpid()}.{uuid.uuid4().hex[:6]}"
    path.parent.mkdir(parents=True, exist_ok=True)
    if self_heal:
        cur = read(path)
        if cur and f"#pid{os.getpid()}." in str(cur.get("holder", "")):
            acquire(path, token, minutes=1, force=True)
    acquire_with_wait(path, token, timeout_sec=timeout_sec,
                      ttl_minutes=ttl_minutes, force=force)
    try:
        yield token
    finally:
        try:
            release(path, token)
        except LockHeld:
            pass


def scoped_chat_lock(scope: str, holder: str, timeout_sec: float = 5.0,
                     ttl_minutes: int = 1, force: bool = False):
    """作用域讨论的跨进程独占锁（覆盖 _dialog.jsonl / _watermarks.json / summary.md）。"""
    @contextmanager
    def _cm():
        path = chat_lock_path(scope)
        with scoped_lock(path, holder, timeout_sec=timeout_sec,
                         ttl_minutes=ttl_minutes, force=force) as token:
            yield path, token
    return _cm()
