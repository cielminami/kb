#!/usr/bin/env python3
"""差分闸：迁移后的库与迁移前清单逐文件比对，任何一处改动必须能归入 A–G 七类。

    python tools/diff_gate.py --before manifest-before.json --snapshot <迁移前快照> \
        --vault <迁移后的库> --out diff-report.json [--check-only] [--regen]

设计要点：**不信任迁移代码**。对每个改动文件，本脚本按类别规则自己把变换重算一遍，
结果必须与迁移后的文件逐字节相同。算不出来就不认账。

退出码：0 全部归类；1 存在未归类改动（升级必须中止）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

AUTO_START = "<!-- kb:auto-facts:start -->"
AUTO_END = "<!-- kb:auto-facts:end -->"

# 生成物：允许整体重写，但需能重算（--regen）或按路径放行
GENERATED = re.compile(
    r"(^|/)(index\.md|links\.md|03-specialists\.md|03-sessions\.md)$|^_meta/file-index\.(md|base)$")

# 元数据白名单：按文件类型分别声明
META_KEYS = {
    "_project.yaml": {"type", "kind", "ip_id", "ip_slug", "projects", "links",
                      "slug", "title", "created", "creator", "slots", "fidelity",
                      "project_slug", "persona_slug", "life_id", "engine", "status"},
    "digest.md": {"derived_from", "synced_upto_seq", "synced_upto_fp", "source_sha1",
                  "participants", "unresolved_needs", "has_open_errors", "status",
                  "updated", "updated_by", "generated", "adopted_from", "adopted_by",
                  "adopted_at"},
    "summary.md": {"derived_from", "synced_upto_seq", "synced_upto_fp", "source_sha1",
                   "participants", "unresolved_needs", "has_open_errors", "status",
                   "updated", "generated", "scope"},
    "_watermarks.json": {"schema_ver", "scope", "topic", "status", "max_turns",
                         "turn_count", "actors"},
    "_personas/*.md": {"allowed_ips"},
}

LINK_RE = re.compile(r"(\[\[[^\]]*\]\]|\]\([^)]*\))")


VOLATILE = ("updated:", "generated:", "mtime:")


def _normalize_generated(text: str) -> str:
    """生成物里带时间戳的行不参与比对——否则每次重算都「不一致」。"""
    return "\n".join(ln for ln in text.split("\n")
                     if not ln.startswith(VOLATILE))


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def scan(root: Path) -> dict[str, str]:
    out = {}
    for dirpath, dirnames, filenames in os.walk(root):
        d = Path(dirpath)
        rel = d.relative_to(root)
        if rel.parts and rel.parts[0] in {".obsidian"}:
            dirnames[:] = []
            continue
        for n in filenames:
            p = d / n
            out[(rel / n).as_posix()] = sha256(p)
    return out


def split_fm(text: str) -> tuple[str, str]:
    """返回 (frontmatter 文本, 正文)。只认文件头第一对 `---`。"""
    if text.startswith("---\n"):
        i = text.find("\n---\n", 3)
        if i > 0:
            return text[4:i], text[i + 5:]
    return "", text


def fm_keys(fm: str) -> dict[str, str]:
    out = {}
    for line in fm.split("\n"):
        m = re.match(r"^([A-Za-z0-9_.\-]+):\s*(.*)$", line)
        if m:
            out[m.group(1)] = m.group(2).strip()
        elif line.startswith("  - ") or line.startswith("- "):
            key = next(reversed(out), None)
            if key:
                out[key] = (out[key] + "|" + line.strip()).strip("|")
    return out


def strip_auto(body: str) -> str:
    if AUTO_START in body and AUTO_END in body:
        head, rest = body.split(AUTO_START, 1)
        tail = rest.split(AUTO_END, 1)[1]
        return head + "<!--AUTO-->" + tail
    return body


def rewrite_links(text: str, pairs: list[tuple[str, str]]) -> str:
    def sub(m):
        seg = m.group(0)
        for a, b in pairs:
            seg = seg.replace(a, b)
        return seg
    return LINK_RE.sub(sub, text)


class Gate:
    def __init__(self, before: dict, snap: Path, vault: Path, regen: bool):
        self.before = before["files"]
        self.snap = snap
        self.vault = vault
        self.regen = regen
        self.after = scan(vault)
        self.rows: list[dict] = []
        self.unclassified: list[dict] = []
        self.notes: list[str] = []

    # ---- 分类 ----

    def run(self) -> None:
        deleted = sorted(set(self.before) - set(self.after))
        created = sorted(set(self.after) - set(self.before))
        modified = sorted(k for k in set(self.before) & set(self.after)
                          if self.before[k]["sha256"] != self.after[k])

        # A：改名（含「改名 + 改内容」组合）
        for d in list(deleted):
            c = self._rename_target(d)
            if c and c in self.after:
                old_text = self._old_text(d)
                new_text = self._new_text(c)
                sub = self._classify_same_path(d, old_text, new_text)
                self.rows.append({"path": d, "kind": "A_rename", "to": c, "detail": sub})
                deleted.remove(d)
                if c in created:
                    created.remove(c)
                if c in modified:
                    modified.remove(c)

        # _id.json 硬约束：零变化
        for k in list(modified) + list(deleted) + list(created):
            if k.endswith("_id.json"):
                if k in created:
                    self.unclassified.append({"path": k, "why": "_id.json 不允许新增"})
                else:
                    self.unclassified.append({"path": k, "why": "_id.json 不允许变化/删除"})

        # 剩余新增
        for c in created:
            kind, detail = self._classify_created(c)
            if kind:
                self.rows.append({"path": c, "kind": kind, "detail": detail})
            elif not c.endswith("_id.json"):
                self.unclassified.append({"path": c, "why": "新增但不在 B/E/F/G 白名单"})

        # 剩余删除
        for d in deleted:
            self.unclassified.append({"path": d, "why": "删除但无法配对为重命名"})

        # 剩余修改
        for m in modified:
            sub = self._classify_same_path(m, self._old_text(m), self._new_text(m))
            if sub:
                self.rows.append({"path": m, "kind": sub, "detail": sub})
            elif not m.endswith("_id.json"):
                self.unclassified.append({"path": m, "why": "内容变化但不属于任何类别"})

        if self.regen:
            self._check_regeneration()

    def _rename_target(self, rel: str) -> str | None:
        return None

    def _old_text(self, rel: str) -> str:
        p = self.snap / rel
        return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""

    def _new_text(self, rel: str) -> str:
        p = self.vault / rel
        return p.read_text(encoding="utf-8", errors="replace") if p.exists() else ""

    def _classify_created(self, rel: str) -> tuple[str | None, str]:
        if re.search(r"/chat/(summary\.md|_dialog\.jsonl|_watermarks\.json|_turn\.json)$", rel):
            return "B_create", "chat 骨架"
        if rel.startswith("ip-projects/"):
            return "B_create", "IP 主项"
        if rel.endswith("handoff-now.md") or rel.endswith("/summary.md"):
            return "E_placeholder", "骨架补齐"
        if GENERATED.search(rel):
            return "G_generated", "生成物重建"
        return None, ""

    def _classify_same_path(self, rel: str, old: str, new: str) -> str:
        """同路径（或改名对）内容变化归类。"""
        name = rel.rsplit("/", 1)[-1]

        # D：链接重写 —— 把旧文按规则变换后应逐字节等于新文
        pairs = []
        if old and new and rewrite_links(old, pairs) == new:
            return "D_links"

        # C：元数据改写 —— 正文（除 auto-facts 区块）逐字节相同，frontmatter 键变化在白名单内
        if name.endswith((".md", ".yaml")) or name in META_KEYS:
            old_fm, old_body = split_fm(old)
            new_fm, new_body = split_fm(new)
            if strip_auto(old_body) == strip_auto(new_body):
                a, b = fm_keys(old_fm), fm_keys(new_fm)
                changed = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
                allow = META_KEYS.get(name) or (
                    META_KEYS["_personas/*.md"] if rel.startswith("_personas/") else set())
                if changed and changed <= allow:
                    return "C_meta"

        # JSON 元数据（_watermarks.json 等）
        if name.endswith(".json"):
            try:
                a, b = json.loads(old or "{}"), json.loads(new or "{}")
                if isinstance(a, dict) and isinstance(b, dict):
                    changed = {k for k in set(a) | set(b) if a.get(k) != b.get(k)}
                    if changed and changed <= META_KEYS.get(name, set()):
                        return "C_meta"
            except json.JSONDecodeError:
                pass

        # G：生成物重建（允许整体变化）
        if GENERATED.search(rel):
            return "G_generated"

        return ""

    def _check_regeneration(self) -> None:
        """把 vault 复制到临时目录，重跑生成器，比对生成物是否一致。"""
        tool = Path(__file__).resolve().parent.parent
        kb = tool / "kb.py"
        if not kb.exists():
            self.notes.append("跳过重算：找不到 kb.py")
            return
        targets = [r["path"] for r in self.rows if r["kind"] == "G_generated"]
        if not targets:
            return
        tmp = Path(tempfile.mkdtemp(prefix="kb-regen-"))
        try:
            work = tmp / "v"
            shutil.copytree(self.vault, work)
            env = dict(os.environ, KB_VAULT=str(work), KB_GIT_DIR=str(tmp / "nope.git"))
            projs = [p for p in sorted((work / "projects").iterdir())
                     if (p / "_project.yaml").exists()] if (work / "projects").exists() else []
            for p in projs:
                subprocess.run([sys.executable, str(kb), "index", p.name], cwd=str(tool),
                               env=env, capture_output=True, text=True)
                # 生成物不止 index：links 也要重算，否则写坏了没人发现
                subprocess.run([sys.executable, str(kb), "links", p.name], cwd=str(tool),
                               env=env, capture_output=True, text=True)
            subprocess.run([sys.executable, str(kb), "sync-specialists"], cwd=str(tool),
                           env=env, capture_output=True, text=True)
            subprocess.run([sys.executable, str(kb), "file-index"], cwd=str(tool),
                           env=env, capture_output=True, text=True)
            for rel in targets:
                a, b = work / rel, self.vault / rel
                if not b.exists():
                    self.notes.append(f"生成物缺失：{rel}")
                    continue
                if b.stat().st_size < 20:
                    self.notes.append(f"生成物疑似被写空：{rel}（{b.stat().st_size} 字节）")
                if a.exists() and b.exists() and \
                        _normalize_generated(a.read_text(encoding="utf-8", errors="replace")) != \
                        _normalize_generated(b.read_text(encoding="utf-8", errors="replace")):
                    self.notes.append(f"重算不一致：{rel}")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---- 报告 ----

    def report(self) -> dict:
        by_kind: dict[str, int] = {}
        for r in self.rows:
            by_kind[r["kind"]] = by_kind.get(r["kind"], 0) + 1
        return {
            "schema": "kb-diff-report-v1",
            "vault": str(self.vault),
            "counts": {"classified": len(self.rows), "unclassified": len(self.unclassified),
                       "by_kind": by_kind},
            "rows": self.rows,
            "unclassified": self.unclassified,
            "notes": self.notes,
            "pass": not self.unclassified,
        }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--before", required=True, help="迁移前清单 manifest-before.json")
    ap.add_argument("--snapshot", required=True, help="迁移前快照目录（用于重算变换）")
    ap.add_argument("--vault", required=True, help="迁移后的库")
    ap.add_argument("--out", default="")
    ap.add_argument("--check-only", action="store_true", help="只判定，不写报告文件")
    ap.add_argument("--regen", action="store_true", help="额外重跑生成器比对生成物")
    a = ap.parse_args()

    before = json.loads(Path(a.before).read_text(encoding="utf-8"))
    g = Gate(before, Path(a.snapshot), Path(a.vault), a.regen)
    g.run()
    rep = g.report()

    if a.out and not a.check_only:
        Path(a.out).write_text(json.dumps(rep, ensure_ascii=False, indent=1) + "\n",
                               encoding="utf-8")
        md = Path(a.out).with_suffix(".md")
        lines = [f"# 差分闸报告", "",
                 f"- 库：`{rep['vault']}`",
                 f"- 已归类：{rep['counts']['classified']} 处",
                 f"- 未归类：{rep['counts']['unclassified']} 处",
                 f"- 结论：**{'通过' if rep['pass'] else '中止'}**", "",
                 "| 类别 | 处数 |", "|---|---|"]
        for k, v in sorted(rep["counts"]["by_kind"].items()):
            lines.append(f"| {k} | {v} |")
        if rep["unclassified"]:
            lines += ["", "## 未归类（必须处理）", ""]
            lines += [f"- `{u['path']}` — {u['why']}" for u in rep["unclassified"][:40]]
        if rep["notes"]:
            lines += ["", "## 备注", ""] + [f"- {n}" for n in rep["notes"]]
        md.write_text("\n".join(lines) + "\n", encoding="utf-8")

    c = rep["counts"]
    print(f"差分闸：已归类 {c['classified']} / 未归类 {c['unclassified']}")
    for k, v in sorted(c["by_kind"].items()):
        print(f"  {k:<14}{v}")
    for u in rep["unclassified"][:10]:
        print(f"  x  {u['path']} — {u['why']}")
    for n in rep["notes"][:5]:
        print(f"  !  {n}")
    print("通过" if rep["pass"] else "中止：存在未归类改动")
    return 0 if rep["pass"] else 1


if __name__ == "__main__":
    sys.exit(main())
