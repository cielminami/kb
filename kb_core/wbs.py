"""WBS 内箱树（v5.5.0 只读层）。

设计约束（见 008 §7）：
- **不动会话目录**：本模块只读/写 `projects/<p>/wbs/`。
- **唯一真相**：`wbs/_tree.json` 是树结构与属性的唯一载体；`wbs/board.md` 是生成物。
- **双寻址**：`node_id`（不可变）与 `wbs_code`（动态，如 `1.2.3`）都能解析。
- **继承展示**：`wbs_code` / `level` / `progress` 每次都从树重算，不落库，避免漂移。

尚未实现（留给 v5.6.0）：move / indent / outdent、跨项目引用边、doc_patch。
"""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from . import fs as _fs
from . import lock as _lock

SCHEMA_VER = 1
DIR = "wbs"
TREE = "_tree.json"
BOARD = "board.md"
NODE_ID_RE = re.compile(r"^n_[0-9a-f]{8}$")
MAX_DEPTH = 64


class WbsError(Exception):
    pass


def tree_path(root: Path) -> Path:
    return root / DIR / TREE


def lock_path(project: str) -> Path:
    from . import config as _config
    return _config.ctx().chat_locks / f"wbs-{project}.json"


def scoped_wbs_lock(project: str, holder: str, timeout_sec: float = 8.0):
    """整棵树一把锁：树是单文件，按节点加锁没有意义（写谁都要全量重写）。"""
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        with _lock.scoped_lock(lock_path(project), holder,
                               timeout_sec=timeout_sec, ttl_minutes=1,
                               self_heal=True) as token:
            yield token
    return _cm()


def new_tree(project: str) -> dict:
    return {"schema_ver": SCHEMA_VER, "project": project, "seq": 0, "edge_seq": 0,
            "nodes": {}, "edges": []}


def load(root: Path, project: str) -> dict:
    f = tree_path(root)
    if not f.exists():
        raise WbsError(f"{project} 还没有 WBS 树，先跑 kb wbs init {project}")
    try:
        data = json.loads(_fs.read_text(f))
    except json.JSONDecodeError as e:
        raise WbsError(f"{f.name} 不是合法 JSON：{e.msg}") from None
    if int(data.get("schema_ver") or 0) != SCHEMA_VER:
        raise WbsError(f"{f.name} schema_ver={data.get('schema_ver')}，本工具只认 {SCHEMA_VER}")
    return data


def _write(root: Path, data: dict) -> None:
    """不加锁的裸写：只能在已持锁的事务里调。"""
    _fs.write_text(tree_path(root), json.dumps(data, ensure_ascii=False, indent=1) + "\n")


def save(root: Path, data: dict, holder: str = "system.seal") -> None:
    project = str(data.get("project"))
    with scoped_wbs_lock(project, holder):
        _write(root, data)


def transaction(root: Path, project: str, holder: str):
    """持锁做完 load → 改动 → 落盘。

    只锁 save 是不够的：两个进程各自读到同一份树、各自加一个节点、依次写回，
    后者覆盖前者——实测 10 并发只落 2 个节点。整树重写的场景必须锁住整个临界区。
    """
    from contextlib import contextmanager

    @contextmanager
    def _cm():
        with scoped_wbs_lock(project, holder):
            data = recompute(load(root, project))
            yield data
            _write(root, data)
    return _cm()


# ---------------------------------------------------------------- 结构重算

def recompute(data: dict) -> dict:
    """按父链重算 wbs_code / level / 进度，回填到节点（内存态，不落库）。"""
    nodes = data["nodes"]
    children: dict[str | None, list[dict]] = {}
    for n in nodes.values():
        pid = n.get("parent_id") or None
        children.setdefault(pid, []).append(n)
    for lst in children.values():
        lst.sort(key=lambda x: (int(x.get("sort_order") or 0), str(x.get("id"))))

    def walk(parent_id, prefix, level, seen):
        if level > MAX_DEPTH:
            raise WbsError(f"树深超过 {MAX_DEPTH}，疑似成环")
        kids = children.get(parent_id, [])
        for i, node in enumerate(kids, 1):
            nid = node["id"]
            if nid in seen:
                raise WbsError(f"节点 {nid} 出现两次，树已损坏")
            seen.add(nid)
            code = f"{prefix}.{i}" if prefix else str(i)
            node["wbs_code"] = code
            node["level"] = level
            walk(nid, code, level + 1, seen)
            node["progress"] = _progress(node, children.get(nid, []))

    walk(None, "", 1, set())
    orphans = [n["id"] for n in nodes.values() if "wbs_code" not in n]
    if orphans:
        raise WbsError(f"存在挂不上父节点的孤儿节点：{orphans[:3]}")
    return data


