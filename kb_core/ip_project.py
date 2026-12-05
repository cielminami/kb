"""IP 主项（`ip-projects/`）：第 1 层。

三层结构是 v4.1 的核心：

    ip-projects/<ip>            IP 主项：通用开发原则、跨项目契约、跨项目聊天
      └ projects/<proj>         项目：本项目规则、项目级聊天
          └ sessions/<spec>         项目专员会话：一次工作对话

这一层回答「多个项目共用什么」。没有 IP 归属的项目，`ip_id` / `ip_slug` 为 null，
其余机制照常工作。
"""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from . import frontmatter, fs
from .config import IP_PROJECTS_DIR, SESSION_SCHEMA_VER, now_iso

UNIVERSAL = "00-universal.md"
LEGACY_PRINCIPLES = "00-principles.md"
SCOPED_DIR = "01-scoped"
CONTRACTS_DIR = "02-contracts"
LEGACY_CONTRACTS_DIR = "01-shared-contracts"
DECISIONS_DIR = "03-decisions"
WBS_VIEW = "04-wbs-structure.md"


def universal_path(root: Path) -> Path:
    """v7 规则书优先；未迁移的旧 IP 回退 00-principles（自动解析短码前缀）。"""
    new = fs.resolve_read(root / UNIVERSAL)
    if new.exists():
        return new
    return fs.resolve_read(root / LEGACY_PRINCIPLES)


def contracts_dir(root: Path) -> Path:
    new = root / CONTRACTS_DIR
    return new if new.exists() else root / LEGACY_CONTRACTS_DIR


def scoped_dir(root: Path) -> Path:
    return root / SCOPED_DIR


def scoped_files(root: Path, project: str | None = None) -> list[Path]:
    d = scoped_dir(root)
    if not d.exists():
        return []
    out = []
    for f in sorted(d.glob("*.md")):
        if project is None:
            out.append(f)
            continue
        try:
            meta, _, _, _ = frontmatter.parse(fs.read_text(f))
        except OSError:
            continue
        applies = meta.get("applies_to") or []
        if isinstance(applies, str):
            applies = [applies]
        names = {str(x) for x in applies}
        if "all" in names or project in names:
            out.append(f)
    return out


def _now() -> str:
    return now_iso()


def _read_conf(path: Path) -> tuple[dict, str, dict, list]:
    if not path.exists():
        return {}, "", {}, []
    return frontmatter.parse(fs.read_text(path))


def init_ip_project(vault: Path, slug: str, *, title: str, creator: str) -> Path:
    """建 IP 主项全套骨架。已存在则报错，不覆盖。"""
    root = vault / IP_PROJECTS_DIR / slug
    if (root / "_project.yaml").exists():
        raise FileExistsError(f"IP 主项已存在：{slug}")
    root.mkdir(parents=True, exist_ok=True)
    for sub in (SCOPED_DIR, CONTRACTS_DIR, DECISIONS_DIR):
        (root / sub).mkdir(exist_ok=True)
    (root / "chat").mkdir(exist_ok=True)

    now = _now()
    fs.write_text(root / "_id.json",
                  json.dumps({"id": str(uuid.uuid4()), "created": now, "creator": creator},
                             ensure_ascii=False, indent=1) + "\n")
    meta = {"type": "ip-project", "kind": "ip", "slug": slug,
            "title": title or slug, "projects": [], "links": [],
            "created": now, "creator": creator}
    fs.write_text(root / "_project.yaml", frontmatter.dump(meta, ""))
    fs.write_text(root / UNIVERSAL, frontmatter.dump(
        {"type": "universal-rules", "ip_slug": slug, "updated": now, "updated_by": creator},
        "\n".join([f"# {title or slug} · 永久通用规则", "",
                   "## 1. 所有项目共同遵守", "", "（待补）", "",
                   "## 2. 跨项目接口约定", "", "（待补）", ""])))
    fs.write_text(root / WBS_VIEW,
                  "# WBS 归属视图\n\n> 由 `kb ip sync` 生成，勿手改。\n")
    for name, body in (("index.md", f"# {title or slug}\n\n> 由 kb index 生成。\n"),
                       ("links.md", "# 关联\n\n> 由 kb links 生成。\n")):
        fs.write_text(root / name, body)
    fs.write_text(root / "chat" / "summary.md", frontmatter.dump(
        {"type": "chat-summary", "scope": f"ip:{slug}", "updated": now,
         "synced_upto_seq": 0}, f"# 跨项目讨论 · {title or slug}\n\n（待补）\n"))
    (root / "chat" / "_dialog.jsonl").write_bytes(b"")
    fs.write_text(root / "chat" / "_watermarks.json",
                  json.dumps({"schema_ver": SESSION_SCHEMA_VER, "scope": f"ip:{slug}", "status": "active",
                              "max_turns": 20, "turn_count": 0, "actors": {}},
                             ensure_ascii=False, indent=1) + "\n")
    return root


