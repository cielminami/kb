"""AI 生命体档案（`_personas/`）。

v4 把「推理引擎/客户端来源」与「连续生命身份」拆开：
- `_identities/<harness>.<model>.md` 是**谁来推理**（引擎身份，已有）
- `_personas/<slug>.md` 是**谁在活着**（生命体，本模块）

一个生命体固定一个 `life_id`（UUID4），可更换 `current_engine`，换引擎不改生命。
`persona_digest` 只覆盖四个不可变字段，改名字、改权限、换引擎都不会破坏它；
改 `life_id` / `slug` / `created` / `creator` 就会被拒。
"""
from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from . import frontmatter, fs
from . import names as _names
from .config import (ID_FILE, IP_PROJECTS_DIR, PERSONAS_DIR, PERSONA_IMMUTABLE_FIELDS,
                     PERSONA_SLUG_RE, PROJECT_CONF, SUBJECTS_DIR, UUID4_RE,
                     VALID_PERSONA_STATUS, VALID_WORLD_ROLES, SUBJECT_IMMUTABLE_FIELDS,
                     account_domain, now_iso)

REQUIRED = ("type", "life_id", "slug", "name", "world_role", "status",
            "current_engine", "mail_account", "allowed_projects", "write_slots",
            "created", "updated", "creator", "version", "persona_digest")
# v4.1 新增字段：老档案缺它也能读（默认空列表），不参与 persona_digest
OPTIONAL_V41 = ("allowed_ips",)


@dataclass
class PersonaRecord:
    path: Path
    meta: dict
    body: str

    @property
    def slug(self) -> str:
        return str(self.meta.get("slug") or self.path.stem)

    @property
    def life_id(self) -> str:
        return str(self.meta.get("life_id") or "")

    @property
    def name(self) -> str:
        return str(self.meta.get("name") or self.slug)

    @property
    def engine(self) -> str:
        return str(self.meta.get("current_engine") or "")

    @property
    def status(self) -> str:
        return str(self.meta.get("status") or "active")

    @property
    def allowed_projects(self) -> list[str]:
        return [str(x) for x in (self.meta.get("allowed_projects") or [])]

    @property
    def allowed_ips(self) -> list[str]:
        return [str(x) for x in (self.meta.get("allowed_ips") or [])]

    @property
    def write_slots(self) -> list[str]:
        return [str(x) for x in (self.meta.get("write_slots") or [])]

    @property
    def mail_enabled(self) -> bool:
        return str(self.meta.get("mail") or "enabled") != "disabled"

    def rel(self, vault: Path) -> str:
        return self.path.relative_to(vault).as_posix()


_VAULT_HINT: list = []


def _vault_of(rec: "PersonaRecord"):
    try:
        return rec.path.parent.parent
    except Exception:
        return None


def _ip_id_of(vault: Path | None, slug: str) -> str:
    """按路径自己去查 IP 的 id，不信调用方传来的值（传错了就会放行越权）。"""
    if not vault:
        return ""
    f = vault / IP_PROJECTS_DIR / slug / ID_FILE
    if not f.exists():
        return ""
    try:
        return str(json.loads(f.read_text(encoding="utf-8")).get("id") or "")
    except json.JSONDecodeError:
        return ""


def compute_subject_digest(fm: dict) -> str:
    return fs.canonical_sha1({k: fm.get(k) for k in SUBJECT_IMMUTABLE_FIELDS})


def compute_persona_digest(fm: dict) -> str:
    # mail 是后加的人格权利字段：缺失时按默认 enabled 处理，但不进入旧档案的 digest，
    # 避免升级时全库 digest 失效；显式写入后才纳入完整性保护。
    keys = [k for k in PERSONA_IMMUTABLE_FIELDS if k != "mail" or "mail" in fm]
    obj = {k: fm.get(k) for k in keys}
    return fs.canonical_sha1(obj)


def _now() -> str:
    return now_iso()


def _parse(path: Path) -> PersonaRecord:
    meta, body, _styles, _extra = frontmatter.parse(fs.read_text(path))
    return PersonaRecord(path=path, meta=meta, body=body)


def list_personas(vault: Path) -> list[PersonaRecord]:
    # v8 双读：_subjects 优先，_personas 作为迁移期回退；同 slug 只保留新档。
    by_slug: dict[str, PersonaRecord] = {}
    for dirname in (PERSONAS_DIR, SUBJECTS_DIR):
        d = vault / dirname
        if not d.exists():
            continue
        for p in sorted(d.glob("*.md")):
            try:
                rec = _parse(p)
            except Exception:
                continue
            by_slug[rec.slug] = rec
    return [by_slug[k] for k in sorted(by_slug)]