def _progress(node: dict, kids: list[dict]) -> int:
    self_w = float(node.get("self_weight") or 0)
    self_p = float(node.get("self_progress") or 0)
    num = self_w * self_p
    den = self_w
    for k in kids:
        _wt = k.get("weight")
        w = float(1 if _wt is None else _wt)
        num += w * float(k.get("progress") or 0)
        den += w
    if den <= 0:
        # 叶子节点默认 self_weight=0：此时「没有权重」不代表「没有进度」，
        # 直接认自研进度；否则叶子永远显示 0%，看板会一直是空的。
        return int(round(self_p))
    return int(round(num / den))


# ---------------------------------------------------------------- 寻址

def resolve(data: dict, ref: str) -> dict:
    """`node_id` 或当前 `wbs_code`（如 1.2.3）都能命中。"""
    ref = str(ref or "").strip()
    nodes = data["nodes"]
    if ref in nodes:
        return nodes[ref]
    hit = [n for n in nodes.values() if str(n.get("wbs_code")) == ref]
    if len(hit) == 1:
        return hit[0]
    if not hit:
        raise WbsError(f"找不到节点 {ref}（既不是 node_id，也不是当前 wbs_code）")
    raise WbsError(f"wbs_code {ref} 命中 {len(hit)} 个节点，树已损坏")


# ---------------------------------------------------------------- 写入

def add_node(data: dict, title: str, parent_ref: str | None = None,
             weight: float = 1, self_weight: float = 0,
             owner: str | None = None, gate: str | None = None) -> dict:
    title = str(title or "").strip()
    if not title:
        raise WbsError("标题不能为空")
    parent_id = None
    if parent_ref:
        parent_id = resolve(data, parent_ref)["id"]
    depth_ok = data["nodes"].get(parent_id, {}).get("level", 0) if parent_id else 0
    if depth_ok >= MAX_DEPTH:
        raise WbsError(f"父节点已在最大深度 {MAX_DEPTH}")

    data["seq"] = int(data.get("seq") or 0) + 1
    nid = f"n_{abs(hash((data['project'], data['seq'], title))) % 0xFFFFFFFF:08x}"
    while nid in data["nodes"]:
        data["seq"] += 1
        nid = f"n_{abs(hash((data['project'], data['seq'], title))) % 0xFFFFFFFF:08x}"

    siblings = [n for n in data["nodes"].values() if (n.get("parent_id") or None) == parent_id]
    node = {"id": nid, "parent_id": parent_id, "title": title,
            "sort_order": len(siblings) + 1, "weight": float(weight),
            "self_weight": float(self_weight), "self_progress": 0,
            "status": "todo", "gate": gate or "", "owner_persona": owner or ""}
    data["nodes"][nid] = node
    recompute(data)
    _auto_edges(data, node)
    return node



MODES = ("inside", "before", "after", "indent", "outdent")


def _siblings(nodes: dict, node: dict) -> list[dict]:
    pid = node.get("parent_id") or None
    out = [n for n in nodes.values() if (n.get("parent_id") or None) == pid and n["id"] != node["id"]]
    return sorted(out, key=lambda x: (int(x.get("sort_order") or 0), x["id"]))


def _descendants(nodes: dict, nid: str) -> set[str]:
    out: set[str] = set()
    stack = [nid]
    while stack:
        cur = stack.pop()
        for n in nodes.values():
            if (n.get("parent_id") or None) == cur:
                out.add(n["id"])
                stack.append(n["id"])
    return out


