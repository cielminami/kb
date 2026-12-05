"""唯一命名：实体唯一码前缀与文档路径解析（v6 命名迁移的基础设施）。

原则：
- 每个 IP/项目/会话/话题都有 `_id.json`（UUIDv4），这是唯一编码源。
- 实体下所有 Markdown 的文件名统一为 `<kind><code12>-<原名>.md`。
- 迁移期读侧兼容旧名；写侧只写新名；切换后旧名禁用。

本模块只做纯函数，不写文件、不改工具行为；迁移脚本与后续 engine 接入使用。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

CODE_LEN = 12
ENTITY_ROOTS = ("ip-projects", "projects", "sessions", "ai-chat")
KIND_PREFIX = {"ip-projects": "ip-", "projects": "p-", "sessions": "s-", "ai-chat": "t-"}
CODE_RE = re.compile(r"^(ip|p|s|t)-[0-9a-f]{12}-")
SUBJECT_PREFIX = "sub-"
SUBJECT_MEMORY_RE = re.compile(
    rf"^_subjects/[^/]+/sub-[0-9a-f]{{{CODE_LEN}}}-memory\.md$")


def subject_code(life_id: str) -> str:
    """SI 短码：life_id 去掉连字符后取前 CODE_LEN 位。"""
    return str(life_id or "").replace("-", "")[:CODE_LEN]


def kind_of(root: Path, vault: Path) -> str:
    rel = root.relative_to(vault).parts
    if not rel or rel[0] not in ENTITY_ROOTS:
        raise ValueError(f"不是实体目录：{root}")
    return rel[0]


def code_of(root: Path) -> str:
    rec = json.loads((root / "_id.json").read_text(encoding="utf-8"))
    uid = str(rec.get("id") or "").replace("-", "")
    if len(uid) < CODE_LEN:
        raise ValueError(f"{root}/_id.json 的 id 太短：{rec.get('id')!r}")
    return uid[:CODE_LEN]


def prefix_of(kind: str) -> str:
    if kind not in KIND_PREFIX:
        raise ValueError(f"未知实体类型：{kind}")
    return KIND_PREFIX[kind]


def new_name(kind: str, code: str, original: str) -> str:
    """<kind><code>-<原名>；original 可以是 path.name。"""
    if original.startswith(prefix_of(kind) + code + "-"):
        return original
    return f"{prefix_of(kind)}{code}-{original}"


def is_prefixed(name: str, kind: str, code: str) -> bool:
    return name.startswith(f"{prefix_of(kind)}{code}-")


def strip_prefix(name: str) -> str:
    return CODE_RE.sub("", name, count=1)


def entity_of(path: Path, vault: Path, *, include_self: bool = True) -> Path | None:
    """向上找最近的 _id.json；path 可以是文件或目录。"""
    p = path if (include_self and path.is_dir()) else path.parent
    while True:
        if (p / "_id.json").exists():
            return p
        if p == vault or p.parent == p:
            return None
        p = p.parent


def find_entities(vault: Path) -> list[tuple[Path, str, str]]:
    """返回 [(entity_root, kind, code)]；只扫四类实体根。"""
    out: list[tuple[Path, str, str]] = []
    seen: set[str] = set()
    for top in ENTITY_ROOTS:
        base = vault / top
        if not base.exists():
            continue
        for idf in base.rglob("_id.json"):
            root = idf.parent
            if root == vault or root in seen:
                continue
            try:
                kind = kind_of(root, vault)
                code = code_of(root)
            except (ValueError, OSError, json.JSONDecodeError):
                continue
            seen.add(str(root))
            out.append((root, kind, code))
    return out


def managed_markdown(entity_root: Path) -> list[Path]:
    """实体下所有需要前缀的 Markdown（排除 .git/.obsidian）。"""
    out = []
    for p in entity_root.rglob("*.md"):
        parts = set(p.parts)
        if ".git" in parts or ".obsidian" in parts:
            continue
        out.append(p)
    return sorted(out)


def disambiguated_name(path: Path, root: Path, kind: str, code: str) -> str:
    """实体内同构多份同名文档（如 wbs/boxes/*/doc.md、_workspace/<slot>/）编码消歧。"""
    logical = strip_prefix(path.name) if is_prefixed(path.name, kind, code) else path.name
    try:
        rel_parts = path.relative_to(root).parts
    except ValueError:
        return new_name(kind, code, logical)
    prefix = f"{prefix_of(kind)}{code}-"
    if len(rel_parts) >= 4 and rel_parts[0] == "wbs" and rel_parts[1] == "boxes":
        node_id = rel_parts[2]
        if logical == "doc.md":
            return f"{prefix}{node_id}-doc.md"
        if logical == f"{node_id}-doc.md":
            return f"{prefix}{logical}"
    if len(rel_parts) >= 3 and rel_parts[0] in ("_workspace", "fragments"):
        slot = rel_parts[1]
        if slot and not logical.startswith(f"{slot}-"):
            return f"{prefix}{slot}-{logical}"
    return f"{prefix}{logical}"


def resolve_read(path: Path, vault: Path) -> Path:
    """读侧：优先实体内消歧新名，其次 v6.0.0 通用新名，最后回退旧名。"""
    if path.suffix != ".md":
        return path
    root = entity_of(path, vault)
    if root is None:
        return path
    try:
        kind, code = kind_of(root, vault), code_of(root)
    except (ValueError, OSError, json.JSONDecodeError):
        return path
    if is_prefixed(path.name, kind, code) and path.exists():
        return path
    cand_dis = path.with_name(disambiguated_name(path, root, kind, code))
    if cand_dis.exists():
        return cand_dis
    cand_new = path.with_name(new_name(kind, code, path.name))
    if cand_new.exists():
        return cand_new
    return path


def resolve_write(path: Path, vault: Path) -> Path:
    """写侧：实体 Markdown 一律写唯一消歧新名；已带本实体前缀的现有文件原位写回。"""
    if path.suffix != ".md":
        return path
    root = entity_of(path, vault)
    if root is None:
        return path
    try:
        kind, code = kind_of(root, vault), code_of(root)
    except (ValueError, OSError, json.JSONDecodeError):
        return path
    if is_prefixed(path.name, kind, code) and path.exists():
        return path
    return path.with_name(disambiguated_name(path, root, kind, code))
