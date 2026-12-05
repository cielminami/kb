"""对话正文解析：新旧两种分段格式共存，指纹水位只认内容不认序号。

新格式（v3 写入口一律用这个）：
    ---
    <!-- turn: 3 | ts: 2026-11-13T18:10:00+08:00 | speaker: example-agent.glm-5-3 -->
    ### 展示标题

    正文可以出现 # ## ### 与代码块，不影响分段

旧格式（v2 遗留，只读兼容）：
    ## 2026-11-13 18:10:00 example-agent.glm-5-3

    body

为什么要换：旧格式把 `## ` 当边界，正文里只要有二级标题就会被切碎；
指纹按内容算，序号在中间插入或删除时会整体错位。
"""
from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field

from . import frontmatter
from . import lock as _lock
from .config import SESSION_SCHEMA_VER, ctx, now_iso

NEW_HEAD = re.compile(
    r"^---\n<!--\s*turn:\s*(\d+)\s*\|\s*ts:\s*([^|]+?)\s*\|\s*speaker:\s*(\S+?)\s*-->$",
    re.M)
OLD_HEAD = re.compile(
    r"^## (\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)\s+(\S.*?)\s*$", re.M)


@dataclass
class Turn:
    turn: int
    ts: str
    speaker: str
    body: str
    fmt: str = "v3"
    preview: str = ""
    fp: str = ""
    seq: int = 0

    def __post_init__(self):
        if not self.preview:
            line = next((x.strip() for x in self.body.split("\n") if x.strip()), "")
            self.preview = line[:70]


def _fp(ts: str, speaker: str, body: str) -> str:
    h = hashlib.sha1(body.strip().encode("utf-8")).hexdigest()[:8]
    return f"{ts}|{speaker}|{h}"


def _split(text: str):
    """返回 (frontmatter 块, 正文)。

    注意：正文的第一轮就可能以 `---` 开头（分隔线），
    所以文件头那对 `---` 只有后面紧跟 YAML 字段时才算 frontmatter，
    紧跟 `<!--` 的一律当正文。
    """
    if text.startswith("---\n") and not text[4:].lstrip().startswith("<!--"):
        meta, body, styles, extra = frontmatter.parse(text)
        return (meta, styles, extra), body
    return ({}, {}, []), text


def parse(text: str) -> list[Turn]:
    """同时认新旧格式：新格式优先，旧格式作兼容；同一文件内不混排。"""
    _, body = _split(text)
    heads = [(m.start(), "v3", m) for m in NEW_HEAD.finditer(body)]
    if not heads:
        heads = [(m.start(), "v2", m) for m in OLD_HEAD.finditer(body)]
    if not heads:
        return []

    turns: list[Turn] = []
    for i, (start, fmt, m) in enumerate(heads):
        end = heads[i + 1][0] if i + 1 < len(heads) else len(body)
        chunk = body[start:end]
        chunk = chunk[m.end() - start:].lstrip("\n")
        chunk = re.sub(r"\n---\s*$", "", chunk).rstrip()

        if fmt == "v3":
            turn_no, ts, speaker = int(m.group(1)), m.group(2).strip(), m.group(3).strip()
            lines = chunk.split("\n")
            if lines and lines[0].startswith("#"):
                chunk = "\n".join(lines[1:]).lstrip("\n")
        else:
            ts, speaker = m.group(1), m.group(2).strip()
            turn_no = i + 1

        if not ts.endswith(":00") and len(ts) == 16:
            ts = ts + ":00"
        turns.append(Turn(turn=turn_no, ts=ts, speaker=speaker, body=chunk, fmt=fmt))

    seen: dict[str, int] = {}
    for i, t in enumerate(turns, 1):
        base = _fp(t.ts, t.speaker, t.body)
        seen[base] = seen.get(base, 0) + 1
        t.fp = base + (f"#{seen[base]}" if seen[base] > 1 else "")
        t.seq = i
    return turns


def render(turn: Turn, title: str = "") -> str:
    """渲染成 v3 格式的一轮。"""
    head = (f"---\n<!-- turn: {turn.turn} | ts: {turn.ts} | "
            f"speaker: {turn.speaker} -->\n")
    label = title or turn.speaker
    return f"{head}### {label} · {turn.ts}\n\n{turn.body.strip()}\n"


def append(text: str, speaker: str, ts: str, body: str, title: str = "") -> str:
    turns = parse(text)
    nxt = (turns[-1].turn + 1) if turns else 1
    t = Turn(turn=nxt, ts=ts, speaker=speaker, body=body)
    base = text.rstrip("\n")
    return base + "\n\n" + render(t, title)