def bind_project_to_ip(vault: Path, project_slug: str, ip_slug: str) -> dict:
    """双向绑定：IP 的 projects 列表 ↔ 项目的 ip_id/ip_slug。两边都必须有 _id.json。"""
    ip_root = vault / IP_PROJECTS_DIR / ip_slug
    proj_root = vault / "projects" / project_slug
    if not (ip_root / "_project.yaml").exists():
        raise FileNotFoundError(f"没有这个 IP 主项：{ip_slug}")
    if not (proj_root / "_project.yaml").exists():
        raise FileNotFoundError(f"没有这个项目：{project_slug}")
    ip_id_rec = json.loads((ip_root / "_id.json").read_text(encoding="utf-8")) \
        if (ip_root / "_id.json").exists() else {}
    proj_id_rec = json.loads((proj_root / "_id.json").read_text(encoding="utf-8")) \
        if (proj_root / "_id.json").exists() else {}
    if not ip_id_rec.get("id") or not proj_id_rec.get("id"):
        raise ValueError("双方都必须有 _id.json（缺失先跑 kb id --create）")

    meta, body, styles, extra = _read_conf(ip_root / "_project.yaml")
    projs = [str(x) for x in (meta.get("projects") or [])]
    if proj_id_rec["id"] not in projs:
        projs.append(proj_id_rec["id"])
    meta["projects"] = projs
    fs.write_text(ip_root / "_project.yaml", frontmatter.dump(meta, body, styles, extra))

    pmeta, pbody, pstyles, pextra = _read_conf(proj_root / "_project.yaml")
    pmeta["ip_id"] = ip_id_rec["id"]
    pmeta["ip_slug"] = ip_slug
    fs.write_text(proj_root / "_project.yaml",
                  frontmatter.dump(pmeta, pbody, pstyles, pextra))
    return {"ip_id": ip_id_rec["id"], "project_id": proj_id_rec["id"],
            "ip_slug": ip_slug, "project_slug": project_slug}