def move_node(data: dict, ref: str, mode: str, target_ref: str | None = None) -> dict:
    """五种拓扑移动：inside / before / after / indent / outdent。

    移动只改 `(parent_id, sort_order)`；`wbs_code` 与进度由 recompute 重算，
    所以历史留言、引用边、文档路径全都不受影响。
    """
    if mode not in MODES:
        raise WbsError(f"未知移动方式 {mode!r}，可选 {MODES}")
    nodes = data["nodes"]
    node = resolve(data, ref)
    target = resolve(data, target_ref) if target_ref else None
    old_parent = node.get("parent_id") or None

    if mode in ("inside", "before", "after") and not target:
        raise WbsError(f"{mode} 必须给 --target")
    if target is not None and target["id"] == node["id"] and mode in ("before", "after", "inside"):
        raise WbsError("不能把节点移到自己身上；换一个目标节点")
    if mode == "inside":
        new_parent = target["id"]
    elif mode in ("before", "after"):
        new_parent = target.get("parent_id") or None
    elif mode == "indent":
        sibs_all = _all_siblings(nodes, node)
        idx = [x["id"] for x in sibs_all].index(node["id"])
        if idx == 0:
            raise WbsError("没有上一个兄弟，无法缩进")
        new_parent = sibs_all[idx - 1]["id"]
    else:  # outdent
        if not old_parent:
            raise WbsError("已经在顶层，无法提升")
        new_parent = nodes[old_parent].get("parent_id") or None

    if new_parent:
        if new_parent == node["id"] or new_parent in _descendants(nodes, node["id"]):
            raise WbsError("不能把节点移进自己的子树（会成环）")

    node["parent_id"] = new_parent
    sibs = _siblings(nodes, node)
    ids = [x["id"] for x in sibs]
    if mode == "before":
        pos = ids.index(target["id"])
    elif mode == "after":
        pos = ids.index(target["id"]) + 1
    elif mode == "outdent":
        pos = ids.index(old_parent) + 1 if old_parent in ids else len(sibs)
    else:
        pos = len(sibs)
    sibs.insert(pos, node)
    for i, x in enumerate(sibs, 1):
        x["sort_order"] = i
    recompute(data)
    return node


def _all_siblings(nodes: dict, node: dict) -> list[dict]:
    pid = node.get("parent_id") or None
    out = [n for n in nodes.values() if (n.get("parent_id") or None) == pid]
    return sorted(out, key=lambda x: (int(x.get("sort_order") or 0), x["id"]))



def _auto_edges(data: dict, node: dict) -> None:
    """标题里的 `@box:<ref>` 自动挂 REF 边。目标还不在树里就跳过——前向引用是允许的，
    由 `wbs check` 在目标补上之前不报错（缺边只是缺边，不是脏数据）。"""
    for ref in extract_box_refs(node.get("title") or ""):
        try:
            add_edge(data, node["id"], ref, "REF", by="auto")
        except WbsError:
            continue


STATUSES = ("todo", "doing", "blocked", "done")


def set_node(data: dict, ref: str, **fields) -> dict:
    """改节点属性。只接受白名单字段，值域在入口校验，不信任调用方。

    规则：`status=done` 等价于 `self_progress=100`——两处都写会和进度公式打架，
    所以 done 由这里统一把 self_progress 拉到 100；改回其它状态不动进度。
    """
    node = resolve(data, ref)
    if not fields:
        raise WbsError("没有要改的字段")
    unknown = set(fields) - {"title", "status", "progress", "owner", "gate",
                             "weight", "self_weight"}
    if unknown:
        raise WbsError(f"不支持改这些字段：{sorted(unknown)}")

    status = fields.get("status")
    if status is not None:
        if status not in STATUSES:
            raise WbsError(f"status 只能是 {STATUSES}")
        node["status"] = status
        if status == "done":
            node["self_progress"] = 100

    prog = fields.get("progress")
    if prog is not None:
        try:
            prog = int(prog)
        except (TypeError, ValueError):
            raise WbsError("progress 必须是 0–100 的整数")
        if not 0 <= prog <= 100:
            raise WbsError("progress 必须在 0–100 之间")
        node["self_progress"] = prog
        if prog == 100:
            node["status"] = "done"
        elif node.get("status") == "done":
            node["status"] = "doing"

    if "title" in fields:
        title = str(fields["title"] or "").strip()
        if not title:
            raise WbsError("标题不能为空")
        node["title"] = title
    if "owner" in fields:
        node["owner_persona"] = str(fields["owner"] or "").strip()
    if "gate" in fields:
        node["gate"] = str(fields["gate"] or "").strip()
    for k in ("weight", "self_weight"):
        if k in fields and fields[k] is not None:
            try:
                v = float(fields[k])
            except (TypeError, ValueError):
                raise WbsError(f"{k} 必须是数字")
            if v < 0:
                raise WbsError(f"{k} 不能为负")
            node[k] = v
    recompute(data)
    return node