def load_persona(vault: Path, slug_or_life_id: str) -> PersonaRecord:
    key = str(slug_or_life_id).strip()
    for rec in list_personas(vault):
        if rec.slug == key or rec.life_id == key:
            return rec
    raise FileNotFoundError(f"找不到生命体：{key}")


def problems(vault: Path, identity_ids: set[str] | None = None) -> tuple[list[str], list[str]]:
    """体检：返回 (errors, warnings)。身份互证由调用方传 identity_ids 启用。"""
    errors: list[str] = []
    warns: list[str] = []
    seen_life: dict[str, str] = {}
    seen_slug: dict[str, str] = {}
    subject_required = ("type", "life_id", "slug", "name", "world_role", "status",
                        "mail", "mail_account", "allowed_projects", "write_slots",
                        "created", "updated", "creator", "version")
    for rec in list_personas(vault):
        rel = rec.rel(vault)
        m = rec.meta
        is_subject = str(m.get("type") or "") == "subject"
        for k in (subject_required if is_subject else REQUIRED):
            if k not in m:
                errors.append(f"{rel}: 缺字段 {k}")
        slug = rec.slug
        if not PERSONA_SLUG_RE.match(slug):
            errors.append(f"{rel}: slug 不合规（{slug}）")
        if is_subject:
            code = _names.subject_code(rec.life_id)
            if rec.path.name != f"sub-{code}-{slug}.md":
                errors.append(f"{rel}: SI 文件名应为 sub-{code}-{slug}.md")
        elif rec.path.stem != slug:
            errors.append(f"{rel}: slug 与文件名不一致（{slug}）")
        lid = rec.life_id
        if not UUID4_RE.match(lid):
            errors.append(f"{rel}: life_id 不是合法 UUID4（{lid}）")
        if lid in seen_life:
            errors.append(f"{rel}: life_id 与 {seen_life[lid]} 重复")
        seen_life[lid] = rel
        if slug in seen_slug:
            errors.append(f"{rel}: slug 与 {seen_slug[slug]} 重复")
        seen_slug[slug] = rel
        if is_subject:
            want = compute_subject_digest(m)
            if str(m.get("subject_digest") or "") != want:
                errors.append(f"{rel}: subject_digest 不匹配（应为 {want[:8]}）")
        else:
            want = compute_persona_digest(m)
            if str(m.get("persona_digest") or "") != want:
                errors.append(f"{rel}: persona_digest 不匹配（应为 {want[:8]}）")
        if rec.status not in VALID_PERSONA_STATUS:
            errors.append(f"{rel}: status 非法（{rec.status}）")
        if str(m.get("world_role")) not in VALID_WORLD_ROLES:
            warns.append(f"{rel}: world_role 不在约定集合内（{m.get('world_role')}）")
        if str(m.get("mail") or "enabled") not in ("enabled", "disabled"):
            errors.append(f"{rel}: mail 字段非法（{m.get('mail')}，应为 enabled/disabled）")
        if not is_subject:
            eng = rec.engine
            if eng and eng != "_unbound" and identity_ids is not None and eng not in identity_ids:
                errors.append(f"{rel}: current_engine {eng} 不在 _identities/")
        if not str(m.get("mail_account") or "").strip():
            errors.append(f"{rel}: 缺显式 mail_account")
        if not str(m.get("name") or "").strip():
            warns.append(f"{rel}: name 为空")
    return errors, warns


def _existing_stems(vault: Path) -> set[str]:
    out = set()
    for p in vault.rglob("*.md"):
        if ".obsidian" in p.parts or p.parts[-2:-1] == (PERSONAS_DIR,):
            continue
        out.add(p.stem)
    return out


