"""并发锁压测：8 进程 × 40 轮，锁内在计数器上做读-改-写。

期望：最终计数 == 8*40。少于该值即说明互斥失效（丢更新）。
用法：python tools/stress_lock.py [--workers 8] [--rounds 40] [--vault <dir>]
"""
from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import pathlib
import sys
import time

HERE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))


def worker(args):
    vault, idx, rounds = args
    os.environ["KB_VAULT"] = vault
    os.environ.setdefault("KB_GIT_DIR", vault.rstrip("/\\") + ".git")   # 压测不用 git，但要过防呆
    os.environ.setdefault("KB_GIT_DIR", vault.rstrip("/\\") + ".git")   # 压测不用 git，但要过防呆
    from kb_core import config, engine, lock

    c = config.build(engine.TOOL_DIR)
    config.configure(c)
    engine.configure(c)

    path = pathlib.Path(vault) / "_state" / "locks" / "stress.json"
    counter = pathlib.Path(vault) / "_state" / "stress-counter.txt"
    holder = f"w{idx}#pid{os.getpid()}.{os.urandom(3).hex()}"
    ok = 0
    for _ in range(rounds):
        for _try in range(5000):
            try:
                lock.acquire(path, holder, minutes=1, allow_reentrant=False)
                break
            except lock.LockHeld:
                time.sleep(0.002)
        else:
            continue
        try:
            n = int(counter.read_text(encoding="utf-8").strip() or 0) if counter.exists() else 0
            n += 1
            counter.write_text(str(n), encoding="utf-8")
            ok += 1
        finally:
            lock.release(path, holder)
    return ok


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--rounds", type=int, default=40)
    ap.add_argument("--vault", default="")
    a = ap.parse_args()

    vault = pathlib.Path(a.vault or (HERE / ".stress-vault")).resolve()
    (vault / "_state" / "locks").mkdir(parents=True, exist_ok=True)
    counter = vault / "_state" / "stress-counter.txt"
    if counter.exists():
        counter.unlink()

    with mp.Pool(a.workers) as pool:
        got = pool.map(worker, [(str(vault), i, a.rounds) for i in range(a.workers)])

    final = int(counter.read_text(encoding="utf-8").strip() or 0) if counter.exists() else 0
    expect = a.workers * a.rounds
    acquired = sum(got)
    print(f"进程取锁成功次数合计 {acquired}")
    print(f"计数 {final} / 期望 {expect}")
    if final != acquired:
        # 这才是互斥失效：拿锁次数 != 计数增量
        print(f"FAIL 互斥失效：拿锁 {acquired} 次但计数只涨 {final}")
        return 1
    if acquired != expect:
        print(f"FAIL 有 {expect - acquired} 轮没拿到锁（争用超时，不是丢更新）")
        return 1
    print("PASS 无丢更新")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