EDGE_TYPES = ("BLOCKS", "INTERFACE", "REF", "INFO")
BOX_REF_RE = __import__("re").compile(
    r"@box:(?:(?P<project>[A-Za-z0-9_-]+):)?(?P<ref>[0-9.]{1,40}|n_[0-9a-f]{8})")


def add_edge(data: dict, src_ref: str, dst_ref: str, etype: str = "REF",
             anchor: str = "", by: str = "") -> dict:
    """建一条有向边。同一 (src,dst,type) 只留一条，重复即返回既有边。"""
    etype = str(etype or "REF").upper()
    if etype not in EDGE_TYPES:
        raise WbsError(f"边类型只能是 {EDGE_TYPES}")
    src = resolve(data, src_ref)
    dst = resolve(data, dst_ref)
    if src["id"] == dst["id"]:
        raise WbsError("不能自己引用自己")
    for e in data.setdefault("edges", []):
        if e["from"] == src["id"] and e["to"] == dst["id"] and e["type"] == etype:
            return e
    # W2：边 ID 用单调 seq，不能拿 len(edges)+1 —— 删掉一条后会造成号重复，
    # 重号会让 unlink 删错边、也会让 GUI 的边高亮串位。
    seq = int(data.get("edge_seq") or 0)
    if seq == 0:
        seq = max([int(e["id"][2:]) for e in data["edges"]
                   if str(e.get("id", "")).startswith("e_") and e["id"][2:].isdigit()] or [0])
    seq += 1
    data["edge_seq"] = seq
    edge = {"id": f"e_{seq:04d}", "from": src["id"], "to": dst["id"],
            "type": etype, "anchor": str(anchor or ""),
            "from_code": src.get("wbs_code"), "to_code": dst.get("wbs_code"),
            "created_by": by}
    data["edges"].append(edge)
    return edge


def add_cross_edge(data: dict, src_ref: str, dst_project: str, dst_id: str,
                   dst_code: str = "", etype: str = "REF", anchor: str = "",
                   by: str = "") -> dict:
    """跨项目边：边仍存源项目树，目标节点记在 `to_project` 下，源树不复制目标节点。"""
    etype = str(etype or "REF").upper()
    if etype not in EDGE_TYPES:
        raise WbsError(f"边类型只能是 {EDGE_TYPES}")
    src = resolve(data, src_ref)
    if not dst_project or not str(dst_id).startswith("n_"):
        raise WbsError("跨项目边必须给目标项目与目标 node_id")
    if dst_project == str(data.get("project")):
        raise WbsError("同项目请用普通 wbs link")
    for e in data.setdefault("edges", []):
        if (e.get("from") == src["id"] and e.get("to") == dst_id
                and e.get("type") == etype and e.get("to_project") == dst_project):
            return e
    seq = int(data.get("edge_seq") or 0)
    if seq == 0:
        seq = max([int(e["id"][2:]) for e in data["edges"]
                   if str(e.get("id", "")).startswith("e_") and e["id"][2:].isdigit()] or [0])
    seq += 1
    data["edge_seq"] = seq
    edge = {"id": f"e_{seq:04d}", "from": src["id"], "to": dst_id,
            "to_project": dst_project, "type": etype,
            "anchor": str(anchor or ""), "from_code": src.get("wbs_code"),
            "to_code": str(dst_code or ""), "created_by": by}
    data["edges"].append(edge)
    return edge