def create_persona(vault: Path, *, slug: str, name: str, engine: str,
                   world_role: str = "staff", allowed_projects: list[str] | None = None,
                   write_slots: list[str] | None = None, creator: str = "_human",
                   allowed_ips: list[str] | None = None,
                   body: str | None = None) -> PersonaRecord:
    slug = str(slug).strip()
    if not PERSONA_SLUG_RE.match(slug):
        raise ValueError(f"slug 不合规：{slug}（要求 {PERSONA_SLUG_RE.pattern}）")
    if world_role not in VALID_WORLD_ROLES:
        raise ValueError(f"world_role 非法：{world_role}（可选 {', '.join(VALID_WORLD_ROLES)}）")
    d = vault / SUBJECTS_DIR
    d.mkdir(parents=True, exist_ok=True)
    if (vault / PERSONAS_DIR / f"{slug}.md").exists() or list(d.glob(f"sub-*-{slug}.md")):
        raise FileExistsError(f"生命体已存在：{slug}")
    # 全库重名会让 [[slug]] 在 Obsidian 里歧义
    if slug in _existing_stems(vault):
        raise ValueError(f"全库已有同名文件 {slug}.md，会让 [[{slug}]] 产生歧义")

    now = _now()
    life_id = str(uuid.uuid4())
    code = _names.subject_code(life_id)
    path = d / f"sub-{code}-{slug}.md"
    meta = {
        "type": "subject",
        "life_id": life_id,
        "slug": slug,
        "name": name or slug,
        "world_role": world_role,
        "status": "active",
        "mail": "enabled",
        "mail_account": f"{slug}@{engine.split('@', 1)[1]}.{account_domain()}" if "@" in engine else f"{slug}@unknown.{account_domain()}",
        "allowed_projects": allowed_projects or [],
        "write_slots": write_slots or [],
        "allowed_ips": allowed_ips or [],
        "subject_code": code,
        "created": now,
        "updated": now,
        "creator": creator,
        "version": 1,
    }
    meta["subject_digest"] = compute_subject_digest(meta)
    body_text = body or "\n".join([
        "## 人格与设定", "", "（待补）", "",
        "## 长期记忆索引", "", "（待补）", "",
        "## 近期经历摘要", "", "（待补）", "",
    ])
    fs.write_text(path, frontmatter.dump(meta, body_text))
    mem = d / slug / f"sub-{code}-memory.md"
    mem.parent.mkdir(parents=True, exist_ok=True)
    mem.write_text(frontmatter.dump({
        "type": "subject-memory", "subject": slug, "subject_code": code,
        "life_id": life_id, "updated": now, "updated_by": creator,
    }, f"# {name or slug} · 长期记忆索引\n\n## 记忆碎片\n\n| 会话 | 标题 | 思维模型 | 状态 |\n|---|---|---|---|\n"),
        encoding="utf-8", newline="\n")
    return PersonaRecord(path=path, meta=meta, body=body_text)


def update_engine(rec: PersonaRecord, engine: str, by: str) -> PersonaRecord:
    """换引擎：不改 life_id，version +1。v8 起 SI 不再绑定模型。"""
    if SUBJECTS_DIR in rec.path.parts:
        raise ValueError("v8 主体身份不再绑定思维模型；请为会话选择 thinking_model")
    meta = dict(rec.meta)
    meta["current_engine"] = engine
    meta["updated"] = _now()
    meta["version"] = int(meta.get("version") or 0) + 1
    # 换引擎属于不可变字段变更，必须重算 persona_digest，否则全库体检立刻打红
    meta["persona_digest"] = compute_persona_digest(meta)
    fs.write_text(rec.path, frontmatter.dump(meta, rec.body))
    return _parse(rec.path)


# ---------------------------------------------------------------- 权限

def granted_projects(rec: PersonaRecord, vault: Path | None = None) -> set[str]:
    """生命体被授权的项目 slug 集合（写入域继承的根）。

    两个来源：`write_slots` 的 `<项目>:<槽位>` 前缀，以及 `allowed_projects` 里的项目 UUID。
    继承规则（008 §8）：拿到项目即拥有其下所有子目录与专员目录；子级授权不向上扩。
    """
    out: set[str] = set()
    if "*" in rec.allowed_projects:
        out.add("*")      # 只认项目通配；IP 通配不等于全库项目写权
    for ws in (rec.meta.get("write_slots") or []):
        ws = str(ws)
        if ":" in ws:
            out.add(ws.split(":", 1)[0])
    root = vault or _vault_of(rec)
    if root and rec.allowed_projects:
        for f in (root / "projects").glob("*/_id.json"):
            try:
                pid = json.loads(fs.read_text(f)).get("id")
            except (json.JSONDecodeError, OSError):
                continue
            if pid and pid in rec.allowed_projects:
                out.add(f.parent.name)
    return out


def own_paths(rec: PersonaRecord) -> set[str]:
    code = _names.subject_code(rec.life_id)
    return {
        f"_personas/{rec.slug}.md",
        f"_subjects/sub-{code}-{rec.slug}.md",
        f"_subjects/{rec.slug}/sub-{code}-memory.md",
    }


