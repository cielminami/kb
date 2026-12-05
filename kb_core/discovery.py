"""实体发现：不靠目录深度硬编码，靠 `_project.yaml` 认领。

旧实现用「路径几段」判断这是什么，分组一变就错。
这里改成：任何目录只要含 `_project.yaml` 就是一个实体，
它属于哪一类由所在根目录与 `kind` 共同决定。

会话统一存放在扁平池 `sessions/<session>/`；旧布局已不再识别。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from . import fs
from . import frontmatter
from .config import PROJECT_CONF, ctx

CONF = PROJECT_CONF


@dataclass
class Node:
    path: Path
    rel: str
    slug: str
    kind: str          # project | session | chat
    layout: str        # v3 | v2
    project: str | None = None   # 会话所属项目（v3 才有）
    meta: dict | None = None

    @property
    def short(self) -> str:
        return self.rel


def _read_conf(path: Path) -> dict:
    f = path / CONF
    if not f.exists():
        return {}
    meta, _, _, _ = frontmatter.parse(fs.read_text(f))
    return meta


def _scan(root: Path, kind_default: str, layout: str, depth_hint: int | None = None):
    """在 root 下递归找含 _project.yaml 的目录。不限制层级。"""
    if not root.exists():
        return []
    out = []
    for conf in sorted(root.rglob(CONF)):
        d = conf.parent
        if any(part.startswith(".") for part in d.relative_to(root).parts):
            continue
        meta = _read_conf(d)
        rel = d.relative_to(ctx().vault).as_posix()
        parts = d.relative_to(root).parts
        kind = str(meta.get("kind") or kind_default)

        project = None
        this_layout = layout
        if kind_default == "session":
            if len(parts) == 1:
                this_layout = "v2"
            elif len(parts) >= 2:
                this_layout = "v3"
                project = parts[0] if parts[0] != "_inbox" else None
            if str(meta.get("project_slug") or ""):
                project = str(meta["project_slug"])

        out.append(Node(path=d, rel=rel, slug=d.name, kind=kind,
                        layout=this_layout, project=project, meta=meta))
    return out


def projects() -> list[Node]:
    return _scan(ctx().projects, "project", "v3")


def _refs_map() -> dict[str, str]:
    """项目侧 session_refs → 会话 slug 的反查表（扁平库没有 project_slug 时兜底）。"""
    out: dict[str, str] = {}
    for conf in ctx().projects.glob("*/_project.yaml"):
        try:
            meta, _b, _s, _e = frontmatter.parse(fs.read_text(conf))
        except Exception:
            continue
        owner = conf.parent.name
        for ref in (meta.get("session_refs") or []):
            out.setdefault(str(ref), owner)
    return out


def sessions() -> list[Node]:
    """会话：统一 sessions/ 扁平池。"""
    out: list[Node] = []
    seen: set[str] = set()
    root = ctx().sessions_root
    if root.exists():
        for n in _scan(root, "session", "v3"):
            if n.rel in seen:
                continue
            seen.add(n.rel)
            out.append(n)
    refs = _refs_map()
    for n in out:
        if not getattr(n, "project", None) and n.slug in refs:
            n.project = refs[n.slug]
    return out


def projects_ips() -> list[Node]:
    root = ctx().ip_root
    if not root.exists():
        return []
    return _scan(root, "ip", "v3")


def chats() -> list[Node]:
    return _scan(ctx().chat_root, "chat", "v3")


def all_nodes() -> list[Node]:
    return projects() + sessions() + chats()


def resolve(ref: str) -> Node | None:
    """支持 `<slug>` 或 `<根>/<slug>`（projects / sessions / ai-chat / ip-projects）。"""
    ref = ref.replace("\\", "/").strip("/")
    nodes = all_nodes()
    for n in nodes:
        if n.rel == ref or n.slug == ref:
            return n
    tail = ref.split("/")[-1]
    hits = [n for n in nodes if n.slug == tail]
    return hits[0] if len(hits) == 1 else None