def del_edge(data: dict, eid: str) -> bool:
    edges = data.setdefault("edges", [])
    keep = [e for e in edges if e["id"] != eid]
    if len(keep) == len(edges):
        return False
    data["edges"] = keep
    return True


def edges_of(data: dict, ref: str) -> dict:
    node = resolve(data, ref)
    out = [e for e in data.get("edges", []) if e["from"] == node["id"]]
    inc = [e for e in data.get("edges", []) if e["to"] == node["id"]]
    return {"node": node, "out": out, "in": inc}


def extract_box_refs(text: str) -> list[str]:
    out = []
    for m in BOX_REF_RE.finditer(str(text or "")):
        proj = m.group("project") or ""
        out.append((f"{proj}:" if proj else "") + m.group("ref"))
    return list(dict.fromkeys(out))


def check(data: dict) -> list[str]:
    """一致性检查：悬挂边、重复边、编号冲突。返回问题列表，空即健康。"""
    problems: list[str] = []
    nodes = data.get("nodes", {})
    seen = set()
    for e in data.get("edges", []):
        key = (e.get("from"), e.get("to"), e.get("type"))
        if key in seen:
            problems.append(f"重复边 {e.get('id')} {key}")
        seen.add(key)
        if e.get("from") not in nodes:
            problems.append(f"悬挂边 {e.get('id')}：from={e.get('from')} 不存在")
        if not e.get("to_project") and e.get("to") not in nodes:
            problems.append(f"悬挂边 {e.get('id')}：to={e.get('to')} 不存在")
    codes = [n.get("wbs_code") for n in nodes.values()]
    dup = {c for c in codes if codes.count(c) > 1}
    if dup:
        problems.append(f"编号重复：{sorted(dup)[:3]}")
    return problems



DOC_DIR = "boxes"
DOC_FILE = "doc.md"


def doc_path(root: Path, node_id: str) -> Path:
    return root / DIR / DOC_DIR / node_id / DOC_FILE


def _section_hash(text: str) -> str:
    import hashlib as _h
    return _h.sha1(text.strip().encode("utf-8")).hexdigest()[:12]


def _parse_sections(body: str) -> tuple[list[str], dict[str, str]]:
    """按 `## 标题` 切段，保留出现顺序。首个章节前的导言归到 `_intro`。"""
    order: list[str] = []
    parts: dict[str, list[str]] = {"_intro": []}
    cur = "_intro"
    fence = False
    for line in body.split("\n"):
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
            parts.setdefault(cur, []).append(line)
            continue
        if fence:
            parts.setdefault(cur, []).append(line)
            continue
        if line.startswith("## "):
            cur = line[3:].strip()
            if cur and cur not in parts:
                parts[cur] = []
                order.append(cur)
            continue
        parts.setdefault(cur, []).append(line)
    return order, {k: "\n".join(v).strip("\n") for k, v in parts.items()}


def _render_doc(meta: dict, order: list[str], parts: dict[str, str]) -> str:
    from . import frontmatter as _fm
    out = [_fm.dump(meta, "", {}, None).rstrip("\n"), ""]
    intro = parts.get("_intro", "").strip()
    if intro:
        out += [intro, ""]
    for name in order:
        out += [f"## {name}", "", parts.get(name, "").strip(), ""]
    return "\n".join(out).rstrip("\n") + "\n"


def read_doc(root: Path, node: dict) -> dict:
    from . import frontmatter as _fm
    from . import fs as _fs
    f = _fs.resolve_read(doc_path(root, node["id"]))
    if not f.exists():
        return {"node": node["id"], "rev": 0, "sections": {}, "exists": False}
    meta, body, _st, _ex = _fm.parse(_fs.read_text(f))
    order, parts = _parse_sections(body)
    return {"node": node["id"], "rev": int(meta.get("rev") or 0),
            "sections": {k: _section_hash(parts.get(k, "")) for k in order},
            "order": order, "body": body, "meta": meta, "exists": True}