def _own_mail_prefix(rec: PersonaRecord) -> str:
    """本人邮箱目录前缀：mail/<slug>@<harness>.（账号 = <slug>@<harness>.<domain>）。"""
    account = str(rec.meta.get("mail_account") or "").strip().strip('"')
    if not account:
        eng = rec.engine
        harness = eng.split("@", 1)[1] if "@" in eng else "unknown"
        account = f"{rec.slug}@{harness}.{account_domain()}"
    return f"mail/{account}/"


def _is_own_session_path(rec: PersonaRecord, rel_path: str) -> bool:
    """顾问的唯一写例外：路径落在他本人创建的会话目录里。

    判定顺序与 K5 一致：conf 里的 persona_slug/creator 优先；老会话没写归属
    时退回目录名词元，不追溯、不放宽。
    """
    m = re.match(r"^sessions/([^/]+)/", rel_path)
    if not m:
        return False
    root = _vault_of(rec)
    d = m.group(1)
    conf = (root / "sessions" / d / PROJECT_CONF) if root else None
    owner_slug = creator = ""
    if conf and conf.exists():
        try:
            meta, _b, _s, _e = frontmatter.parse(fs.read_text(conf))
            owner_slug = str(meta.get("persona_slug") or "")
            creator = str(meta.get("creator") or "")
        except Exception:
            pass
    if owner_slug or creator:
        return rec.slug in (owner_slug, creator)
    return d == rec.slug or rec.slug in d.split("-")


