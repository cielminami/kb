"""模型原型（`prototype/`）：模型类型的唯一事实源。

`_identities/` 里记的是「谁在推理」，`prototype/` 记的是「这个模型是什么」——
特征、倾向、能力范围、消耗都在这里。生命体不复制这些属性，只引用。

身份 id 的形状是 `<model>@<harness>`，例如 `deepseek-v4.1-flash@example-agent`；
`@` 之前必须能在 `prototype/` 里找到同名文件。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

from . import frontmatter, fs

DIR = "prototype"
ENGINE_RE = re.compile(r"^(?P<model>[a-z0-9][a-z0-9._-]*)@(?P<harness>[a-z0-9][a-z0-9_]*)$")
LEGACY_RE = re.compile(r"^(?P<harness>[a-z0-9][a-z0-9_]*)[.](?P<model>[a-z0-9][a-z0-9._-]*)$")


def parse_engine(value: str) -> tuple[str, str, bool]:
    """返回 (model, harness, is_legacy)。两种写法都认，旧的 `harness.model` 标记为 legacy。"""
    v = str(value or "").strip()
    m = ENGINE_RE.match(v)
    if m:
        return m.group("model"), m.group("harness"), False
    m = LEGACY_RE.match(v)
    if m:
        return m.group("model"), m.group("harness"), True
    return "", "", False


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9._-]+", "-", str(s).lower()).strip("-")


def load(root: Path) -> dict[str, dict]:
    """{model_slug: meta}；同时把 aliases 索引进来，便于旧名解析。"""
    out: dict[str, dict] = {}
    d = root / DIR
    if not d.exists():
        return out
    for f in sorted(d.glob("*.md")):
        meta, body, _s, _e = frontmatter.parse(fs.read_text(f))
        slug = _norm(meta.get("model") or f.stem)
        meta["_path"] = f.relative_to(root).as_posix()
        meta["_body"] = body
        out[slug] = meta
        for a in (meta.get("aliases") or []):
            out.setdefault(_norm(a), meta)
    return out


def resolve(root: Path, engine: str) -> dict | None:
    """把任意写法的引擎串解析到原型条目；找不到返回 None。"""
    model, _harness, _legacy = parse_engine(engine)
    if not model:
        return None
    table = load(root)
    return table.get(_norm(model))


def problems(root: Path) -> tuple[list[str], list[str]]:
    """校验：身份引用的模型是否有原型、原型字段是否齐全。"""
    errors: list[str] = []
    warns: list[str] = []
    table = load(root)
    if not table:
        errors.append("prototype/ 不存在或为空：所有模型都没有事实源")
        return errors, warns
    seen = {}
    for key, meta in table.items():
        path = meta["_path"]
        if path in seen.values():
            continue
        seen[key] = path
        for field in ("model", "display", "capabilities", "traits", "tendencies", "cost"):
            if not meta.get(field):
                warns.append(f"{path}: 缺 {field}（影响下游取属性）")
        cost = meta.get("cost")
        if isinstance(cost, dict) and not any(str(v).strip() not in ("", "0", "待补")
                                             for v in cost.values()):
            warns.append(f"{path}: 消耗未填（cost 全为 0/待补）")

    ids = root / "_identities"
    if ids.exists():
        for f in sorted(ids.glob("*.md")):
            meta, _b, _s, _e = frontmatter.parse(fs.read_text(f))
            if str(meta.get("kind")) != "ai":
                continue
            model = str(meta.get("model") or "")
            if not model:
                errors.append(f"_identities/{f.name}: 缺 model 字段")
                continue
            if _norm(model) not in table:
                errors.append(f"_identities/{f.name}: 模型 {model} 没有原型（先建 prototype/{_norm(model)}.md）")
            iid = str(meta.get("id") or "")
            if iid and not ENGINE_RE.match(iid):
                warns.append(f"_identities/{f.name}: id 仍是旧形状 {iid}（应为 <model>@<harness>）")
    return errors, warns
