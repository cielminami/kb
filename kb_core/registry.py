"""身份注册表：加载、三层校验、结构哈希、规范化发言名。

三层校验缺一层都会漏：
1. 形状 —— id 的字符集与结构
2. 语义 —— id 必须等于 harness + "." + 规整后的 model
3. 存在 —— 没登记过就不能发言、不能认领槽位
只做第 1 层会放过「形状合法、语义荒谬」的串。
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path

from . import frontmatter
from . import fs
from . import names as _names
from .config import ctx

_ID_V5 = re.compile(r"^[a-z0-9][a-z0-9._-]*@[a-z0-9][a-z0-9_]*$")
ID_V5_RE = _ID_V5
STRUCT_FIELDS = ("id", "harness", "model", "owner", "created",
                 "legacy_names", "reserved_speakers")

ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]*\.[a-z0-9][a-z0-9-]*$")
_SEG = re.compile(r"[^a-z0-9-]+")


@dataclass
class Identity:
    iid: str
    path: Path
    meta: dict
    body: str


def norm_model(model: str) -> str:
    """模型名规整：小写；点、空格、下划线一律转连字符。

    id 里只允许一个点（分隔 harness 与 model），所以 model 自身不能带点：
    `deepseek-4.1` → `deepseek-4-1`，否则 id 会出现两个点。
    """
    s = _SEG.sub("-", str(model).strip().lower())
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("-.")


def norm_model_v5(model: str) -> str:
    """v5 的模型名规整：**分隔符用下划线，连字符一律折成下划线**。

    原因：有些模型名本身带连字符（`example-model-3`），如果 id 也用连字符分隔，
    `kimi-k3_1_pro` 这种串就分不清哪些是名字、哪些是分隔。点号保留（版本号要它），
    下划线独占分隔位，就没有歧义了。
    """
    # 连字符保留：`example-model-2`、`example-model-3` 里的连字符是名字的一部分，不是分隔符。
    # 真正的分隔符是 `@`，所以名字内部用什么都不影响解析。
    s = re.sub(r"[^a-z0-9._-]+", "_", str(model).strip().lower())
    s = re.sub(r"_{2,}", "_", s)
    s = re.sub(r"-{2,}", "-", s)
    return s.strip("_.-")


def expected_id(harness: str, model: str) -> str:
    """v5：id = <model>@<harness>。旧形状 <harness>.<model> 仍可读，但会提示迁移。"""
    return f"{norm_model_v5(model)}@{norm_model_v5(harness).replace('.', '-')}"


def legacy_expected_id(harness: str, model: str) -> str:
    return f"{norm_model(harness)}.{norm_model(model)}"


def struct_digest(meta: dict) -> str:
    blob = json.dumps({k: meta.get(k) for k in STRUCT_FIELDS},
                      sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(blob.encode("utf-8")).hexdigest()


def load() -> dict[str, Identity]:
    """扫 _identities/ 下全部 type: identity 的文件。文件名即 id 的兜底。"""
    root = ctx().identities
    out: dict[str, Identity] = {}
    if not root.exists():
        return out
    for f in sorted(root.glob("*.md")):
        meta, body, _, _ = frontmatter.parse(f.read_text(encoding="utf-8"))
        if meta.get("type") != "identity":
            continue
        iid = str(meta.get("id") or f.stem)
        out[iid] = Identity(iid=iid, path=f, meta=meta, body=body)
    return out


def _aliases(reg: dict[str, Identity]) -> dict[str, list[str]]:
    """短名 → 可能的 id 列表。别名重复时值会有多个，供报错用。"""
    table: dict[str, list[str]] = {}
    for iid, rec in reg.items():
        names = {iid, rec.path.stem, rec.meta.get("model_display") or ""}
        for a in rec.meta.get("legacy_names") or []:
            names.add(str(a))
        names.discard("")
        for n in names:
            table.setdefault(n, []).append(iid)
    return table


def canonical(name: str, reg: dict[str, Identity] | None = None) -> str:
    """把任意写法解析成规范 id；解析不到原样返回（软降级期）。"""
    reg = reg if reg is not None else load()
    name = str(name).strip()
    if name in reg:
        return name

    for iid, rec in reg.items():
        if rec.meta.get("kind") == "human":
            reserved = rec.meta.get("reserved_speakers") or []
            if name in [str(x) for x in reserved]:
                return iid

    hits = _aliases(reg).get(name) or []
    if len(hits) == 1:
        return hits[0]
    folded = norm_model(name)
    for iid in reg:
        if norm_model(iid) == folded:
            return iid
    return name


def alias_map(reg: dict[str, Identity] | None = None) -> dict[str, str]:
    """{别名: 规范 id}。重复别名不进入（由 problems() 报错），避免静默取其中一个。"""
    reg = reg if reg is not None else load()
    out: dict[str, str] = {}
    for iid, rec in reg.items():
        out[iid] = iid
        for key in ("legacy_names", "reserved_speakers"):
            vals = rec.meta.get(key) or []
            if isinstance(vals, str):
                vals = [vals]
            for v in vals:
                name = str(v).strip()
                if name and name not in out:
                    out[name] = iid
    return out


def problems() -> tuple[list[str], list[str]]:
    """返回 (错误, 提示)。错误会让 doctor 标红，提示只记录。"""
    errors: list[str] = []
    warns: list[str] = []
    reg = load()
    if not reg:
        errors.append("没有找到任何身份证（_identities/ 为空）")
        return errors, warns

    for iid, rec in reg.items():
        kind = str(rec.meta.get("kind") or "ai")

        # 层 1：形状
        if kind == "ai" and not (ID_RE.match(iid) or _ID_V5.match(iid)):
            errors.append(f"{iid}: id 形状不合法（要求 <model>@<harness>，小写字母数字连字符）")
        if rec.path.stem != iid:
            warns.append(f"{iid}: 文件名 {rec.path.stem}.md 与 id 不一致（建议同名）")

        # 层 2：语义
        if kind == "ai":
            h, m = str(rec.meta.get("harness") or ""), str(rec.meta.get("model") or "")
            want = expected_id(h, m)
            if iid == legacy_expected_id(h, m):
                warns.append(f"{iid}: 仍是旧形状 <harness>.<model>（建议跑 migrate_v5_prototype）")
            elif iid != want:
                errors.append(f"{iid}: id 与 harness/model 推不出的一致值 {want} 不符")
        if not rec.meta.get("status"):
            warns.append(f"{iid}: 缺 status 字段")

        # 层 3：存在性（发言名是否登记过）由调用方按需查 canonical()
        ver = rec.meta.get("version")
        if ver is None:
            warns.append(f"{iid}: 缺 version 字段，正文改动无法判漂移")

    # 别名唯一性
    alias: dict[str, list[str]] = {}
    for iid, rec in reg.items():
        for a in rec.meta.get("legacy_names") or []:
            alias.setdefault(str(a), []).append(iid)
    for a, owners in alias.items():
        if len(owners) > 1:
            errors.append(f"别名 {a} 同时声明给了 {'、'.join(owners)}，迁移归属会错")

    return errors, warns


# ---------------------------------------------------------------- v4：生命体不可变

_SUBJECT_MEMORY_RE = _names.SUBJECT_MEMORY_RE


def check_persona_immutability(vault: Path, changed_paths: list[str]) -> list[str]:
    """提交涉及身份档案时：不可改/删不可变字段，version 必须递增。

    `_subjects/<slug>/sub-<code>-memory.md` 是工具生成的记忆索引，不是身份档案，
    不参与 version/subject_digest 校验（生成器按设计不写这两个字段）。

    返回问题列表；空表示通过。
    """
    import subprocess

    from . import persona as _persona
    from .config import PERSONA_IMMUTABLE_FIELDS, SUBJECT_IMMUTABLE_FIELDS

    problems: list[str] = []
    targets = [p for p in changed_paths
               if p.startswith(("_personas/", "_subjects/")) and p.endswith(".md")
               and not _SUBJECT_MEMORY_RE.match(p)]
    if not targets:
        return problems

    git_dir = ctx().git_dir
    for rel in targets:
        cur = vault / rel
        try:
            old_text = subprocess.run(
                ["git", f"--git-dir={git_dir}", f"--work-tree={vault}",
                 "show", f"HEAD:{rel}"],
                capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
        except Exception:
            old_text = ""
        if not old_text.strip():
            continue  # 新增档案，走 create 的校验
        if not cur.exists():
            problems.append(f"{rel}: 生命体档案被删除（不可删，只能置 retired）")
            continue
        old_meta, _, _s, _e = frontmatter.parse(old_text)
        new_meta, _, _s2, _e2 = frontmatter.parse(fs.read_text(cur))
        is_subject = rel.startswith("_subjects/")
        fields = SUBJECT_IMMUTABLE_FIELDS if is_subject else PERSONA_IMMUTABLE_FIELDS
        for k in fields:
            if str(old_meta.get(k)) != str(new_meta.get(k)):
                problems.append(f"{rel}: 不可变字段 {k} 被改（{old_meta.get(k)} → {new_meta.get(k)}）")
        try:
            old_v, new_v = int(old_meta.get("version") or 0), int(new_meta.get("version") or 0)
            if new_v <= old_v:
                problems.append(f"{rel}: version 必须递增（{old_v} → {new_v}）")
        except (TypeError, ValueError):
            problems.append(f"{rel}: version 不是整数")
        if is_subject:
            want = _persona.compute_subject_digest(new_meta)
            if str(new_meta.get("subject_digest") or "") != want:
                problems.append(f"{rel}: subject_digest 不匹配（应为 {want[:8]}）")
        else:
            want = _persona.compute_persona_digest(new_meta)
            if str(new_meta.get("persona_digest") or "") != want:
                problems.append(f"{rel}: persona_digest 不匹配（应为 {want[:8]}）")
    return problems


def resolve_id(raw: str, reg: dict | None = None) -> str:
    """把任意写法（新 id / 旧 id / 文件名 / legacy_names / slots）解析成现行 id。

    v5 改名后到处都在用旧串：`example-agent.glm-5-3` → `glm-5.3@example-agent`。
    这一层保证旧调用不炸，同时不改调用方的代码。
    """
    key = str(raw or "").strip()
    if not key:
        return ""
    table = reg if reg is not None else load()
    if key in table:
        return key
    low = key.lower()
    if low in table:
        return low
    for iid, rec in table.items():
        meta = rec["meta"] if isinstance(rec, dict) else getattr(rec, "meta", {})
        names = [str(x) for x in (meta.get("legacy_names") or [])]
        if low in [n.lower() for n in names]:
            return iid
        if str(meta.get("model") or "").lower() == low:
            return iid
    return key
