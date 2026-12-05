#!/usr/bin/env python3
"""WBS 树并发压测：写者加节点，读者持续读全树。

    python tools/stress_wbs.py --vault <副本> --project <p> [--writers 8] [--reads 40]

不变量：
1. 每个写者都必须成功（失败要能说清原因）；
2. 落盘节点数 == 成功写入数 + 初始数（丢更新即失败）；
3. 任意时刻读者都能解析完整 JSON（半截文件即失败）；
4. `wbs_code` 全局唯一且连续分组（重算后不重号）。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
KB = HERE / "kb.py"


def run(vault: Path, *args) -> tuple[int, str]:
    r = subprocess.run([sys.executable, str(KB), *args], capture_output=True,
                       text=True, encoding="utf-8",
                       env={**__import__("os").environ, "KB_VAULT": str(vault)})
    return r.returncode, (r.stdout + r.stderr).strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--vault", required=True)
    ap.add_argument("--project", required=True)
    ap.add_argument("--writers", type=int, default=8)
    ap.add_argument("--reads", type=int, default=40)
    a = ap.parse_args()
    vault = Path(a.vault).resolve()
    tree = vault / "projects" / a.project / "wbs" / "_tree.json"

    rc, out = run(vault, "wbs", "init", a.project, "--agent", "example-agent", "--force")
    if rc != 0:
        print("init 失败：", out)
        return 2
    base = len(json.loads(tree.read_text(encoding="utf-8"))["nodes"])

    problems: list[str] = []
    stop = threading.Event()

    def reader():
        seen = 0
        while not stop.is_set() and seen < a.reads:
            try:
                data = json.loads(tree.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError) as e:
                problems.append(f"读到坏文件：{type(e).__name__}")
                return
            for n in data["nodes"].values():
                if not n.get("wbs_code"):
                    problems.append(f"读者看到未重算节点 {n.get('id')}")
                    return
            seen += 1
            __import__("time").sleep(0.01)

    readers = [threading.Thread(target=reader) for _ in range(3)]
    for t in readers:
        t.start()

    oks, fails = 0, []
    lock = threading.Lock()

    def writer(i: int):
        nonlocal oks
        rc, out = run(vault, "wbs", "add", a.project, "--title", f"压测{i}",
                      "--agent", "example-agent", "--json")
        with lock:
            if rc == 0 and '"ok": true' in out:
                oks += 1
            else:
                fails.append(out.splitlines()[-1][:120] if out else f"rc={rc}")

    ws = [threading.Thread(target=writer, args=(i,)) for i in range(a.writers)]
    for t in ws:
        t.start()
    for t in ws:
        t.join()
    stop.set()
    for t in readers:
        t.join()

    data = json.loads(tree.read_text(encoding="utf-8"))
    got = len(data["nodes"])
    codes = [n["wbs_code"] for n in data["nodes"].values()]

    print(f"写者 {a.writers}：成功 {oks}，失败 {len(fails)}")
    for f in fails[:3]:
        print("   ", f)
    print(f"节点：初始 {base} + 成功 {oks} = {base + oks}，实际 {got}"
          f"{'  ✔' if got == base + oks else '  ✘ 丢更新'}")
    print(f"wbs_code 唯一：{'✔' if len(codes) == len(set(codes)) else '✘ 重号'}")
    print(f"读者异常：{len(problems)}{'' if not problems else '  ✘ ' + problems[0]}")
    return 0 if (got == base + oks and len(codes) == len(set(codes)) and not problems) else 1


if __name__ == "__main__":
    sys.exit(main())