# ---------------- 水位 ----------------

def unread(turns: list[Turn], me: str, ack: str, ack_ts: str) -> tuple[list[Turn], str | None]:
    """返回 (未读, 降级说明)。水位只认 ack：read/say 都不推进。"""
    if not ack:
        rest = [t for t in turns if t.speaker != me]
        return rest, "尚未 ack，全部视为未读"

    idx = next((i for i, t in enumerate(turns) if t.fp == ack), None)
    if idx is not None:
        rest = [t for t in turns[idx + 1:] if t.speaker != me]
        return rest, None

    if ack_ts:
        rest = [t for t in turns
                if t.ts > ack_ts and t.speaker != me]
        return rest, "水位指纹未命中（该条可能被改过），已按时间戳对齐"

    rest = [t for t in turns if t.speaker != me]
    return rest, "水位指纹与时间戳都无法定位，已按全量比对，建议重建水位"


def now_ts() -> str:
    return now_iso()


# ---------------------------------------------------------------- v4：JSONL 水下

SCHEMA_VER = SESSION_SCHEMA_VER


def _speaker_key(rec: dict) -> str:
    sp = rec.get("speaker") or {}
    return str(sp.get("persona") or sp.get("engine") or "")


def content_sha1_8(content: str) -> str:
    return hashlib.sha1(content.strip().encode("utf-8")).hexdigest()[:8]


def make_fp(ts: str, speaker_key: str, content: str) -> str:
    return hashlib.sha1(
        f"{ts}|{speaker_key}|{content_sha1_8(content)}".encode("utf-8")).hexdigest()[:8]


def _dedupe_fp(records: list[dict], fp: str) -> str:
    seen = sum(1 for r in records if str(r.get("fp", "")).split("#")[0] == fp)
    return fp if seen == 0 else f"{fp}#{seen + 1}"


def append_turn_v4(session_dir: Path, *, engine: str, content: str,
                   persona_slug: str | None = None, life_id: str | None = None,
                   turn_type: str = "say", title: str = "",
                   refs: list[str] | None = None, needs: list[str] | None = None,
                   meta: dict | None = None, ts: str | None = None,
                   filename: str = "dialogue.jsonl",
                   scope: str | None = None) -> dict:
    """向指定 JSONL 追加一轮，返回写入的记录。seq 严格 +1，fp 碰撞追加 #k。

    「读末行 → 定 seq → 写回」必须在同一把跨进程锁内完成；否则同会话的
    两个进程会读到同一末行，后写覆盖前写，表现为静默丢轮。
    """
    from . import fs as _fs
    path = session_dir / filename
    lock_file = ctx().state / "locks" / f"append-{path.parent.name}.json"
    with _lock.scoped_lock(lock_file, "append", timeout_sec=8.0, ttl_minutes=1):
        records, errors = _fs.read_jsonl(path)
        if errors:
            raise ValueError(f"{path.name} 有坏行，拒绝追加：{errors[0]}")
        seq = (int(records[-1]["seq"]) if records else 0) + 1
        ts = ts or now_ts()
        sp_key = persona_slug or engine
        fp = _dedupe_fp(records, make_fp(ts, sp_key, content))
        rec = {
            "schema_ver": SCHEMA_VER,
            "seq": seq,
            "ts": ts,
            "turn_id": f"t_{seq}_{fp}",
            "fp": fp,
            "speaker": {"persona": persona_slug, "life_id": life_id, "engine": engine},
            "turn_type": turn_type,
            "title": title or "",
            "content": content,
            "refs": list(refs or []),
            "needs": list(needs or []),
            "meta": meta if isinstance(meta, dict) else {},
        }
        if scope:
            rec["scope"] = scope
        _fs.append_jsonl(path, rec)
        return rec


def read_dialogue_v4(session_dir: Path) -> tuple[list[dict], bool]:
    """优先读 dialogue.jsonl；没有就回退解析 dialogue.md 并标 legacy。"""
    from . import fs as _fs
    jl = session_dir / "dialogue.jsonl"
    if jl.exists():
        recs, errors = _fs.read_jsonl(jl)
        if errors:
            raise ValueError(f"{jl.name} 有坏行：{errors[:3]}")
        return recs, False
    md = session_dir / "dialogue.md"
    if not md.exists():
        return [], False
    turns = parse(_fs.read_text(md))
    out = []
    for t in turns:
        out.append({
            "schema_ver": SCHEMA_VER, "seq": t.turn, "ts": t.ts,
            "turn_id": f"t_{t.turn}_{t.fp.split('|')[-1]}", "fp": t.fp.split("|")[-1],
            "speaker": {"persona": None, "life_id": None, "engine": t.speaker},
            "turn_type": "say", "title": "", "content": t.body,
            "refs": [], "needs": [], "meta": {}, "legacy_format": True,
        })
    return out, True