def patch_doc(root: Path, node: dict, section: str, content: str, mode: str = "replace",
              expect: str | None = None, by: str = "") -> dict:
    """章节级乐观锁：`expect` 是该章节当前内容哈希（前 12 位），不符即冲突。

    只动目标章节，其余章节原样保留——这是「两个人改同一文档的不同章节不互相覆盖」的实现。
    """
    from . import frontmatter as _fm
    from . import fs as _fs
    section = str(section or "").strip()
    if not section or section.startswith("_"):
        raise WbsError("章节名不能为空，也不能用保留名")
    if mode not in ("replace", "append", "prepend"):
        raise WbsError(f"mode 只能是 replace / append / prepend")

    logical = doc_path(root, node["id"])
    f = _fs.resolve_read(logical)
    target = _fs.resolve_write(logical)
    meta, order, parts, rev = {}, [], {"_intro": ""}, 0
    if f.exists():
        meta, body, _st, _ex = _fm.parse(_fs.read_text(f))
        order, parts = _parse_sections(body)
        rev = int(meta.get("rev") or 0)

    current = parts.get(section, "")
    if expect:
        cur_hash = _section_hash(current)
        if not current and expect not in ("new", cur_hash):
            raise WbsError(f"章节「{section}」还不存在，--expect 应给 new（收到 {expect}）")
        if current and expect != cur_hash:
            raise WbsError(f"章节「{section}」已被改动（当前 {cur_hash}，你基于 {expect}），请重读后再改")

    text = str(content or "").strip()
    if mode == "replace" or section not in parts:
        new_text = text
    elif mode == "append":
        new_text = (current + "\n" + text).strip()
    else:
        new_text = (text + "\n" + current).strip()
    if section not in parts:
        order.append(section)
    parts[section] = new_text

    meta = {**(meta or {}), "type": "wbs-doc", "node": node["id"],
            "title": node.get("title", ""), "rev": rev + 1}
    if _fs.naming_enabled() and f != target and f.exists() and not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(f, target)
    _fs.write_text(logical, _render_doc(meta, order, parts))
    try:
        rel = target.relative_to(root).as_posix()      # W3：只暴露库相对路径
    except ValueError:
        rel = target.name
    return {"node": node["id"], "section": section, "rev": rev + 1,
            "hash": _section_hash(new_text), "path": rel}


# ---------------------------------------------------------------- 视图

def _ref_count(data: dict, nid: str) -> int:
    return sum(1 for e in data.get("edges", []) if nid in (e.get("from"), e.get("to")))


def board_md(data: dict) -> str:
    nodes = [n for n in data["nodes"].values() if n.get("level") == 1]
    lines = [f"# WBS · {data['project']}", "",
             "> 生成物，由 `kb wbs board` 重建；请勿手改。", ""]
    lines += ["| WBS | 标题 | 状态 | 进度 | 负责人 | 门禁 | 引用 |",
              "|---|---|---|---|---|---|---|"]

    def row(n):
        indent = "　" * (int(n.get("level") or 1) - 1)
        lines.append(f"| `{n['wbs_code']}` | {indent}{n['title']} | {n.get('status')} | "
                     f"{n.get('progress')}% | {n.get('owner_persona') or '-'} | {n.get('gate') or '-'} | "
                     f"{_ref_count(data, n['id'])} |")

    def walk(parent_id):
        kids = sorted([n for n in data["nodes"].values()
                       if (n.get("parent_id") or None) == parent_id],
                      key=lambda x: int(x.get("sort_order") or 0))
        for k in kids:
            row(k)
            walk(k["id"])

    walk(None)
    total = len(data["nodes"])
    lines += ["", f"共 {total} 个内箱。"]
    return "\n".join(lines) + "\n"


def summary(data: dict) -> dict:
    nodes = list(data["nodes"].values())
    by_status: dict[str, int] = {}
    for n in nodes:
        by_status[str(n.get("status") or "todo")] = by_status.get(str(n.get("status") or "todo"), 0) + 1
    roots = [n for n in nodes if n.get("level") == 1]
    return {"project": data.get("project"), "nodes": len(nodes),
            "roots": len(roots), "max_level": max((int(n.get("level") or 0) for n in nodes), default=0),
            "by_status": by_status,
            "progress": int(round(sum(float(n.get("progress") or 0) for n in roots) / len(roots))) if roots else 0}