def check_persona_permission(rec: PersonaRecord, *, project_id: str | None,
                             rel_path: str, mode: str,
                             ip_id: str | None = None) -> tuple[bool, str]:
    """返回 (是否放行, 原因)。mode 为 read / write。

    读：全库可读（含 "*"）或项目在白名单；写：只认自己的 write_slots 与自己参与的会话/话题。
    两者都禁改 `_identities/`、别的 `_personas/`、`_id.json`。
    """
    p = rel_path.replace("\\", "/").lstrip("./")
    if mode not in ("read", "write"):
        return False, f"未知模式 {mode}"

    own = own_paths(rec)

    # 邮件是人格权利，不是项目写权限：先于职务判定。
    # 默认 enabled；只有主人可通过 `kb persona mail --disable` 显式限制。
    if p.startswith("mail/"):
        if not rec.mail_enabled:
            return False, "邮件权已被主人限制"
        if p.startswith(_own_mail_prefix(rec)):
            return True, ""
        return False, "只能操作本人邮箱"

    # v5.16：顾问（advisor）全局只读；唯一写例外是本人会话记录。
    # 这一档必须先判，否则会被下面的会话/项目继承分支提前放行。
    if str(rec.meta.get("world_role") or "") == "advisor":
        if mode == "read":
            return True, ""
        if p.endswith(ID_FILE):
            return False, "_id.json 整份只读"
        if _is_own_session_path(rec, p):
            return True, ""
        return False, "顾问为全局只读，只能写本人会话记录"

    # 读模式先判定：读不改变任何东西，不该被「写红线」顺手拦掉
    # （2026-11-26 审计 P1-4：原先 read 分支被上面三条写红线提前 return，成了死代码）
    if mode == "read":
        if p.startswith(("_personas/", "_meta/", "_identities/")):
            return True, ""
        if p in own or p.startswith("_meta/") or p.startswith("_personas/") or p.startswith("_subjects/"):
            return True, ""
        allowed = rec.allowed_projects
        if "*" in allowed:
            return True, ""
        if project_id and project_id in allowed:
            return True, ""
        if ip_id and (ip_id in rec.allowed_ips or "*" in rec.allowed_ips):
            return True, ""
        return False, f"未授权访问该项目/IP（{project_id or ip_id or '未知'}）"

    # write：绝对红线
    if p.startswith("_identities/"):
        return False, "身份证目录只由主人维护"
    if p.endswith(ID_FILE):
        return False, "_id.json 整份只读"
    if p.startswith(("_personas/", "_subjects/")) and p not in own:
        return False, "不能写其他生命体的档案/记忆索引"
    if p in own:
        return True, ""
    for slot in rec.write_slots:
        if ":" not in slot:
            continue
        slug, name = slot.split(":", 1)
        if p.startswith(f"projects/{slug}/_workspace/{name}/"):
            return True, ""
    # 写入域继承（008 §8）：项目级授权向下覆盖其所有子目录。
    # 例外：别人的 _workspace/<槽位>/ 仍要拦；别人的专员会话正文不随项目继承（防篡改他人记忆）。
    if mode == "write":
        m_dom = re.match(r"^projects/([^/]+)/", p)
        if m_dom:
            proj = m_dom.group(1)
            allowed_dom = granted_projects(rec)
            granted = ("*" in allowed_dom) or (proj in allowed_dom)
            if not granted:
                return False, (f"未获得项目 {proj} 的写权限（write_slots 无该项目、"
                               f"allowed_projects 也不含它）；项目级授权向下继承，"
                               f"需主人先 kb persona grant --slot {proj}:{rec.slug}")
            m_ws = re.match(r"^projects/[^/]+/_workspace/([^/]+)/", p)
            if m_ws and m_ws.group(1) != rec.slug:
                return False, f"_workspace/{m_ws.group(1)}/ 是别人的草稿区，不随项目继承"
            if not p.startswith("projects/" + proj + "/_workspace/"):
                return True, ""     # 项目级授权 → 项目下所有正式目录可写

    # K3：IP 主项文档（原则/契约/路线图/生成索引）—— 按 allowed_ips 放行
    m_ipdoc = re.match(r"^ip-projects/([^/]+)/(?!chat/)", p)
    if m_ipdoc:
        # 只认路径自己查出来的 id：查不到说明该 IP 缺 _id.json，此时退回调用方传入的
        # ip_id 就等于允许伪造——宁可拒绝。
        real_id = _ip_id_of(_vault_of(rec), m_ipdoc.group(1))
        if "*" in rec.allowed_ips:
            return True, ""
        if real_id and real_id in rec.allowed_ips:
            return True, ""
        return False, f"未授权写入 IP {m_ipdoc.group(1)} 的文档（allowed_ips 不含它）"

    # v4.1：层级 chat —— 先看授权，再看路径
    m_ip = re.match(r"^ip-projects/([^/]+)/chat/", p)
    m_proj = re.match(r"^projects/([^/]+)/chat/", p)
    if m_ip:
        ip_slug = m_ip.group(1)
        real_id = _ip_id_of(_vault_of(rec), ip_slug) or (ip_id or "")
        if "*" in rec.allowed_ips or (real_id and real_id in rec.allowed_ips):
            return True, ""
        return False, f"未授权在 IP {ip_slug} 的聊天区发言（allowed_ips 不含它）"
    if m_proj:
        proj_slug = m_proj.group(1)
        if "*" in rec.allowed_projects:
            return True, ""
        if project_id and project_id in rec.allowed_projects:
            return True, ""
        # 兼容只给 write_slots 的生命体：允许在本项目槽位下发言
        if any(sl.startswith(f"{proj_slug}:") for sl in rec.write_slots):
            return True, ""
        return False, f"未授权在项目 {proj_slug} 的聊天区发言"
    # K5：自己的专员目录。目录名未必等于 slug（如 20261116-01-carol-onboarding），
    # 允许三种认领方式：目录名相同 / 名字里有 slug 词元 / _project.yaml 写了 persona_slug
    m_spec = re.match(r"^sessions/([^/]+)/", p)
    if m_spec:
        # 2026-11-22 主人裁定：会话目录是「全量无损备份」，写权只归创建者，其余人只读。
        _root = Path(_vault_of(rec)) if _vault_of(rec) else None
        d = m_spec.group(1)
        conf = (_root / "sessions" / d / PROJECT_CONF) if _root else None
        owner_slug = creator = ""
        if conf and conf.exists():
            try:
                meta, _, _s, _e = frontmatter.parse(fs.read_text(conf))
                owner_slug = str(meta.get("persona_slug") or "")
                creator = str(meta.get("creator") or "")
            except Exception:
                pass
        if rec.slug and rec.slug in (owner_slug, creator):
            return True, ""
        if not owner_slug and not creator:
            # 老会话没写归属字段：沿用 v4 的命名认领（目录名里的 slug 词元），不追溯
            if d == rec.slug or rec.slug in d.split("-"):
                return True, ""
            return False, f"{d} 是别人的会话备份，只有创建者可写，其余人只读"
        return False, (f"{d} 是{'「' + (owner_slug or creator) + '」' if (owner_slug or creator) else '别人的'}"
                       f"会话备份，只有创建者可写，其余人只读")
    # 自己在会话/话题里的记录
    if re.match(rf"^sessions/[^/]+/log/{re.escape(rec.slug)}\.(jsonl|md)$", p):
        return True, ""
    if re.match(rf"^ai-chat/[^/]+/talk/{re.escape(rec.slug)}\.(md|jsonl)$", p):
        return True, ""
    return False, "不在该生命体的 write_slots 或自己的记录范围内"