def list_ip_projects(vault: Path) -> list[dict]:
    out = []
    root = vault / IP_PROJECTS_DIR
    if not root.exists():
        return out
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        meta, _, _, _ = _read_conf(d / "_project.yaml")
        rec = {}
        if (d / "_id.json").exists():
            try:
                rec = json.loads((d / "_id.json").read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                rec = {}
        out.append({"slug": meta.get("slug") or d.name,
                    "title": meta.get("title") or d.name,
                    "ip_id": rec.get("id", ""),
                    "projects": [str(x) for x in (meta.get("projects") or [])]})
    return out


def project_ip(vault: Path, project_slug: str) -> tuple[str | None, str | None]:
    meta, _, _, _ = _read_conf(vault / "projects" / project_slug / "_project.yaml")
    ip_id, ip_slug = meta.get("ip_id"), meta.get("ip_slug")
    return (str(ip_id) if ip_id else None, str(ip_slug) if ip_slug else None)


def resolve_chat_dir(vault: Path, scope: str) -> Path:
    """scope 形如 `ip:<slug>` / `project:<slug>` / `topic:<slug>`。"""
    kind, _, name = str(scope).partition(":")
    if not name:
        raise ValueError(f"scope 格式应为 <类型>:<名字>，收到 {scope!r}")
    if kind == "ip":
        return vault / IP_PROJECTS_DIR / name / "chat"
    if kind == "project":
        return vault / "projects" / name / "chat"
    if kind == "topic":
        return vault / "ai-chat" / name / "talk"
    if kind == "specialist":
        proj, _, spec = name.partition("/")
        if not spec:
            raise ValueError(f"specialist scope 应为 specialist:<项目>/<专员>，收到 {scope!r}")
        # 会话统一在扁平池 sessions/<slug>
        flat = vault / "sessions" / spec
        if not flat.is_dir():
            raise ValueError(f"会话不存在：sessions/{spec}")
        return flat
    raise ValueError(f"未知 scope 类型 {kind!r}（可用 ip / project / topic / specialist）")


def ensure_chat_dir(vault: Path, scope: str) -> Path:
    """取聊天目录，缺骨架就补（幂等）。"""
    d = resolve_chat_dir(vault, scope)
    d.mkdir(parents=True, exist_ok=True)
    if not (d / "_dialog.jsonl").exists():
        (d / "_dialog.jsonl").write_bytes(b"")
    if not (d / "_watermarks.json").exists():
        fs.write_text(d / "_watermarks.json",
                      json.dumps({"schema_ver": SESSION_SCHEMA_VER, "scope": scope, "status": "active",
                                  "max_turns": 20, "turn_count": 0, "actors": {}},
                                 ensure_ascii=False, indent=1) + "\n")
    return d


def chat_problems(vault: Path) -> list[str]:
    """IP / 项目两级 chat 的体检：坏行、seq 断裂、摘要滞后与矛盾。"""
    from . import session as _session
    problems: list[str] = []
    roots = [vault / IP_PROJECTS_DIR, vault / "projects"]
    for root in roots:
        if not root.exists():
            continue
        for jl in sorted(root.glob("*/chat/_dialog.jsonl")):
            rel = jl.relative_to(vault).as_posix()
            recs, errs = fs.read_jsonl(jl)
            if errs:
                problems.append(f"{rel}: {len(errs)} 行无法解析（首个第 {errs[0][0]} 行）")
                continue
            for i, r in enumerate(recs, 1):
                if int(r.get("seq", -1)) != i:
                    problems.append(f"{rel}: seq 不连续（第 {i} 行是 {r.get('seq')}）")
                    break
            if not recs:
                continue
            s = fs.resolve_read(jl.parent / "summary.md")
            if not s.exists():
                problems.append(f"{rel}: 有 {len(recs)} 轮但没有 summary.md")
                continue
            smeta, _, _st, _ex = frontmatter.parse(fs.read_text(s))
            synced = int(smeta.get("synced_upto_seq") or 0)
            facts = _session.extract_auto_facts(recs)
            if facts["latest_seq"] > synced:
                problems.append(f"{s.relative_to(vault).as_posix()}: 滞后——"
                                f"水下 {facts['latest_seq']} 轮，只同步到 {synced}")
            if facts["has_open_errors"] and str(smeta.get("status") or "") in ("done", "archived"):
                problems.append(f"{s.relative_to(vault).as_posix()}: 矛盾——水下有错，summary 标了 done")
    return problems


def binding_problems(vault: Path) -> list[str]:
    """IP ↔ 项目双向绑定一致性。"""
    problems: list[str] = []
    ips = list_ip_projects(vault)
    by_id = {i["ip_id"]: i for i in ips if i["ip_id"]}
    for proj_dir in sorted((vault / "projects").glob("*/_project.yaml")):
        slug = proj_dir.parent.name
        meta, _, _, _ = frontmatter.parse(fs.read_text(proj_dir))
        ip_id = str(meta.get("ip_id") or "")
        ip_slug = str(meta.get("ip_slug") or "")
        if not ip_id and not ip_slug:
            continue
        if ip_id and ip_id not in by_id:
            problems.append(f"projects/{slug}: ip_id {ip_id[:8]} 不存在对应的 IP 主项")
            continue
        ip = by_id.get(ip_id)
        if ip and str(meta.get("ip_slug")) != ip["slug"]:
            problems.append(f"projects/{slug}: ip_slug {meta.get('ip_slug')!r} 与 IP 主项 {ip['slug']!r} 不一致")
        # 反向：项目挂在 IP 下，但 IP 的 projects 列表没收录它（单侧绑定）
        if ip:
            try:
                pid = json.loads((proj_dir.parent / "_id.json").read_text(encoding="utf-8")).get("id")
            except (OSError, json.JSONDecodeError):
                pid = None
            if pid and pid not in (ip.get("projects") or []):
                problems.append(f"projects/{slug}: 挂在 IP {ip['slug']} 下，"
                                f"但未被 IP 的 projects 列表收录（单侧绑定）")
        rec = {}
        if (proj_dir.parent / "_id.json").exists():
            try:
                rec = json.loads((proj_dir.parent / "_id.json").read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                rec = {}
        if ip and rec.get("id") and rec["id"] not in ip["projects"]:
            problems.append(f"projects/{slug}: 未列入 ip-projects/{ip['slug']}/_project.yaml 的 projects")
    return problems