def extract_auto_facts(records: list[dict], upto_seq: int | None = None) -> dict:
    """确定性提取水上锚点。不猜语义，只做可重算的统计。"""
    from . import fs as _fs
    recs = [r for r in records if upto_seq is None or int(r.get("seq", 0)) <= upto_seq]
    if not recs:
        return {"latest_seq": 0, "latest_fp": "", "source_sha1": "",
                "participants": [], "unresolved_needs": [], "has_open_errors": False}
    participants = []
    for r in recs:
        key = _speaker_key(r)
        if key and key not in participants:
            participants.append(key)
    # needs 里点名、但之后本人没有 say 过 → 仍未决
    unresolved = []
    for i, r in enumerate(recs):
        for who in (r.get("needs") or []):
            later = [x for x in recs[i + 1:]
                     if _speaker_key(x) == who and x.get("turn_type", "say") == "say"]
            if not later:
                unresolved.append(f"{who}@seq{r.get('seq')}")
    last = recs[-1]
    has_err = False
    for r in recs[-3:]:
        meta = r.get("meta") or {}
        if meta.get("error"):
            has_err = True
        if r.get("turn_type") == "state" and str(r.get("content", "")).strip().lower().startswith("blocked"):
            has_err = True
    return {
        "latest_seq": int(last.get("seq", len(recs))),
        "latest_fp": str(last.get("fp", "")),
        "source_sha1": hashlib.sha1(
            "\n".join(_fs.canonical_json(r) for r in recs).encode("utf-8")).hexdigest(),
        "participants": participants,
        "unresolved_needs": unresolved,
        "has_open_errors": has_err,
    }


def render_auto_facts_block(facts: dict, upto_seq: int) -> str:
    from .config import AUTO_FACTS_END, AUTO_FACTS_START
    lines = [
        AUTO_FACTS_START,
        f"- 覆盖范围：`dialogue.jsonl` 第 1–{upto_seq} 轮（指纹 `{facts['latest_fp']}`）",
        f"- 参与成员：{', '.join(facts['participants']) or '（无）'}",
        f"- 末尾状态：{'open' if not facts['has_open_errors'] else 'error'}"
        f" | 未决点名：{len(facts['unresolved_needs'])}"
        f" | 未关闭错误：{1 if facts['has_open_errors'] else 0}",
        AUTO_FACTS_END,
    ]
    return "\n".join(lines)


def sync_summary_anchors(summary_path: Path, jsonl_path: Path,
                         upto_seq: int | None = None,
                         derived_from: str | None = None) -> dict:
    """把水下事实写进 digest/summary 的 frontmatter 锚点与受保护区块。"""
    from . import fs as _fs
    records, errors = _fs.read_jsonl(jsonl_path)
    if errors:
        raise ValueError(f"{jsonl_path.name} 有坏行：{errors[:3]}")
    facts = extract_auto_facts(records, upto_seq)
    seq = facts["latest_seq"]
    meta, body, styles, extra = frontmatter.parse(_fs.read_text(summary_path))
    meta["derived_from"] = derived_from or f"{summary_path.parent.name}/{jsonl_path.name}"
    meta["synced_upto_seq"] = seq
    meta["synced_upto_fp"] = facts["latest_fp"]
    meta["source_sha1"] = facts["source_sha1"]
    meta["participants"] = facts["participants"]
    meta["unresolved_needs"] = facts["unresolved_needs"]
    meta["has_open_errors"] = facts["has_open_errors"]
    _fs.write_text(summary_path, frontmatter.dump(meta, _with_auto_block(body, facts, seq),
                                                  styles, extra))
    return facts


def _with_auto_block(body: str, facts: dict, seq: int) -> str:
    from .config import AUTO_FACTS_END, AUTO_FACTS_START
    block = render_auto_facts_block(facts, seq)
    if AUTO_FACTS_START in body and AUTO_FACTS_END in body:
        head = body.split(AUTO_FACTS_START)[0]
        tail = body.split(AUTO_FACTS_END, 1)[1]
        return head + block + tail
    return body.rstrip("\n") + "\n\n" + block + "\n"
