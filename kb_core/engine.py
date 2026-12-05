#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
kb — 单写者 Markdown 知识库工具（零第三方依赖）

设计原则
  1. 数据即 Markdown，磁盘上的形态就是最终形态，随时可脱离本工具阅读
  2. 不依赖 Obsidian 运行，可无头执行、可进定时任务、可进 CI
  3. 版本库位于 vault 之外，同步工具不会碰坏 .git
  4. 单写者：每个槽位同时只允许一个 agent 写入，靠租约（claim）兜底
  5. index.md 是生成物，任何 agent 都不手写

用法见 kb --help 或 vault 根目录的 AGENTS.md
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import re
import subprocess
import sys
import unicodedata
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from . import frontmatter as _fm
from . import registry as _registry
from .registry import ID_RE, ID_V5_RE
from . import lock as _lock
from . import session as _session
from . import git_ops as _git_ops
from . import discovery
from . import fs as _fs
from . import names as _names
from . import ip_project as _ip_project
from . import persona as _persona
from .config import (AUTO_FACTS_END, AUTO_FACTS_START, JSON_CONTRACT_VERSION, KB_VERSION,
                     MAX_META_JSON_BYTES, DEFAULT_AGENT, DIALOGUE_JSONL, ID_FILE,
                     AGENTS_DIR, IDENTITIES_DIR, META_DIR, SUBJECTS_DIR,
                     OWNER_PREFIX, OWNER_PREFIXES, PROJECT_CONF, SESSION_SCHEMA_VER,
                     SPECIALISTS_INDEX_FILE,
                     MILESTONE_REL_DIR, PERSONAS_DIR, TOPIC_TALK_DIR, UUID4_RE,
                     VAULT_SCHEMA_VERSION, VALID_TURN_TYPES, is_owner_agent,
                     now_iso, now_stamp)

# ---------------------------------------------------------------- 基础环境

# engine.py 在 kb_core/ 里，工具目录是它的上一级
TOOL_DIR = Path(__file__).resolve().parent.parent
CONF_PATH = TOOL_DIR / "kb.conf.json"

if sys.platform == "win32":
    for _s in (sys.stdout, sys.stderr):
        try:
            _s.reconfigure(encoding="utf-8")
        except Exception:
            pass



# ---------------------------------------------------------------- 上下文注入
# import 期不读配置、不碰环境变量；路径由 cli.main() 通过 configure() 注入。

def configure(c):
    """把 KBContext 的路径灌进模块级名字。只由 cli.main() 调用。"""
    global VAULT, GIT_DIR, PROJECTS, CHAT_ROOT, IDENTITIES, CLAIMS, M_LOCK_DIR
    VAULT = c.vault
    GIT_DIR = c.git_dir
    PROJECTS = c.vault / "projects"
    CHAT_ROOT = c.vault / "ai-chat"
    IDENTITIES = c.vault / IDENTITIES_DIR
    IP_ROOT = c.ip_root
    CLAIMS = c.vault / "_state" / "claims"
    M_LOCK_DIR = c.vault / "_state" / "m"

VAULT = GIT_DIR = None  # by configure()
IP_ROOT = None  # by configure(): "ip-projects"
PROJECTS = None  # by configure(): "projects"
CHAT_ROOT = None  # by configure(): "ai-chat"
IDENTITIES = None  # by configure(): IDENTITIES_DIR
CLAIMS = None  # by configure(): "_state" / "claims"

FRAGMENT_DIR = "fragments"
OUTPUT_DIR = "outputs"

CHAT_DIR = TOPIC_TALK_DIR
CHAT_DIALOG = "_dialog.md"
CHAT_TURN = "_turn.json"
TS_FMT = "%Y-%m-%d %H:%M"
TS_FMT_SEC = "%Y-%m-%d %H:%M:%S"

# 会话档案公共文件名
M_BRIEF = "brief.md"
M_STATE = "state.md"
M_CONTEXT = "context.md"
M_TALK = "talk.md"
M_DIALOGUE = "dialogue.md"
M_DIGEST = "digest.md"
M_LOG = "log"
M_CODE = "code"
M_LOCK_DIR = None  # by configure(): "_state" / "m"

STATUSES = ("draft", "ready", "merged", "archived")

TEMPLATE_PLACEHOLDER_LINKS = {"创建链接"}   # Obsidian 模板示例，不算库内断链


# ---------------------------------------------------------------- 终端输出

def dw(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in str(text))


def table(headers, rows) -> str:
    """终端用：空格对齐"""
    rows = [[("" if c is None else str(c)) for c in r] for r in rows]
    widths = [dw(h) for h in headers]
    for r in rows:
        for i, c in enumerate(r):
            if i < len(widths):
                widths[i] = max(widths[i], dw(c))
    def line(cells):
        return "  ".join(c + " " * (widths[i] - dw(c)) for i, c in enumerate(cells)).rstrip()
    out = [line(headers), "  ".join("-" * w for w in widths)]
    out += [line(r) for r in rows]
    return "\n".join(out)


def md_table(headers, rows) -> str:
    """Markdown 用：管道表格，Obsidian 里能渲染"""
    rows = [[("" if c is None else str(c).replace("|", "\\|")) for c in r] for r in rows]
    head = "| " + " | ".join(str(h) for h in headers) + " |"
    sep = "|" + "|".join("---" for _ in headers) + "|"
    body = ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join([head, sep] + body)


# --json 模式下 stdout 只能有一个 JSON 文档：人读输出全部闭嘴，告警转 stderr
JSON_MODE = False


def ok(msg):
    if not JSON_MODE:
        print(f"  ok  {msg}")


def info(msg):
    if not JSON_MODE:
        print(f"      {msg}")


def warn(msg):
    print(f"  !!  {msg}", file=sys.stderr)


def _error_kind(msg: str) -> str:
    """把中文错误归成稳定的机器分类——GUI 不该靠匹配中文做分支。"""
    m = str(msg)
    if any(k in m for k in ("找不到", "不存在", "未注册", "没有这个")):
        return "not_found"
    if any(k in m for k in ("权限", "越界", "无权", "不在名单", "拒绝",
                            "只读", "只有创建者可写")):
        return "forbidden"
    if any(k in m for k in ("已存在", "撞名", "冲突", "已被改动")):
        return "conflict"
    if any(k in m for k in ("必须", "参数", "不合法", "格式", "缺")):
        return "invalid"
    return "error"


def die(msg, code=1):
    if JSON_MODE:
        import json as _json
        print(_json.dumps({"schema_ver": JSON_CONTRACT_VERSION, "ok": False,
                           "data": None,
                           "error": {"code": str(code), "kind": _error_kind(msg),
                                     "message": str(msg)}},
                          ensure_ascii=False))
        sys.exit(code)
    print(f"  xx  {msg}", file=sys.stderr)
    sys.exit(code)


# ---------------------------------------------------------------- 文件读写

def read_text(path: Path) -> str:
    return _fs.read_text(path)


def write_text(path: Path, text: str):
    """原子写：统一走 fs，命名迁移开启后自动解析新名。"""
    return _fs.write_text(path, text)


def exists(path: Path) -> bool:
    """命名迁移开启后按新名判断；未开启时等价 Path.exists()。"""
    return _fs.exists(path)


# ---------------------------------------------------------------- frontmatter

_FM_RE = re.compile(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", re.S)


def _split_top(s: str):
    parts, buf, quote = [], [], None
    for ch in s:
        if quote:
            buf.append(ch)
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf.append(ch)
        elif ch == ",":
            parts.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    return [p.strip() for p in parts if p.strip()]


def parse_scalar(v: str):
    v = v.strip()
    if not v:
        return None
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        inner = v[1:-1]
        return inner.replace('\\"', '"') if v[0] == '"' else inner
    low = v.lower()
    if low in ("true", "yes"):
        return True
    if low in ("false", "no"):
        return False
    if low in ("null", "~"):
        return None
    if v.startswith("[") and v.endswith("]"):
        inner = v[1:-1].strip()
        return [] if not inner else [parse_scalar(x) for x in _split_top(inner)]
    if re.fullmatch(r"-?\d+", v):
        return int(v)
    if re.fullmatch(r"-?\d+\.\d+", v):
        return float(v)
    return v


def parse_frontmatter(text: str):
    """返回 (meta, body, 是否存在 frontmatter)。

    实现已合并到 kb_core.frontmatter：格式与历史输出逐字节一致，
    但额外支持块标量、嵌套字典，并且不丢未知字段。
    """
    if not text.replace("\r\n", "\n").startswith("---\n"):
        return {}, text, False
    meta, body, _styles, _extra = _fm.parse(text)
    if not meta:
        return {}, text, False
    # 历史上空值用 None 表示，这里保持一致
    meta = {k: (None if v == "" else v) for k, v in meta.items()}
    return meta, body, True


def dump_frontmatter(meta: dict) -> str:
    """只输出 frontmatter 块（末尾一个换行），供拼接正文的调用方使用。"""
    return _fm.dump(meta, "").rstrip("\n") + "\n"


def fmt_value(v) -> str:
    """标量格式化，转发到合并后的实现。"""
    return _fm._fmt(v)


def compose(meta: dict, body: str) -> str:
    """序列化：委托 kb_core.frontmatter，格式与历史输出一致。"""
    return _fm.dump(meta, body)


# ---------------------------------------------------------------- 项目唯一标识

def read_project_id(root: Path):
    """读取 _id.json。只读，永不写。"""
    p = root / ID_FILE
    if not p.exists():
        return None
    try:
        rec = json.loads(read_text(p))
    except Exception:
        return None
    return rec if isinstance(rec, dict) else None


def new_project_id() -> str:
    """UUIDv4：122 位随机。每秒生成 10 亿个，撞一次期望耗时约 10^19 年。"""
    return str(uuid.uuid4())


# ---------------------------------------------------------------- 身份注册表

HUMAN_FILE = "_human.md"


def expected_id(harness: str, model: str) -> str:
    """v5：id = <model>@<harness>（与 registry 保持同一实现，避免两处漂移）。"""
    return _registry.expected_id(harness, model)


def struct_digest(meta: dict) -> str:
    """身份结构哈希，实现见 kb_core.registry。"""
    return _registry.struct_digest(meta)


def load_identities():
    """{id: {meta, body, path}}，含 _human.md。扫描与校验在 kb_core.registry。"""
    return {iid: {"meta": rec.meta, "body": rec.body, "path": rec.path}
            for iid, rec in _registry.load().items()}


def identity_aliases(reg):
    """{别名: 规范 id}。别名域的定义在 kb_core.registry。"""
    return _registry.alias_map({iid: _registry.Identity(iid, r["path"], r["meta"], r["body"])
                                for iid, r in reg.items()})


def resolve_identity(name):
    """v5：新 id / 旧 id / 文件名 / legacy_names / 槽位名 都能解析到同一条身份。"""
    reg = load_identities()
    raw = str(name or "").strip()
    aliases = identity_aliases(reg)
    iid = aliases.get(raw) or aliases.get(raw.lower())
    if not iid:
        iid = _registry.resolve_id(raw, reg)
        if iid == raw and raw not in reg:
            iid = ""
    return reg.get(iid) if iid else None


def identity_slots(rec):
    if not rec:
        return []
    vals = rec["meta"].get("slots") or []
    if isinstance(vals, str):
        vals = [vals]
    return [str(v) for v in vals]


def enforce_mode() -> str:
    conf = {}
    if CONF_PATH.exists():
        try:
            conf = json.loads(read_text(CONF_PATH))
        except Exception:
            conf = {}
    v = os.environ.get("KB_IDENTITY_ENFORCE") or conf.get("identity_enforce") or "soft"
    return "hard" if str(v).lower() == "hard" else "soft"


AUDIT_BASELINE = "_meta/audit-baseline.txt"

# 与 git_ops.OWNER_SCOPE 保持一致；这里保留副本是因为审计要用，不该两处漂移
OWNER_SCOPE = _git_ops.OWNER_SCOPE
FOREIGN_RE = (r"^projects/(?:[^/]+/)?[^/]+/_workspace/", r"^projects/(?:[^/]+/)?[^/]+/fragments/", r"^ai-chat/[^/]+/talk/(?!_dialog\.md)")


def is_foreign_path(path: str) -> bool:
    """别人的分片与别人的发言记录：owner 级也不该随手改"""
    return any(re.match(pat, path) for pat in FOREIGN_RE)


def owner_scope_violation(paths, allow_foreign=False):
    bad = []
    for p in paths:
        if not any(p == s or p.startswith(s) for s in OWNER_SCOPE):
            bad.append(f"{p}（不在 owner 允许域内）")
        elif is_foreign_path(p) and not allow_foreign:
            bad.append(f"{p}（属于他人分片/记录，需 --allow-foreign）")
    return bad


def audit_baseline():
    f = VAULT / AUDIT_BASELINE
    return read_text(f).strip() if f.exists() else ""


def owner_allowed(name: str) -> bool:
    """owner./system. 主体名单。**以版本库里的版本为准**，改工作副本不生效。

    这样「往 owners.txt 加一行 → 用 owner.evil 提交」这条链就断了：
    要让新名字生效，得先把它提交进去，而提交 _meta/ 本身就需要 owner 权限。
    """
    text = ""
    if has_git() and git("rev-parse", "--verify", "HEAD", check=False).returncode == 0:
        text = git("show", "HEAD:_meta/owners.txt", check=False).stdout
    if not text:
        f = VAULT / META_DIR / "owners.txt"
        if not f.exists():
            return False
        text = read_text(f)
    for line in text.split("\n"):
        line = line.split("#", 1)[0].strip()
        if line and line == name:
            return True
    return False


def _persona_life_id(slug: str | None) -> str | None:
    if not slug:
        return None
    try:
        return _persona.load_persona(VAULT, slug).life_id
    except FileNotFoundError:
        die(f"找不到生命体 {slug!r}；先跑 kb persona create {slug} 建档")


def require_identity(name, action="发言"):
    if str(name).startswith(OWNER_PREFIXES):
        # system.* 是工具内部主体（目前只有 system.seal），它不开口子给手工调用：
        # seal_commit 直接调 git，不走 cmd_commit。这里一律拒，避免有人借 system.* 提权。
        if str(name).startswith("system."):
            die(f"{action}：{name!r} 是工具内部主体，不接受手工调用。\n"
                f"     封存由 kb 内部完成，不需要也不允许用 system.* 提交。")
        if not owner_allowed(str(name)):
            die(f"{action}：{name!r} 是 owner 主体，但不在 _meta/owners.txt 名单里。\n"
                f"     这类主体不受提交白名单约束，必须由主人显式登记")
        return None
    rec = resolve_identity(name)
    if rec:
        m = rec["meta"]
        if str(m.get("status") or "active") == "retired":
            warn(f"身份 {m.get('id')} 已 retired，仅作历史归属")
        return rec
    if enforce_mode() == "hard":
        die(f"{action}需要已注册身份：{name!r} 不在 _identities/ 中。\n"
            f"     请主人在 _identities/ 下建一份，字段见 _meta/schema.md")
    warn(f"未注册身份 {name!r}，软降级放行（转硬拒时间由主人定）")
    return None


def identity_problems():
    """注册表层面的问题清单，供 doctor 与 identity verify 共用"""
    reg = load_identities()
    errs, warns = [], []
    alias_owner = {}
    for iid, rec in reg.items():
        m = rec["meta"]
        path = rec["path"].relative_to(VAULT).as_posix()
        if m.get("kind") == "human":
            continue
        raw_id = str(m.get("id") or "")
        if not (ID_V5_RE.match(raw_id) or ID_RE.match(raw_id)):
            errs.append(f"{path}: id {raw_id!r} 不符合 <model>@<harness> 形状")
        else:
            h, mo = str(m.get("harness") or ""), str(m.get("model") or "")
            want = expected_id(h, mo)
            legacy = _registry.legacy_expected_id(h, mo)
            if raw_id == legacy:
                errs.append(f"{path}: 仍是旧形状 {raw_id}，应迁为 {want}"
                            f"（跑 tools/migrate_v5_prototype.py）")
            elif raw_id != want:
                errs.append(f"{path}: id 与字段不符，按 model+harness 应为 {want}")
        if rec["path"].stem != raw_id:
            errs.append(f"{path}: 文件名与 id 不一致（应为 {raw_id}.md）")
        if not m.get("owner"):
            warns.append(f"{path}: 缺少 owner")

    for iid, rec in reg.items():
        for key in ("legacy_names", "reserved_speakers"):
            vals = rec["meta"].get(key) or []
            if isinstance(vals, str):
                vals = [vals]
            for v in vals:
                v = str(v).strip()
                if not v:
                    continue
                if v in alias_owner and alias_owner[v] != iid:
                    errs.append(f"名字 {v!r} 被 {alias_owner[v]} 与 {iid} 同时声明")
                alias_owner.setdefault(v, iid)
                if v in reg and reg[v]["meta"].get("kind") != "human":
                    errs.append(f"{iid} 把已注册身份 {v} 声明成了别名")

    by_old = {}
    for iid, rec in reg.items():
        sup = rec["meta"].get("supersedes") or []
        if isinstance(sup, str):
            sup = [sup]
        for old in sup:
            old = str(old).strip()
            if old in by_old:
                errs.append(f"{old!r} 被 {by_old[old]} 与 {iid} 同时取代（链分叉）")
            by_old[old] = iid
            if old == iid:
                errs.append(f"{iid} 的 supersedes 指向自己")

    for iid in reg:
        cur, hops, chain = iid, 0, [iid]
        while cur in by_old and hops < 32:
            cur = by_old[cur]
            if cur in chain:
                errs.append(f"supersedes 链成环：{' → '.join(chain + [cur])}")
                break
            chain.append(cur)
            hops += 1

    return list(dict.fromkeys(errs)), list(dict.fromkeys(warns))


# ---------------------------------------------------------------- 项目发现

def iter_project_roots():
    """projects/<slug>/ 或 projects/<分组>/<slug>/，最多两级。"""
    if not PROJECTS.exists():
        return []
    out = []
    for d in sorted(PROJECTS.iterdir()):
        if not d.is_dir() or d.name.startswith("."):
            continue
        if (d / PROJECT_CONF).exists():
            out.append(d)
            continue
        for c in sorted(d.iterdir()):
            if c.is_dir() and (c / PROJECT_CONF).exists():
                out.append(c)
    return out


def all_projects():
    roots = iter_project_roots() + iter_chat_roots() + iter_session_roots()
    return [Project(d.name, d) for d in roots]


def iter_chat_roots():
    """ai-chat/<话题>/ 顶层独立大类，不在 projects 下。"""
    if not CHAT_ROOT.exists():
        return []
    return [d for d in sorted(CHAT_ROOT.iterdir())
            if d.is_dir() and (d / PROJECT_CONF).exists()]


def frontmatter_meta(path: Path) -> dict:
    """读 _project.yaml 的 frontmatter；坏文件返回空 dict，不抛。"""
    try:
        meta, _b, _s, _e = _fm.parse(_fs.read_text(path))
        return meta
    except Exception:
        return {}


def count_sessions_of(slug: str) -> int:
    """某个项目下的会话数：按 project_slug 统计，再并上项目侧 session_refs。"""
    counted: set[str] = set()
    for root in session_roots():
        for conf in root.rglob(PROJECT_CONF):
            sroot = conf.parent
            meta = frontmatter_meta(conf)
            pslug = str(meta.get("project_slug") or "")
            if pslug == slug:
                counted.add(sroot.name)
    conf = PROJECTS / slug / PROJECT_CONF
    if conf.exists():
        refs = {str(x) for x in (frontmatter_meta(conf).get("session_refs") or [])}
        counted |= refs              # 项目侧 refs 也算归属（扁平会话可能没写 project_slug）
    return len(counted)


def session_roots() -> list[Path]:
    """会话根：统一 sessions/ 扁平池。"""
    root = VAULT / "sessions"
    return [root] if root.exists() else []


def iter_session_roots():
    """sessions/ 下所有含 _project.yaml 的会话目录。"""
    out = []
    for conf in sorted(c for r in session_roots() for c in r.rglob(PROJECT_CONF)):
        d = conf.parent
        if any(x.startswith(".") for x in d.relative_to(VAULT).parts):
            continue
        out.append(d)
    return out


def resolve_project(ref: str) -> Project:
    ref = str(ref).replace("\\", "/").strip("/")
    parts = tuple(x for x in ref.split("/") if x)
    if not parts:
        die("项目引用为空")
    from .config import SESSIONS_DIR as _SDIR
    bases = {CHAT_ROOT.name: CHAT_ROOT, _SDIR: (VAULT / "sessions"),
             "projects": PROJECTS}
    if parts[0] in bases and len(parts) >= 2:
        root = bases[parts[0]].joinpath(*parts[1:])
    else:
        root = PROJECTS.joinpath(*parts)
    if not (root / PROJECT_CONF).exists():
        # 兜底：按目录名全局找唯一匹配
        hits = [d for d in iter_session_roots() if d.name == parts[-1]]
        hits += [d for d in PROJECTS.rglob(PROJECT_CONF) if d.parent.name == parts[-1]]
        hits = [h if h.name == parts[-1] else h.parent for h in hits]
        if len(hits) == 1:
            root = hits[0]
    if not (root / PROJECT_CONF).exists():
        die(f"项目不存在：{ref}")
    return Project(root.name, root)


# ---------------------------------------------------------------- 领域模型

def m_code_dir(p: Project) -> Path:
    """v3 会话的快照放 artifacts/，v2 遗留仍在 code/。"""
    d = p.root / "artifacts"
    return d if d.exists() or exists(p.root / M_DIGEST) else (p.root / M_CODE)


class Project:
    def __init__(self, slug: str, root: Path | None = None):
        self.slug = slug
        self.root = root if root is not None else PROJECTS / slug
        self.conf_path = self.root / PROJECT_CONF
        self._conf = None

    @property
    def group(self):
        try:
            rel = self.root.parent.relative_to(PROJECTS).as_posix()
        except ValueError:
            return None
        return None if rel == "." else rel

    @property
    def rel(self) -> str:
        return self.root.relative_to(VAULT).as_posix()

    @property
    def short(self) -> str:
        """给人用的引用：projects/x → x，projects/g/x → g/x，ai-chat/y → ai-chat/y"""
        rel = self.rel
        return rel[len("projects/"):] if rel.startswith("projects/") else rel

    @property
    def kind(self) -> str:
        return str(self.conf.get("kind") or "doc")

    def is_chat(self) -> bool:
        return self.kind == "chat"

    # -- 配置
    def exists(self) -> bool:
        return self.conf_path.exists()

    @property
    def conf(self) -> dict:
        if self._conf is None:
            if not self.conf_path.exists():
                die(f"项目不存在：{self.slug}（先跑 kb new 或手工建目录）")
            meta, _, _ = parse_frontmatter(read_text(self.conf_path))
            self._conf = meta
        return self._conf

    def save_conf(self):
        write_text(self.conf_path, compose(self._conf, ""))

    def create(self, title: str, slots, creator: str = "unknown", kind: str = "doc"):
        if self.conf_path.exists():
            die(f"{self.rel} 已存在 {PROJECT_CONF}，拒绝覆盖")
        if (self.root / ID_FILE).exists():
            die(f"{self.rel} 已存在 {ID_FILE}，拒绝覆盖")
        self.root.mkdir(parents=True, exist_ok=True)
        if kind == "doc":
            # v3 布局：文档区 + 槽位缓冲区；草稿落 _workspace/<槽位>/history/
            for sub in ("00-prompts", "01-design", "02-status", "_workspace"):
                (self.root / sub).mkdir(exist_ok=True)
            for s in slots:
                (self.root / "_workspace" / s / "history").mkdir(parents=True, exist_ok=True)
        elif kind == "mission":
            (self.root / M_LOG).mkdir(exist_ok=True)
            m_code_dir(self).mkdir(exist_ok=True)
        elif kind == "session":
            (self.root / "artifacts").mkdir(exist_ok=True)
        else:
            (self.root / CHAT_DIR).mkdir(exist_ok=True)
        self._conf = {
            "type": "project",
            "kind": kind,
            "slug": self.slug,
            "title": title,
            "created": now_iso(),
            "mode": "conversation" if kind == "mission" else "project",
            # 默认 summary：verbatim 必须显式声明，否则就是个会撒谎的默认值
            "fidelity": "summary",
            "links": [],
            "slots": list(slots),
            "slot_ttl_hours": 2,
        }
        self.save_conf()
        self.seal_id(creator)

    def seal_id(self, creator: str, created: str | None = None, backfilled=False):
        """创建唯一标识。只允许在项目尚无 _id.json 时调用。"""
        if read_project_id(self.root) is not None:
            die(f"{self.slug} 已存在 {ID_FILE}，唯一标识不可重建")
        rec = {
            "id": new_project_id(),
            "scheme": "uuid4",
            "created": created or now_iso(),
            "creator": creator,
        }
        if backfilled:
            rec["backfilled_at"] = now_iso()
        write_text(self.root / ID_FILE,
                   json.dumps(rec, ensure_ascii=False, indent=2) + "\n")
        return rec

    @property
    def id(self):
        return (read_project_id(self.root) or {}).get("id")

    def slots(self):
        s = self.conf.get("slots")
        if isinstance(s, str):
            s = [s]
        return list(s or [])

    def ttl_hours(self) -> int:
        try:
            return int(self.conf.get("slot_ttl_hours") or 2)
        except Exception:
            return 2

    def add_slot(self, slot: str):
        if slot not in self.slots():
            self._conf["slots"] = self.slots() + [slot]
            self.save_conf()
        # v3 项目只建 _workspace/<槽位>/history，不再复活 fragments/
        if (self.root / "01-design").exists() or (self.root / "_workspace").exists():
            (self.root / "_workspace" / slot / "history").mkdir(parents=True, exist_ok=True)
        else:
            (self.root / FRAGMENT_DIR / slot).mkdir(parents=True, exist_ok=True)

    # -- 文档
    def fragments(self):
        """v2 的 fragments/<槽位>/ 与 v3 的 _workspace/<槽位>/** 都算分片。

        v3 里草稿落在 _workspace/<槽位>/history/，只扫 fragments/ 的话视图恒为 0。
        _workspace 下的文件必须带 frontmatter 且至少写了 status 或 agent 才算分片，
        避免把随手放的笔记也算进去。
        """
        out = []
        bases = []
        if (self.root / FRAGMENT_DIR).exists():
            bases.append(self.root / FRAGMENT_DIR)
        if (self.root / "_workspace").exists():
            bases.append(self.root / "_workspace")
        for base in bases:
            for p in sorted(base.rglob("*.md")):
                meta, body, has_fm = parse_frontmatter(read_text(p))
                if base.name == "_workspace" and not (has_fm and ("status" in meta or "agent" in meta)):
                    continue
                out.append(Fragment(p, meta, body, has_fm, self))
        return out

    def outputs(self):
        """v2 的 outputs/ 与 v3 的 01-design/milestone-*.md 都算成果。"""
        out = []
        bases = [self.root / OUTPUT_DIR, self.root / "01-design",
                 self.root / "01-design" / "history" / "milestones"]
        for base in bases:
            if not base.exists():
                continue
            for p in sorted(base.glob("*milestone-*.md")):
                if not _names.strip_prefix(p.name).startswith("milestone-"):
                    continue
                meta, body, has_fm = parse_frontmatter(read_text(p))
                out.append({"path": p, "meta": meta, "body": body, "has_fm": has_fm})
        return out

    def next_milestone(self) -> int:
        n = 0
        files = list((self.root / OUTPUT_DIR).glob("*milestone-*.md"))
        files += list((self.root / "01-design").glob("*milestone-*.md"))
        files += list((self.root / "01-design" / "history" / "milestones").glob("*milestone-*.md"))
        for p in files:
            m = re.search(r"milestone-(\d+)", _names.strip_prefix(p.name))
            if m:
                n = max(n, int(m.group(1)))
        return n + 1


class Fragment:
    def __init__(self, path: Path, meta: dict, body: str, has_fm: bool, project: Project):
        self.path = path
        self.meta = meta
        self.body = body
        self.has_fm = has_fm
        self.project = project

    @property
    def rel(self) -> str:
        return self.path.relative_to(VAULT).as_posix()

    @property
    def link(self) -> str:
        return self.rel[:-3] if self.rel.endswith(".md") else self.rel

    @property
    def status(self) -> str:
        return str(self.meta.get("status") or "draft")

    @property
    def agent(self) -> str:
        return str(self.meta.get("agent") or self.path.parent.name)

    @property
    def topic(self) -> str:
        return str(self.meta.get("topic") or "").strip()

    @property
    def order(self):
        try:
            return int(self.meta.get("order") or 999)
        except Exception:
            return 999

    def save(self, body: str | None = None):
        if body is not None:
            self.body = body
        self.meta["updated"] = now_iso()
        write_text(self.path, compose(self.meta, self.body))

    def set_status(self, status: str):
        self.meta["status"] = status
        self.save()


# ---------------------------------------------------------------- 租约

def claim_path(project: str, slot: str) -> Path:
    return CLAIMS / f"{project}.{slot}.json"


def read_claim(project: str, slot: str):
    p = claim_path(project, slot)
    if not p.exists():
        return None
    try:
        c = json.loads(read_text(p))
    except Exception:
        return None
    exp = c.get("expires")
    if exp:
        try:
            if datetime.fromisoformat(exp) < datetime.now().astimezone():
                return None
        except Exception:
            pass
    return c


def write_json_exclusive(path: Path, obj, takeover_expired=True) -> bool:
    """原子创建：O_EXCL 保证「检查-写入」之间没有竞态窗口。
    已存在且未过期 → 返回 False；已过期 → 删掉重试一次；takeover_expired=False 时直接 False。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    data = (json.dumps(obj, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY | getattr(os, "O_BINARY", 0)
    for attempt in (0, 1):
        try:
            fd = os.open(str(path), flags)
        except FileExistsError:
            if not takeover_expired or attempt:
                return False
            try:
                rec = json.loads(path.read_text(encoding="utf-8"))
                exp = rec.get("expires")
                expired = bool(exp) and datetime.fromisoformat(exp) < datetime.now().astimezone()
            except Exception:
                expired = True
            if not expired:
                return False
            try:
                path.unlink()
            except OSError:
                return False
            continue
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        return True
    return False


def write_claim(project: str, slot: str, agent: str, hours: int):
    CLAIMS.mkdir(parents=True, exist_ok=True)
    now = datetime.now().astimezone()
    rec = {
        "project": project,
        "slot": slot,
        "agent": agent,
        "since": now.isoformat(timespec="seconds"),
        "expires": None if hours <= 0 else (now + timedelta(hours=hours)).isoformat(timespec="seconds"),
    }
    return write_json_exclusive(claim_path(project, slot), rec)


def ensure_writable(project: Project, slot: str, agent: str, force=False):
    """写前守卫：槽位被别人占用则拒绝。"""
    cur = read_claim(project.slug, slot)
    if cur and cur.get("agent") != agent and not force:
        die(
            f"槽位 {project.slug}/{slot} 当前由 {cur['agent']} 持有，"
            f"到期 {cur.get('expires') or '不自动过期'}。"
            f"联系对方 kb release，或确认后用 --force 抢占。"
        )
    if not cur or cur.get("agent") != agent:
        write_claim(project.slug, slot, agent, project.ttl_hours())


# ---------------------------------------------------------------- git

def git(*args, check=True):
    cmd = [
        "git",
        f"--git-dir={GIT_DIR}",
        f"--work-tree={VAULT}",
        "-c", "core.quotepath=false",
        *args,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=str(VAULT))
    if check and r.returncode != 0:
        die(f"git 失败：{r.stderr.strip() or r.stdout.strip()}")
    return r


def has_git() -> bool:
    return (GIT_DIR / "HEAD").exists()


def _content_digest(text: str) -> str:
    return hashlib.sha1(text.replace("\r\n", "\n").encode("utf-8")).hexdigest()


def _ids_in_tree(rev: str):
    """{id: (路径, 内容哈希)}"""
    ids = {}
    r = git("ls-tree", "-r", "--name-only", rev, check=False)
    for path in r.stdout.splitlines():
        if not path.endswith(ID_FILE):
            continue
        raw = git("show", f"{rev}:{path}", check=False).stdout
        try:
            pid = json.loads(raw).get("id")
        except Exception:
            pid = None
        if pid:
            ids[str(pid)] = (path, _content_digest(raw))
    return ids


def _ids_in_index():
    ids = {}
    r = git("ls-files", check=False)
    for path in r.stdout.splitlines():
        if not path.endswith(ID_FILE):
            continue
        fp = VAULT / path
        if not fp.exists():
            continue
        raw = read_text(fp)
        try:
            pid = json.loads(raw).get("id")
        except Exception:
            pid = None
        if pid:
            ids[str(pid)] = (path, _content_digest(raw))
    return ids


def _identities_in_tree(rev: str):
    """{id: (路径, 结构字段哈希)}，取自某个提交"""
    out = {}
    r = git("ls-tree", "-r", "--name-only", rev, check=False)
    for path in r.stdout.splitlines():
        if not path.startswith("_identities/") or not path.endswith(".md"):
            continue
        raw = git("show", f"{rev}:{path}", check=False).stdout
        meta, _body, has = parse_frontmatter(raw)
        if not has or str(meta.get("type")) != "identity":
            continue
        out[str(meta.get("id") or Path(path).stem)] = (path, struct_digest(meta))
    return out


def check_identity_immutability(allow_edit=False):
    """身份证结构字段不可变；改名或删除也不允许。人格正文不在哈希内。"""
    if not has_git():
        return
    if git("rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        return
    before = _identities_in_tree("HEAD")
    if not before:
        return
    after = {}
    for iid, rec in load_identities().items():
        after[iid] = (rec["path"].relative_to(VAULT).as_posix(),
                      struct_digest(rec["meta"]))

    changed = [i for i in before if i in after and before[i][1] != after[i][1]]
    gone = [i for i in before if i not in after]
    if changed or gone:
        for i in changed:
            warn(f"身份 {i} 的结构字段被改动（{before[i][0]}）")
        for i in gone:
            warn(f"身份 {i} 被删除或改名（原 {before[i][0]}）")
        if allow_edit:
            warn("已显式允许修改身份证，继续提交")
            return
        die("身份证结构字段（id/harness/model/owner/created/legacy_names/"
            "reserved_speakers）不可改，改名与删除同样拒绝。\n"
            "     人格正文、display、status 可改，但 version 必须递增；"
            "确需改结构请加 --allow-identity-edit。")


def identity_version_drift():
    """正文改了但 version 没递增 —— 只告警，不拦截（人格本来就该由主人改）"""
    if not has_git():
        return []
    if git("rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        return []
    out = []
    r = git("ls-tree", "-r", "--name-only", "HEAD", check=False)
    for path in r.stdout.splitlines():
        if not path.startswith("_identities/") or not path.endswith(".md"):
            continue
        cur = VAULT / path
        if not cur.exists():
            continue
        old_raw = git("show", f"HEAD:{path}", check=False).stdout
        om, ob, has = parse_frontmatter(old_raw)
        if not has:
            continue
        cm, cb, _ = parse_frontmatter(read_text(cur))
        if (ob or "").strip() != (cb or "").strip():
            try:
                ov = int(om.get("version") or 0)
                cv = int(cm.get("version") or 0)
            except Exception:
                continue
            if cv <= ov:
                out.append(f"{path}: 正文已改但 version 未递增（{ov} → {cv}）")
    return out


def check_id_immutability(allow_removal=False, paths=None):
    """_id.json 只能新增，不能改、不能删、不能换 id。允许整目录改名（id 随文件走）。

    paths 给了就只看这些路径下的标识：别人的误删不该挡住与它无关的提交。
    """
    if not has_git():
        return
    if git("rev-parse", "--verify", "HEAD", check=False).returncode != 0:
        return
    before = _ids_in_tree("HEAD")
    if not before:
        return
    after = _ids_in_index()
    if paths:
        pre = tuple(p.rstrip("/") + "/" for p in paths) + tuple(paths)
        before = {k: v for k, v in before.items() if v[0].startswith(pre)}
        if not before:
            return
    gone = [pid for pid in before if pid not in after]
    changed = [pid for pid in before
               if pid in after and before[pid][1] != after[pid][1]]
    if changed:
        for pid in changed:
            warn(f"标识 {pid} 的内容被改动（{before[pid][0]}）")
        die(f"{ID_FILE} 是永久只读文件：整份内容受哈希保护，"
            f"改 created / creator 也会被拒。")
    if gone:
        for pid in gone:
            warn(f"标识 {pid} 在暂存区中消失（原位置 {before[pid][0]}）")
        if allow_removal:
            warn("已显式允许移除标识，继续提交")
            return
        dirs = sorted({before[pid][0].rsplit("/", 1)[0] for pid in gone})
        detail = "\n".join(f"     - {d}" for d in dirs[:5])
        die(f"{ID_FILE} 是永久只读文件：不可修改 id、不可删除、不可替换。\n"
            f"     消失的标识所在目录：\n{detail}\n"
            f"     项目改名请直接移动目录；确要删除请加 --allow-id-removal，\n"
            f"     或用 kb id gc 查看孤儿标识。")


# ---------------------------------------------------------------- 命令

@contextmanager
def commit_lock():
    """跨进程提交锁：git add/commit 是共享 worktree 的非原子操作。"""
    lock_path = VAULT / "_state" / "locks" / "commit.json"
    try:
        with _lock.scoped_lock(lock_path, "commit", timeout_sec=30.0, ttl_minutes=2):
            yield
    except _lock.LockHeld as e:
        die(f"提交锁被占用：{e}")


@contextmanager
def generated_lock():
    """跨进程生成物重建锁：index/links/board 等共享生成物。"""
    lock_path = VAULT / "_state" / "locks" / "generated.json"
    try:
        with _lock.scoped_lock(lock_path, "generated", timeout_sec=30.0, ttl_minutes=2):
            yield
    except _lock.LockHeld as e:
        die(f"生成物重建锁被占用：{e}")


def _generated_locked(fn):
    def wrapper(args):
        with generated_lock():
            return fn(args)
    wrapper.__name__ = fn.__name__
    return wrapper


def seal_commit(paths, message, *, quiet: bool = False):
    """只提交指定文件，使 _id.json 等文件立刻进入历史。
    用 pathspec 限定范围，绝不带上工作区里其他人的未提交改动。"""
    if not has_git():
        if not quiet:
            warn("外部仓库不存在，标识尚未入库。kb git-init 之后请手动提交一次")
        return False
    resolved = []
    for p in paths:
        rp = _fs.resolve_read(p)
        if rp.exists():
            resolved.append(rp)
    rels = [p.relative_to(VAULT).as_posix() for p in resolved]
    if not rels:
        return False
    with commit_lock():
        git("add", "--", *rels)
        r = git("commit", "-m", message + "\n\nAgent: system.seal\nOwnerScope: normal",
                "--", *rels, check=False)
    if r.returncode != 0:
        blob = (r.stdout + r.stderr).strip()
        if not quiet:
            if "nothing to commit" in blob or "nothing added" in blob or "无文件要提交" in blob:
                info("标识已在版本库中，无需提交")
            else:
                warn(f"自动封存失败：{blob.splitlines()[0] if blob else '未知错误'}")
        return False
    head = git("log", "-1", "--pretty=%h %s").stdout.strip()
    if not quiet:
        ok(f"已入库 {head}")
    return True


def cmd_init(args):
    created = []
    for d in [PROJECTS, CLAIMS, VAULT / "_state" / "events", VAULT / "archive"]:
        if not d.exists():
            d.mkdir(parents=True, exist_ok=True)
            created.append(str(d.relative_to(VAULT)))
    gi = VAULT / ".gitignore"
    if not gi.exists():
        write_text(gi, "\n".join([
            "# 机器状态，不进版本库",
            "_state/claims/",
            "_state/events/",
            "",
            "# Obsidian 本地布局与缓存，每设备不同",
            ".obsidian/workspace.json",
            ".obsidian/workspace-mobile.json",
            ".obsidian/cache/",
            ".trash/",
            "",
            "# 临时文件",
            "*.tmp",
            "",
        ]))
        created.append(".gitignore")
    if created:
        for c in created:
            ok(f"创建 {c}")
    else:
        info("结构已完整，无需改动")
    info(f"vault: {VAULT}")


def cmd_new(args):
    parts = Path(args.project).parts
    if len(parts) > 2:
        die(f"项目引用最多两级（分组/项目）：{args.project}")
    slug, slot = parts[-1], args.slot
    p = Project(slug, PROJECTS.joinpath(*parts))
    if not p.exists():
        if not args.title:
            die(f"项目 {args.project} 不存在，创建时请带 -t 指定标题")
        p.create(args.title, [slot], args.agent or slot)
        ok(f"创建项目 {p.rel}（{args.title}）")
        info(f"已封存唯一标识 {p.id}")
        if args.no_seal:
            warn("已跳过自动提交，标识在下次提交前仍可被改写")
        else:
            seal_commit(
                [p.root / ID_FILE, p.conf_path],
                f"新建项目 {slug}：封存标识 {str(p.id)[:8]}",
            )
    if getattr(args, "ip", None):
        from . import ip_project as _ip
        try:
            _ip.bind_project_to_ip(VAULT, slug, str(args.ip))
        except (FileNotFoundError, ValueError) as e:
            die(str(e))
    p.add_slot(slot)
    ensure_writable(p, slot, args.agent or slot, args.force)

    # v3：草稿区是 _workspace/<槽位>/；v2 遗留项目才用 fragments/
    v3 = (p.root / "01-design").exists()
    d = p.root / ("_workspace" if v3 else FRAGMENT_DIR) / slot
    d.mkdir(parents=True, exist_ok=True)
    def _frag_num(fname: str) -> int | None:
        s = _names.strip_prefix(fname)
        if slot and s.startswith(f"{slot}-"):
            s = s[len(slot) + 1:]
        m = re.match(r"^(\d+)-", s)
        return int(m.group(1)) if m else None
    nums = [n for f in d.glob("*.md") if (n := _frag_num(f.name)) is not None]
    nxt = (max(nums) + 1) if nums else 1
    topic = args.topic or "未命名"
    stem = f"{nxt:03d}-{_slugify(topic)}"
    path = d / f"{stem}.md"

    meta = {
        "type": "fragment",
        "project": slug,
        "agent": args.agent or slot,
        "slot": slot,
        "status": "draft",
        "order": args.order if args.order is not None else nxt * 10,
        "topic": topic,
        "abstract": None,
        "confidence": "medium",
        "created": now_iso(),
        "updated": now_iso(),
        "sources": [],
        "tags": [],
        "merged_into": None,
    }
    body = "\n".join([
        f"# {topic}",
        "",
        "## 要点",
        "",
        "- ",
        "",
        "## 依据",
        "",
        "- ",
        "",
        "## 待确认",
        "",
        "- ",
        "",
    ])
    write_text(path, compose(meta, body))
    actual = _fs.resolve_write(path)
    ok(f"新建分片 {actual.relative_to(VAULT).as_posix()}")
    info(f"槽位 {slug}/{slot} 已由 {meta['agent']} 持有至 {read_claim(slug, slot)['expires']}")


def _slugify(text: str) -> str:
    t = re.sub(r"[^\w\u4e00-\u9fff-]+", "-", text.strip()).strip("-")
    return (t[:40] or "untitled")


def cmd_id(args):
    p = resolve_project(args.project)
    if not p.exists():
        die(f"项目不存在：{args.project}")
    cur = read_project_id(p.root)
    if args.create:
        if cur is not None:
            die(f"{ID_FILE} 已存在，唯一标识不可重建（{cur.get('id')}）")
        created = None
        if args.backfill:
            created = p.conf.get("created")
        rec = p.seal_id(args.creator, created=created, backfilled=args.backfill)
        ok(f"{p.slug} 封存标识 {rec['id']}")
        if args.backfill:
            info("补录模式：created 取自 _project.yaml")
        if args.no_seal:
            warn("已跳过自动提交，标识在下次提交前仍可被改写")
        else:
            seal_commit([p.root / ID_FILE, p.conf_path],
                        f"补录标识 {args.project}：{str(rec['id'])[:8]}")
        return
    if cur is None:
        die(f"{p.slug} 缺少 {ID_FILE}，用 kb id {p.slug} --create --creator <名字> 补录")
    print(json.dumps(cur, ensure_ascii=False, indent=2))
    if str(cur.get("id")) != "" and not UUID4_RE.match(str(cur.get("id"))):
        warn("id 格式不是合法 UUIDv4")


def cmd_find(args):
    dirs = iter_project_roots() + iter_chat_roots() + iter_session_roots()
    if args.list or not args.needle:
        rows = []
        for d in dirs:
            rec = read_project_id(d) or {}
            rows.append([rec.get("id") or "(缺失)", Project(d.name, d).short,
                         rec.get("creator") or "-", rec.get("created") or "-"])
        print(table(["id", "目录", "创建者", "创建时间"], rows) if rows else "（没有项目）")
        return
    needle = args.needle.strip().lower()
    hits = [(d, read_project_id(d)) for d in dirs]
    hits = [(d, r) for d, r in hits if r and str(r.get("id") or "").lower().startswith(needle)]
    if not hits:
        die(f"没有项目的 id 以 {args.needle} 开头")
    if len(hits) > 1:
        for d, r in hits:
            info(f"{r['id']}  {Project(d.name, d).short}")
        die("匹配到多个，请给更长的前缀")
    d, rec = hits[0]
    print(Project(d.name, d).short)
    info(f"id      {rec['id']}")
    info(f"created {rec.get('created')}")
    info(f"creator {rec.get('creator')}")


def cmd_status(args):
    projects = [resolve_project(args.project)] if args.project else all_projects()
    if not projects:
        info("还没有任何项目。用 kb new <项目> <槽位> -t 标题 开始。")
        return

    data = []
    for p in projects:
        slug = p.slug
        if p.kind in ("mission", "session", "specialist"):
            smeta, _sb = m_state_meta(p)
            data.append({
                "project": slug, "ref": p.short, "group": p.group, "kind": "mission",
                "title": str(p.conf.get("title") or ""),
                "fragments": {s: 0 for s in STATUSES}, "outputs": 0,
                "last_milestone": 0, "claims": {}, "slots": [], "ready": [],
                "status": smeta.get("status") or "open",
                "step": smeta.get("step") or 0,
                "next": smeta.get("next") or "未填",
                "updated_by": smeta.get("updated_by") or "-",
                "updated": smeta.get("updated") or "-",
            })
            continue
        if p.is_chat():
            dlg = chat_entries(p)
            data.append({
                "project": slug, "ref": p.short, "group": p.group, "kind": "chat",
                "title": str(p.conf.get("title") or ""),
                "fragments": {s: 0 for s in STATUSES}, "outputs": 0,
                "last_milestone": 0, "claims": {}, "slots": [], "ready": [],
                "messages": len(dlg),
                "last_message": dlg[-1] if dlg else None,
                "speakers": sorted({canonical_speaker(e["speaker"]) for e in dlg}),
                "turn": read_turn(p),
            })
            continue
        frs = p.fragments()
        counts = {s: sum(1 for f in frs if f.status == s) for s in STATUSES}
        outs = p.outputs()
        claims = {}
        for s in p.slots():
            c = read_claim(slug, s)
            claims[s] = (c or {}).get("agent")
        data.append({
            "project": slug,
            "ref": p.short,
            "group": p.group,
            "kind": "doc",
            "title": str(p.conf.get("title") or ""),
            "fragments": counts,
            "outputs": len(outs),
            "last_milestone": max([int(o["meta"].get("milestone") or 0) for o in outs], default=0),
            "claims": claims,
            "slots": p.slots(),
            "ready": [f.rel for f in frs if f.status == "ready"],
            "sessions_count": count_sessions_of(slug),
            "handoff_next": m_first_section(
                (lambda t: parse_frontmatter(t)[1] if t else "")(
                    read_text(p.root / "02-status" / "handoff-now.md")
                    if _fs.exists(p.root / "02-status" / "handoff-now.md") else ""),
                "下一步") or "-",
        })

    if args.json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return

    for d in data:
        name = d["ref"]
        print(f"\n{name}  {d['title']}")
        print("-" * max(20, dw(name) + dw(d['title']) + 2))
        if d["kind"] == "mission":
            print(table(
                ["项", "值"],
                [["状态", d["status"]], ["步骤", d["step"]],
                 ["下一步", d["next"]], ["最后更新", f"{d['updated']}　{d['updated_by']}"]],
            ))
            continue
        if d["kind"] == "chat":
            print(table(
                ["项", "值"],
                [["消息数", d["messages"]], ["参与者", "、".join(d["speakers"]) or "-"],
                 ["最后一条", (d["last_message"] or {}).get("ts", "-")],
                 ["正在说话", (d["turn"] or {}).get("speaker") or "空闲"]],
            ))
            if d["last_message"]:
                m = d["last_message"]
                print(f"\n  {m.get('ts')} {m.get('speaker')}：{m.get('preview', '')}")
            continue
        c = d["fragments"]
        print(table(
            ["项", "数量"],
            [["草案", c["draft"]], ["待合并", c["ready"]], ["已合并", c["merged"]],
             ["已归档", c["archived"]], ["成果", d["outputs"]]],
        ))
        rows = [[s, d["claims"].get(s) or "空闲"] for s in d["slots"]]
        if rows:
            print("\n写入权")
            print(table(["槽位", "当前持有者"], rows))
        if d["ready"]:
            print("\n等待合并")
            for r in d["ready"]:
                print(f"  - {r}")
    print()


def cmd_claim(args):
    p = resolve_project(args.project)
    if not p.exists():
        die(f"项目不存在：{args.project}")
    p.add_slot(args.slot)
    cur = read_claim(p.slug, args.slot)
    if cur and cur.get("agent") != args.agent and not args.force:
        die(f"已被 {cur['agent']} 持有，到期 {cur.get('expires')}（--force 可抢占）")
    if args.force:
        write_text(claim_path(p.slug, args.slot), json.dumps({
            "project": p.slug, "slot": args.slot, "agent": args.agent,
            "since": datetime.now().astimezone().isoformat(timespec="seconds"),
            "expires": None if (args.ttl if args.ttl is not None else p.ttl_hours()) == 0 else (
                datetime.now().astimezone()
                + timedelta(hours=(args.ttl if args.ttl is not None else p.ttl_hours()))).isoformat(timespec="seconds"),
        }, ensure_ascii=False, indent=2))
    elif not write_claim(p.slug, args.slot, args.agent,
                         args.ttl if args.ttl is not None else p.ttl_hours()):
        die(f"{args.project}/{args.slot} 刚被别人抢到（原子创建失败），重试或加 --force")
    c = read_claim(p.slug, args.slot)
    ok(f"{args.project}/{args.slot} → {args.agent}")
    info(f"到期 {c['expires'] or '不自动过期'}")


def cmd_release(args):
    if getattr(args, "stale", False):
        n = 0
        d = VAULT / "_state" / "claims"
        for f in sorted(d.glob("*.json")) if d.exists() else []:
            project, _, slot = f.stem.partition(".")
            # 与 doctor 同一判据：read_claim 返回 None 即「过期或损坏」
            if read_claim(project, slot) is None:
                f.unlink()
                n += 1
                print(f"  回收 {f.stem}")
        if getattr(args, "json", False):
            emit_json({"reclaimed": n})
            return
        ok(f"回收 {n} 个过期租约")
        return
    p = resolve_project(args.project)
    pth = claim_path(p.slug, args.slot)
    if not pth.exists():
        info("槽位本来就空闲")
        return
    cur = read_claim(p.slug, args.slot) or {}
    if cur.get("agent") and args.agent and cur["agent"] != args.agent and not args.force:
        die(f"当前持有者是 {cur['agent']}，不是你（--force 可强拆）")
    pth.unlink()
    ok(f"释放 {args.project}/{args.slot}")


def cmd_ready(args):
    p = resolve_project(args.project)
    frs = [f for f in p.fragments() if f.status == "draft"]
    if args.slot:
        frs = [f for f in frs if f.path.parent.name == args.slot]
    if args.file:
        frs = [f for f in frs if args.file in f.rel]
    if not frs:
        die("没有可标记的分片（只处理 draft 状态）")
    for f in frs:
        f.meta["status"] = "ready"
        if args.note:
            f.meta["ready_note"] = args.note
        f.save()
        ok(f"{f.rel} → ready")
    index_project(p)


def cmd_merge(args):
    """合并 ready 分片。同一项目同时只允许一个合并者，否则会写出互相覆盖的里程碑。"""
    p = resolve_project(args.project)
    holder = os.environ.get("KB_AGENT") or "kb-merge"
    path = _lock.mission_lock_path(f"merge-{p.slug}")
    try:
        _lock.acquire(path, holder, 10, False)
    except _lock.LockHeld as e:
        die(f"另一个合并正在进行（持有者 {e.holder}，到期 {e.expires}）；"
            f"确认对方已停可用 KB_AGENT=<你> kb merge 重试")
    try:
        _merge_body(args, p)
    finally:
        _lock.release(path, holder, force=True)


def _merge_body(args, p):
    ready = [f for f in p.fragments() if f.status == "ready"]
    if not ready:
        info("没有 status: ready 的分片，无需合并")
        return
    ready.sort(key=lambda f: (f.order, f.agent, f.path.name))

    n = p.next_milestone()
    out_name = f"milestone-{n}.md"
    # v4：里程碑统一落 01-design/history/milestones/，01-design/ 只留当前有效设计
    if (p.root / "01-design").exists():
        out_path = p.root / MILESTONE_REL_DIR / out_name
        out_path.parent.mkdir(parents=True, exist_ok=True)
    else:
        out_path = p.root / OUTPUT_DIR / out_name
    title = args.title or f"{p.conf.get('title') or p.slug} · 里程碑 {n}"

    if args.dry_run:
        print(f"将合成 {out_path.relative_to(VAULT).as_posix()}")
        print(table(
            ["#", "分片", "agent", "主题", "order"],
            [[i + 1, f.rel, f.agent, f.topic or "-", f.order] for i, f in enumerate(ready)],
        ))
        return

    for f in ready:
        if not f.has_fm:
            die(f"{f.rel} 缺少 frontmatter，先补再合并")

    contributors, sources, sections = [], [], []
    for i, f in enumerate(ready):
        if f.agent not in contributors:
            contributors.append(f.agent)
        sources.append(f.rel)
        heading = f.topic or f"来自 {f.agent}"
        body = demote_headings(strip_leading_h1(f.body), 1)
        sections.append(f"## {i + 1}. {heading}\n\n{body}\n")

    overview = ["| # | 分片 | Agent | 主题 | 置信度 |", "|---|---|---|---|---|"]
    for i, f in enumerate(ready):
        overview.append(
            f"| {i + 1} | [[{f.link}\\|{f.path.stem}]] | {f.agent} | "
            f"{f.topic or '-'} | {f.meta.get('confidence') or '-'} |"
        )

    src_lines = [f"- [[{f.link}]] — {f.agent} · {f.topic or '无主题'}" for f in ready]

    meta = {
        "type": "milestone",
        "project": p.slug,
        "project_id": p.id,
        "milestone": n,
        "title": title,
        "status": "merged",
        "merged_at": now_iso(),
        "contributors": contributors,
        "sources": sources,
        "tags": [],
    }
    body = "\n".join([
        f"# {title}",
        "",
        f"> 由 {len(ready)} 个分片合成于 {meta['merged_at']}。"
        f"贡献者：{'、'.join(contributors)}。",
        "> 本文件由单一合并步骤生成，其他 agent 只读。",
        "",
        "## 贡献概览",
        "",
        *overview,
        "",
        "---",
        "",
        *sections,
        "---",
        "",
        "## 来源",
        "",
        *src_lines,
        "",
    ])
    write_text(out_path, compose(meta, body))

    rel_out = out_path.relative_to(VAULT).as_posix()
    for f in ready:
        f.meta["status"] = "merged"
        f.meta["merged_into"] = rel_out
        f.save()

    ok(f"生成 {rel_out}（{len(ready)} 个分片）")
    info(f"贡献者：{'、'.join(contributors)}")
    index_project(p)



def strip_leading_h1(body: str) -> str:
    lines = body.strip("\n").split("\n")
    for i, line in enumerate(lines):
        if not line.strip():
            continue
        if re.match(r"^#\s", line):
            del lines[i]
        break
    return "\n".join(lines).strip("\n")


def demote_headings(body: str, levels: int = 1) -> str:
    out, fence = [], False
    for line in body.split("\n"):
        if line.startswith("```"):
            fence = not fence
        if not fence and re.match(r"^#{1,5}\s", line):
            line = "#" * levels + line
        out.append(line)
    return "\n".join(out)


def chat_index(p: Project):
    dlg = chat_entries(p)
    title = str(p.conf.get("title") or p.slug)
    parts = [
        dump_frontmatter({
            "type": "index",
            "project": p.slug,
            "project_id": p.id,
            "title": title,
            "generated": True,
            "updated": now_iso(),
        }),
        f"# {title}",
        "",
        "> 本文件由 `kb index` 自动生成。发言请用 `kb chat say`。",
        "",
        "## 对话入口",
        "",
        (f"- 阶段总结：[[{p.rel}/summary\\|{title}·总结]]\n"
         if _fs.exists(p.root / "summary.md")
         else f"- 公共对话：`{p.rel}/{CHAT_DIR}/_dialog.jsonl`（v4 机器流，用 kb chat read 看）\n"),
        "",
        "## 参与者与阅读进度",
        "",
    ]
    rows = []
    for sp in chat_participants(p):
        m, _ = load_chatlog(p, sp)
        rows.append([
            (f"[[{p.rel}/{CHAT_DIR}/{chat_log_path(p, sp).stem}|{sp}]]"
             if chat_log_path(p, sp).exists() else f"{sp}（无发言记录）"),
            m.get("last_spoke") or "-",
            m.get("ack_upto_ts") or "-",
        ])
    parts.append(md_table(["参与者", "最后发言", "已确认至"], rows) if rows else "_还没有人发言_")

    parts += ["", "## 最近对话", ""]
    if dlg:
        for e in dlg[-8:]:
            parts.append(f"**{e['ts']} {e['speaker']}**")
            parts.append("")
            parts.append(e["body"] or "_（空）_")
            parts.append("")
    else:
        parts.append("_还没有发言。_")

    d = read_turn(p)
    parts += ["## 现在", "",
              f"- 说话权：{d['speaker'] + '（至 ' + str(d.get('expires')) + '）' if d else '空闲'}",
              f"- 已有 {len(dlg)} 条发言", ""]

    parts += ["## 怎么发言", "",
              "```",
              f"kb chat read {p.short} --agent <你>",
              f"kb chat say  {p.short} --agent <你> -m \"要说的话\" --need <要对方读的文件>",
              "```",
              "",
              "发言前必须先 `kb chat read` 看别人说了什么。"
              "人直接在对话文件末尾追加即可，标题写 `## 2026-11-12 17:40 我`，秒可省。",
              ""]
    write_text(p.root / "index.md", "\n".join(parts))
    ok(f"重建 {p.rel}/index.md")


def resolve_doc_target(ref: str) -> Project:
    """index / links 这类「重建生成物」的命令，项目与 IP 主项都要认。

    不走 resolve_project 的 die 路径：那样会先打印一行「项目不存在」再成功，日志误导人。
    """
    cleaned = str(ref).replace("\\", "/").strip("/")
    slug = cleaned.split("/")[-1]
    for base, rel in ((PROJECTS, "projects"), (VAULT / "ip-projects", "ip-projects")):
        root = base / slug
        if (root / PROJECT_CONF).exists():
            return Project(slug, root)
    if cleaned.startswith(("projects/", "ip-projects/")) and (VAULT / cleaned / PROJECT_CONF).exists():
        return Project(slug, VAULT / cleaned)
    die(f"既不是项目也不是 IP 主项：{ref}")


@_generated_locked
def cmd_index(args):
    p = resolve_doc_target(args.project)
    index_project(p)
    if getattr(args, "commit", False):
        target = _fs.resolve_write(p.root / "index.md").relative_to(VAULT).as_posix()
        with commit_lock():
            git("add", "--", target)
            msg = (f"chore: 重建 {target}\n\nAgent: {args.agent}\nOwnerScope: normal")
            r = git("commit", "-m", msg, "--", target, check=False)
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            die(f"生成物提交失败：{(r.stderr or r.stdout).strip()}")
        ok(f"已提交生成物 {target}")


_STEM_CACHE = {}


def link_target(rel: str) -> str:
    """生成 wikilink 目标：文件名唯一就用纯名，否则用路径（避免歧义）。"""
    if not _STEM_CACHE:
        for f in VAULT.rglob("*.md"):
            if ".obsidian" in f.parts or "_state" in f.parts:
                continue
            _STEM_CACHE[f.stem] = _STEM_CACHE.get(f.stem, 0) + 1
    stem = Path(rel).stem
    return stem if _STEM_CACHE.get(stem, 0) == 1 else rel[:-3]


def index_project(p: Project):
    if p.is_chat():
        return chat_index(p)
    if p.kind in ("mission", "session", "specialist"):
        return mission_index(p)
    frs = p.fragments()
    outs = p.outputs()
    counts = {s: sum(1 for f in frs if f.status == s) for s in STATUSES}
    generated = now_iso()

    rows_f = []
    for f in sorted(frs, key=lambda x: (x.status != "ready", x.order, x.rel)):
        upd = str(f.meta.get("updated") or "")
        upd = upd[5:16].replace("T", " ") if len(upd) > 16 else upd
        # 来源：kb new 落的草稿在槽位根，迁移来的在 history/ 下，标出来免得像丢了一半
        origin = "历史" if "history" in f.path.parts else "草稿"
        rows_f.append([f"[[{f.link}|{f.path.stem}]]", f.agent, f.status,
                       f.topic or "-", f.meta.get("confidence") or "-", upd, origin])

    rows_o = []
    for o in sorted(outs, key=lambda x: int(x["meta"].get("milestone") or 0), reverse=True):
        m = o["meta"]
        rel = o["path"].relative_to(VAULT).as_posix()
        contrib = m.get("contributors")
        if isinstance(contrib, list):
            contrib = "、".join(str(c) for c in contrib)
        at = str(m.get("merged_at") or "")
        at = at[5:16].replace("T", " ") if len(at) > 16 else at
        rows_o.append([f"[[{rel[:-3]}|里程碑 {m.get('milestone')}]]",
                       m.get("status") or "-", contrib or "-", at])

    parts = [
        dump_frontmatter({
            "type": "index",
            "project": p.slug,
            "project_id": p.id,
            "title": str(p.conf.get("title") or p.slug),
            "generated": True,
            "updated": generated,
        }),
        f"# {p.conf.get('title') or p.slug}",
        "",
        "> 本文件由 `kb index` 自动生成，请勿手工编辑。"
        "改动会在下次生成时被覆盖。",
        "",
        "## 概况",
        "",
        md_table(["状态", "数量"], [
            ["草案", counts["draft"]], ["待合并", counts["ready"]],
            ["已合并", counts["merged"]], ["已归档", counts["archived"]],
            ["成果文件", len(outs)],
        ]),
        "",
        "## 分片",
        "",
    ]
    parts.append(md_table(["分片", "Agent", "状态", "主题", "置信度", "更新", "来源"], rows_f)
                 if rows_f else "_暂无分片_")
    parts += ["", "## 成果", ""]
    parts.append(md_table(["成果", "状态", "贡献者", "合成时间"], rows_o)
                 if rows_o else "_暂无成果_")
    # v3 的文档区：00-prompts / 01-design / 02-status 才是主要内容，必须能从这里找到
    doc_rows = []
    for sub in ("00-prompts", "01-design", "02-status"):
        base = p.root / sub
        if not base.exists():
            continue
        for f in sorted(base.rglob("*.md")):
            if _names.strip_prefix(f.name) in ("index.md", "links.md", "03-sessions.md", "03-specialists.md"):
                continue
            rel = f.relative_to(VAULT).as_posix()
            doc_rows.append([f"[[{link_target(rel)}|{f.stem}]]", sub, f.parent.name])
    if doc_rows:
        parts += ["", "## 文档", ""]
        parts.append(md_table(["文档", "分区", "子目录"], doc_rows))

    parts += ["", "> 槽位当前持有者与租约到期时间用 `kb status` 查看。",
              "> 租约是实时状态，不进版本库，也不写进本文件。", ""]

    ready = [f for f in frs if f.status == "ready"]
    if ready:
        parts += ["", "## 等待合并", ""]
        parts += [f"- [[{f.link}]] — {f.agent} · {f.topic or '无主题'}" for f in ready]

    parts.append("")
    write_text(p.root / "index.md", "\n".join(parts))
    ok(f"重建 {p.rel}/index.md")


def _agent_owns_slot(agent: str, slot: str) -> bool:
    """agent 是否拥有这个槽位：直接相等 / 旧前缀 / 身份档案里的 slots / 生命体 write_slots。"""
    a = str(agent or "")
    if not a or not slot:
        return False
    if a == slot or a.startswith(slot + "."):
        return True
    rec = resolve_identity(a)
    if rec and slot in identity_slots(rec):
        return True
    try:
        prec = _persona.load_persona(VAULT, a)
    except (FileNotFoundError, Exception):
        prec = None
    if prec:
        for ws in (prec.meta.get("write_slots") or []):
            if str(ws) in (slot, f"{slot}:{prec.slug}"):
                return True
    return False


def _v41_checks(issues):
    """v4.1：IP 双向绑定、两级 chat 健康、专员摘要的 derived_from 残留。"""
    from . import ip_project as _ip
    for x in _ip.binding_problems(VAULT):
        issues["error"].append(f"IP: {x}")
    for x in _ip.chat_problems(VAULT):
        issues["warn"].append(f"chat: {x}")
    from . import prototype as _proto
    pe, pw = _proto.problems(VAULT)
    for x in pe:
        issues["error"].append(f"原型: {x}")
    for x in pw:
        issues["warn"].append(f"原型: {x}")


def _v4_checks(issues):
    """v4 的四项硬检查：生命体、JSONL 完整性、水上滞后、水上矛盾。"""
    # 1 生命体档案
    if (VAULT / PERSONAS_DIR).exists():
        ids = set()
        for f in IDENTITIES.glob("*.md"):
            ids.add(f.stem)
        pe, pw = _persona.problems(VAULT, ids)
        issues["error"] += [f"生命体: {x}" for x in pe]
        issues["warn"] += [f"生命体: {x}" for x in pw]

    # 2 JSONL 完整性 + 3/4 水上锚点
    for jl in [x for r in session_roots() for x in r.rglob(DIALOGUE_JSONL)] \
            + list((CHAT_ROOT).rglob("_dialog.jsonl")):
        recs, errs = _fs.read_jsonl(jl)
        rel = jl.relative_to(VAULT).as_posix()
        if errs:
            issues["error"].append(f"{rel}: {len(errs)} 行无法解析（首个：第 {errs[0][0]} 行 {errs[0][1]}）")
            continue
        for i, r in enumerate(recs, 1):
            if int(r.get("seq", -1)) != i:
                issues["error"].append(f"{rel}: seq 不连续（第 {i} 行是 {r.get('seq')}）")
                break
        if not recs:
            continue
        facts = _session.extract_auto_facts(recs)
        summary = _fs.resolve_read(jl.parent / "digest.md")
        if not summary.exists():
            summary = _fs.resolve_read(jl.parent / "summary.md")
        if not summary.exists():
            if facts["latest_seq"]:
                issues["warn"].append(f"{rel}: 有 {facts['latest_seq']} 轮但没有水上摘要（digest/summary）")
            continue
        smeta, _, _st, _ex = _fm.parse(_fs.read_text(summary))
        srel = summary.relative_to(VAULT).as_posix()
        synced = int(smeta.get("synced_upto_seq") or 0)
        if facts["latest_seq"] > synced:
            issues["warn"].append(
                f"{srel}: 滞后——水下已到第 {facts['latest_seq']} 轮，只同步到 {synced}；"
                f"跑 kb m sync-summary")
        if facts["has_open_errors"] and str(smeta.get("status") or "").lower() in ("done", "archived"):
            issues["error"].append(
                f"{srel}: 矛盾——水下有未关闭错误，水上却标了 {smeta.get('status')}")


def _doctor_thinking_models(issues: dict) -> None:
    agents = {f.stem for f in (VAULT / AGENTS_DIR).glob("*.md")} if (VAULT / AGENTS_DIR).exists() else set()
    empty = 0
    for f in sorted((VAULT / "sessions").glob("*/_project.yaml")):
        meta, _, _, _ = _fm.parse(read_text(f))
        tm = str(meta.get("thinking_model") or "").strip()
        rel = f.parent.name
        if not tm:
            empty += 1
            continue
        if "@" not in tm:
            issues["error"].append(f"sessions/{rel}: thinking_model 不是 model@agent（{tm}）")
            continue
        model, agent = tm.split("@", 1)
        if resolve_identity(tm) is None:
            issues["error"].append(f"sessions/{rel}: thinking_model {tm} 未登记")
        if agent not in agents:
            issues["error"].append(f"sessions/{rel}: agent {agent} 不在 _agents/")
    if empty:
        issues["warn"].append(f"{empty} 个会话缺 thinking_model（历史会话，建议回填）")


def _doctor_local_sessions(issues: dict) -> None:
    for f in sorted((VAULT / "sessions").glob("*/_project.yaml")):
        rel = f.parent.name
        meta, _, _, _ = _fm.parse(read_text(f))
        val = str(meta.get("local_session_dir") or "").strip()
        if not val:
            issues["error"].append(f"sessions/{rel}: 缺 local_session_dir")
            continue
        if val == "unknown":
            issues["warn"].append(f"sessions/{rel}: local_session_dir 未登记（unknown）")
            continue
        if not Path(val).is_absolute():
            issues["error"].append(f"sessions/{rel}: local_session_dir 不是绝对路径（{val}）")
        elif not Path(val).exists():
            issues["warn"].append(f"sessions/{rel}: local_session_dir 不存在（{val}）")


def _doctor_session_codes(issues: dict) -> None:
    reg_path = VAULT / META_DIR / "unique-codes.json"
    if not reg_path.exists():
        issues["warn"].append("缺 _meta/unique-codes.json，无法校验会话短码")
        return
    try:
        data = json.loads(_fs.read_text(reg_path))
        codes = {str(e.get("code")) for e in (data.get("entities") or [])}
    except (json.JSONDecodeError, OSError, AttributeError):
        issues["error"].append("_meta/unique-codes.json 无法解析")
        return
    for f in sorted((VAULT / "sessions").glob("*/" + ID_FILE)):
        try:
            rec = json.loads(_fs.read_text(f))
            code = str(rec.get("id") or "").replace("-", "")[:12]
        except (json.JSONDecodeError, OSError):
            continue
        if code and code not in codes:
            issues["warn"].append(
                f"sessions/{f.parent.name}: 会话短码 {code} 未登记在 _meta/unique-codes.json")


def _doctor_persona_refs(issues: dict) -> None:
    valid_pids = {str((read_project_id(p.root) or {}).get("id"))
                  for p in all_projects() if read_project_id(p.root)}
    valid_slugs = {p.slug for p in all_projects()}
    valid_ips = set()
    ip_root = VAULT / "ip-projects"
    if ip_root.exists():
        for d in ip_root.iterdir():
            rid = (read_project_id(d) or {}).get("id")
            if rid:
                valid_ips.add(str(rid))
    for rec in _persona.list_personas(VAULT):
        bad = [x for x in rec.allowed_projects if x != "*" and x not in valid_pids]
        if bad:
            issues["error"].append(f"_personas/{rec.slug}.md: allowed_projects 指向不存在项目 {bad}")
        bad_slots = [s for s in rec.write_slots
                     if ":" in s and s.split(":", 1)[0] not in valid_slugs]
        if bad_slots:
            issues["error"].append(f"_personas/{rec.slug}.md: write_slots 指向不存在项目 {bad_slots}")
        bad_ips = [x for x in rec.allowed_ips if x != "*" and x not in valid_ips]
        if bad_ips:
            issues["error"].append(f"_personas/{rec.slug}.md: allowed_ips 指向不存在 IP {bad_ips}")


def _doctor_unique_names(issues: dict) -> None:
    """v6：实体下所有 Markdown 必须带本实体短码前缀，注册表必须一致。"""
    if not _fs.naming_enabled(VAULT):
        return
    entities = _names.find_entities(VAULT)
    reg_path = VAULT / META_DIR / "unique-codes.json"
    reg = {}
    if reg_path.exists():
        try:
            for row in json.loads(_fs.read_text(reg_path)).get("entities", []):
                reg[str(row.get("code"))] = row
        except (OSError, json.JSONDecodeError):
            issues["error"].append("_meta/unique-codes.json 不是合法 JSON")
    else:
        issues["warn"].append("缺少 _meta/unique-codes.json（唯一码注册表）")

    seen = {}
    for root, kind, code in entities:
        rel = root.relative_to(VAULT).as_posix()
        if code in seen and seen[code] != rel:
            issues["error"].append(f"短码冲突：{code} 同时属于 {seen[code]} 与 {rel}")
        seen[code] = rel
        row = reg.get(code)
        if row and row.get("root") != rel:
            issues["error"].append(f"{rel}: 注册表短码 {code} 指向 {row.get('root')}")
        by_name: dict[str, list[str]] = {}
        for p in _names.managed_markdown(root):
            if not _names.is_prefixed(p.name, kind, code):
                issues["error"].append(
                    f"{p.relative_to(VAULT).as_posix()}: 未带唯一码前缀（应为 {code}）")
            by_name.setdefault(p.name, []).append(p.relative_to(VAULT).as_posix())
        for fname, paths_dup in sorted(by_name.items()):
            if len(paths_dup) > 1:
                issues["warn"].append(
                    f"{rel}: 实体内重名文件 {fname}（共 {len(paths_dup)} 处，Obsidian 短链冲突；请用 tools/migrate_unique_names.py 消歧）")


def cmd_doctor(args):
    issues = {"error": [], "warn": []}
    if not PROJECTS.exists():
        die(f"找不到 projects 目录：{PROJECTS}")

    if not IDENTITIES.exists():
        issues["warn"].append("身份: _identities/ 不存在，注册表校验跳过")
    else:
        ie, iw = identity_problems()
        se, sw = slot_problems()
        issues["error"] += [f"身份: {x}" for x in ie + se]
        issues["warn"] += [f"身份: {x}" for x in iw + sw]
        issues["warn"] += [f"身份: {x}" for x in identity_version_drift()]
    _v4_checks(issues)
    _v41_checks(issues)
    _doctor_unique_names(issues)
    _doctor_persona_refs(issues)
    _doctor_thinking_models(issues)
    _doctor_local_sessions(issues)
    _doctor_session_codes(issues)

    # 换行要分「入库」与「工作区」两件事：
    # 入库是 CRLF 才是错（.gitattributes 没覆盖到）；工作区 CRLF 只是编辑器状态，不影响库。
    in_repo_crlf, worktree_crlf, bom = [], [], []
    if has_git():
        r = git("ls-files", "--eol", check=False)
        for line in r.stdout.splitlines():
            parts = line.split("\t")
            if len(parts) != 2 or not parts[1].endswith(".md"):
                continue
            attrs, rel = parts[0].strip(), parts[1]
            if "i/crlf" in attrs or "i/mixed" in attrs:
                in_repo_crlf.append(rel)
            elif "w/crlf" in attrs or "w/mixed" in attrs:
                worktree_crlf.append(rel)
    for f in VAULT.rglob("*.md"):
        if ".obsidian" in f.parts or ".trash" in f.parts:
            continue
        try:
            raw = f.read_bytes()
        except OSError:
            continue
        if raw.startswith(b"\xef\xbb\xbf"):
            bom.append(f.relative_to(VAULT).as_posix())
    if in_repo_crlf:
        issues["error"].append(
            f"{len(in_repo_crlf)} 个 .md 以 CRLF 入库了（.gitattributes 没覆盖到）："
            + "、".join(in_repo_crlf[:5]) + ("…" if len(in_repo_crlf) > 5 else "")
            + "；跑 git add --renormalize .")
    if worktree_crlf:
        issues["warn"].append(
            f"{len(worktree_crlf)} 个 .md 工作区是 CRLF（入库会被归一成 LF，无碍）："
            + "、".join(worktree_crlf[:5]) + ("…" if len(worktree_crlf) > 5 else ""))
    if bom:
        issues["warn"].append(
            f"{len(bom)} 个 .md 带 UTF-8 BOM："
            + "、".join(bom[:5]) + ("…" if len(bom) > 5 else ""))

    id_map = {}
    for p in all_projects():
        d = p.root
        if not p.exists():
            issues["error"].append(f"{d.name}: 缺少 {PROJECT_CONF}")
            continue
        rec = read_project_id(d)
        if rec is None:
            issues["error"].append(
                f"{d.name}: 缺少 {ID_FILE}，用 "
                f"kb id {d.name} --create --creator <名字> --backfill 补录")
        else:
            pid = str(rec.get("id") or "")
            if not UUID4_RE.match(pid):
                issues["error"].append(f"{d.name}: id 不是合法 UUIDv4（{pid!r}）")
            elif len(set(pid.replace("-", ""))) < 8:
                issues["error"].append(
                    f"{d.name}: id 熵过低（仅 {len(set(pid.replace('-', '')))} 种字符），"
                    "疑似占位符而非随机生成")
            if rec.get("scheme") != "uuid4":
                issues["warn"].append(f"{d.name}: scheme 未知（{rec.get('scheme')!r}）")
            if not rec.get("creator"):
                issues["warn"].append(f"{d.name}: {ID_FILE} 缺少 creator")
            id_map.setdefault(pid, []).append(d.name)
        slug = str(p.conf.get("slug") or "")
        if slug != d.name:
            issues["error"].append(
                f"{d.name}: slug 为 {slug!r} 与目录名不符，疑似改名"
                "（kb doctor --fix 同步，标识不受影响）")
        if p.is_chat():
            dpath = d / CHAT_DIR / "_dialog.jsonl"
            if not dpath.exists():
                dpath = d / CHAT_DIR / CHAT_DIALOG
            if not dpath.exists():
                issues["error"].append(f"{p.rel}: 对话话题缺少 talk/{CHAT_DIALOG}")
            else:
                prev = ""
                for e in parse_dialog(read_text(dpath)):
                    if prev and e["ts"] < prev:
                        issues["warn"].append(
                            f"{p.rel}/talk/{CHAT_DIALOG}: {e['ts']} 早于上一条 {prev}，"
                            "文件顺序与时间不一致（展示按时间排，不影响正确性）")
                    prev = max(prev, e["ts"])
            continue
        if p.kind not in ("mission", "session", "specialist") and not p.is_chat():
            for sub in ("00-prompts", "01-design", "02-status"):
                sub_dir = d / sub
                if not sub_dir.exists():
                    issues["warn"].append(f"{p.rel}: 缺 v3 目录 {sub}/（kb init 可补）")
                elif sub != "02-status" and not any(sub_dir.rglob("*.md")):
                    issues["warn"].append(
                        f"{p.rel}: {sub}/ 是空的——接手的人拿不到这一块，别只建目录")

        if p.kind in ("mission", "session", "specialist") and exists(d / M_DIGEST):
            # v3 会话：digest / context-init / dialogue，没有 state.md
            for name in (M_DIGEST, "context-init.md"):
                if not exists(d / name):
                    issues["error"].append(f"{p.rel}: 缺少 {name}")
            # v4 主载体是 dialogue.jsonl；v2/v3 是 dialogue.md / talk.md
            if not any(exists(d / n) for n in (DIALOGUE_JSONL, M_DIALOGUE, M_TALK)):
                issues["error"].append(f"{p.rel}: 缺少 dialogue.jsonl 或 dialogue.md")
            if not (d / "artifacts").is_dir():
                issues["warn"].append(f"{p.rel}: 缺 artifacts/ 目录")
            smeta, _ = m_state_meta(p)
            closed = str(smeta.get("status") or "").lower() in ("done", "archived", "closed")
            if not smeta.get("next") and not closed:
                issues["warn"].append(f"{p.rel}: digest.md 没写「下一步」，接手者会卡住")
            if exists(d / M_STATE):
                # 只有 digest 真的接住了进度才敢说「可删」，否则是让人丢数据
                dmeta, _, _ = parse_frontmatter(read_text(d / M_DIGEST))
                if is_placeholder(dmeta.get("next")):
                    issues["warn"].append(
                        f"{p.rel}: state.md 还在且 digest 仍是空模板——先跑 "
                        f"kb m adopt {d.relative_to(VAULT).as_posix()} --apply 归位，再删 state.md")
                else:
                    issues["warn"].append(
                        f"{p.rel}: 迁移遗留 state.md（digest 已有进度）；删前建议先跑 "
                        f"kb m adopt {d.relative_to(VAULT).as_posix()} 比对两边差异")
            continue
        if p.kind in ("mission", "session", "specialist"):
            for name in (M_BRIEF, M_STATE, M_CONTEXT, M_TALK):
                if not exists(d / name):
                    issues["error"].append(f"{p.rel}: 缺少 {name}")
            for name in ((M_LOG, "artifacts") if exists(d / M_DIGEST) else (M_LOG, M_CODE)):
                if not (d / name).is_dir():
                    issues["error"].append(f"{p.rel}: 缺少 {name}/ 目录")
            smeta, _ = m_state_meta(p)
            if not smeta.get("next"):
                issues["warn"].append(f"{p.rel}: state.md 没写「下一步」，接手者会卡住")
            continue
        slots = p.slots()
        for f in p.fragments():
            rel = f.rel
            if not f.has_fm:
                issues["error"].append(f"{rel}: 缺少 frontmatter")
                continue
            if f.status not in STATUSES:
                issues["error"].append(f"{rel}: status={f.status!r} 非法")
            if f.meta.get("project") != d.name:
                issues["warn"].append(f"{rel}: project 字段与所属项目 {d.name} 不一致")
            # v3 的槽位在 _workspace/<槽位>/ 下，再往下还有 history/ 等子目录
            rel_parts = f.path.relative_to(d).parts
            if rel_parts[0] == "_workspace" and len(rel_parts) > 1:
                dslot = rel_parts[1]
            else:
                dslot = f.path.parent.name
            if dslot not in slots:
                issues["error"].append(f"{rel}: 槽位 {dslot} 未在 _project.yaml 声明")
            fagent = str(f.meta.get("agent") or "")
            # K7：agent 可能是槽位名、旧形状 <slot>.<model>，或 v5 的 <model>@<harness>。
            # 用身份档案里的 slots 判定归属，前缀猜法对 @ 形状必然误报。
            if fagent != dslot and not _agent_owns_slot(fagent, dslot):
                issues["warn"].append(
                    f"{rel}: agent={f.meta.get('agent')!r} 与槽位 {dslot} 不一致")
            if not f.body.lstrip().startswith("# "):
                issues["warn"].append(f"{rel}: 正文没有一级标题")
            raw = f.path.read_bytes()
            if raw.startswith(b"\xef\xbb\xbf"):
                issues["error"].append(f"{rel}: 文件带 BOM，会污染 diff")
            if b"\r\n" in raw:
                issues["warn"].append(f"{rel}: 存在 CRLF 换行")
            if f.status == "ready" and f.meta.get("merged_into"):
                issues["warn"].append(f"{rel}: ready 但仍带 merged_into")

        idx = _fs.resolve_read(d / "index.md")
        if idx.exists():
            im, _, _ = parse_frontmatter(read_text(idx))
            if not im.get("generated"):
                issues["warn"].append(
                    f"projects/{d.name}/index.md: 缺少 generated 标记，可能被手工改过")
            else:
                newest = max([f.path.stat().st_mtime for f in p.fragments()] or [0])
                if idx.stat().st_mtime < newest - 1:
                    issues["warn"].append(
                        f"projects/{d.name}/index.md: 比最新分片旧，建议 kb index {d.name}")
        else:
            issues["warn"].append(f"projects/{d.name}/index.md: 未生成")

    for c in sorted(CLAIMS.glob("*.json")):
        if read_claim(*c.stem.split(".", 1)) is None:
            issues["warn"].append(f"_state/claims/{c.name}: 租约已过期或损坏")

    for pid, names in id_map.items():
        if len(names) > 1:
            issues["error"].append(f"id {pid} 重复出现于 {', '.join(names)}，必须人工裁决")

    if args.fix:
        fixed = 0
        for c in sorted(CLAIMS.glob("*.json")):
            if read_claim(*c.stem.split(".", 1)) is None:
                c.unlink()
                fixed += 1
        if fixed:
            ok(f"清理 {fixed} 个过期租约")
        for p in all_projects():
            d = p.root
            if not p.exists():
                continue
            if str(p.conf.get("slug") or "") != d.name:
                p._conf["slug"] = d.name
                p.save_conf()
                ok(f"{d.name}: slug 已同步为目录名")
            for f in p.fragments():
                if f.meta.get("project") != d.name:
                    f.meta["project"] = d.name
                    f.save()
                    ok(f"{f.rel}: project 字段已同步为 {d.name}")
            index_project(p)
        info("以上清单基于修复前的状态，再跑一次 kb doctor 可确认")

    if getattr(args, "json", False):
        import json as _json
        print(_json.dumps({"schema_ver": JSON_CONTRACT_VERSION,
                           "ok": not issues["error"],
                           "data": {"schema_version": VAULT_SCHEMA_VERSION,
                                    "errors": issues["error"],
                                    "warnings": issues["warn"]},
                           "error": None}, ensure_ascii=False))
        sys.exit(0 if not issues["error"] else 1)

    for level, label in (("error", "错误"), ("warn", "提示")):
        if issues[level]:
            print(f"\n{label}（{len(issues[level])}）")
            for i in issues[level]:
                print(f"  {'x' if level == 'error' else '!'} {i}")
    if not issues["error"] and not issues["warn"]:
        ok("结构检查通过，无问题")
    elif not issues["error"]:
        ok("无错误")
    else:
        sys.exit(1)


SHARED_COMMIT_PATTERNS = [
    # 文档区、生成物、会话档案
    r"^projects/(?:[^/]+/)?[^/]+/(00-prompts|01-design|02-status)/",
    r"^projects/(?:[^/]+/)?[^/]+/(index|links)\.md$",
    r"^ai-chat/[^/]+/talk/_dialog\.md$",
    r"^ai-chat/[^/]+/index\.md$",
]


_CUR_PERSONA: list = [None]
_PERSONA_SLOTS_CACHE: dict = {}


def _persona_extra_slots(slug):
    """生命体的 write_slots 拆成「项目:槽位」与「槽位」两种形态，缓存一次。"""
    if not slug:
        return []
    if slug in _PERSONA_SLOTS_CACHE:
        return _PERSONA_SLOTS_CACHE[slug]
    out = []
    try:
        rec = _persona.load_persona(VAULT, slug)
        for ws in (rec.meta.get("write_slots") or []):
            ws = str(ws)
            out.append(ws)
            out.append(ws.split(":", 1)[1] if ":" in ws else ws)
    except FileNotFoundError:
        pass
    _PERSONA_SLOTS_CACHE[slug] = out
    return out


def _project_doc_check(path: str, me: str, persona_rec=None):
    """PROJECT_DOC 写入域：v8 只认 SI（--persona）；无 persona 一律拒绝。"""
    m = re.match(r"^projects/([^/]+)/(?:00-prompts|01-design|02-status)/", path)
    if not m:
        return None
    if me.startswith(OWNER_PREFIXES):
        return True
    if persona_rec is None:
        return False
    proj = m.group(1)
    pid = (read_project_id(PROJECTS / proj) or {}).get("id")
    okp, _why = _persona.check_persona_permission(
        persona_rec, project_id=pid, rel_path=path, mode="write")
    return okp


def commit_allowed(path, me, ident, extra, persona_rec=None):
    """路径是否允许提交。唯一实现在 kb_core.git_ops。

    槽位有两个来源：`_identities.slots`（引擎身份）与 `_personas.write_slots`（生命体）。
    只取前者会让「仅由 persona 授权」的槽位在 --path 前置过滤阶段被滤空，
    最后报一句与真实原因无关的「范围里没有可提交的改动」。
    """
    doc_ok = _project_doc_check(path, me, persona_rec)
    if doc_ok is not None:
        return doc_ok
    slug = persona_rec.slug if persona_rec is not None else _CUR_PERSONA[0]
    # v8：正式项目权限只认主体槽位；TM 的 identity slots 仅兼容旧 _workspace 草稿。
    slots = _persona_extra_slots(slug)
    if "_workspace/" in path and not slug:
        slots += list(identity_slots(ident))
    return _git_ops.allowed(path, me, slots, extra,
                            is_owner=me.startswith(OWNER_PREFIXES))


def _session_from_paths(paths: list[str]) -> str:
    """仅当本次改动全部落在一个会话目录内时，给提交补 Session trailer。"""
    slugs = set()
    for p in paths:
        m = re.match(r"^sessions/([^/]+)/", p)
        if m:
            slugs.add(m.group(1))
    return next(iter(slugs)) if len(slugs) == 1 else ""


def _session_owner(p: Project) -> Project | None:
    """会话属于哪个项目：看 _project.yaml 的 project_slug。"""
    slug = str(p.conf.get("project_slug") or "")
    if slug:
        cand = PROJECTS / slug
        if (cand / PROJECT_CONF).exists():
            return Project(slug, cand)
    return None


def _link_ids(a: Project, b: Project) -> None:
    """双向写 links（按 id），并重建两边 links.md。"""
    ia = str((read_project_id(a.root) or {}).get("id") or "")
    ib = str((read_project_id(b.root) or {}).get("id") or "")
    if not ia or not ib:
        return
    for me, other_id in ((a, ib), (b, ia)):
        conf = me.conf
        ids = [str(x) for x in (conf.get("links") or [])]
        if other_id not in ids:
            ids.append(other_id)
            conf["links"] = ids
            me.save_conf()
    write_link_file(a)
    write_link_file(b)


def write_sessions_index(proj: Project):
    """生成 projects/<p>/03-specialists.md（v4.1 起；旧文件名 03-sessions.md）。"""
    rows = []
    for d in sorted(c for r in session_roots() for c in r.rglob(PROJECT_CONF)):
        sroot = d.parent
        # v4 会话的主载体是 dialogue.jsonl；v2/v3 才是 dialogue.md / talk.md
        if not any((sroot / n).exists() for n in (DIALOGUE_JSONL, M_DIALOGUE, M_TALK)):
            continue
        _meta0 = frontmatter_meta(sroot / PROJECT_CONF) or {}
        _pslug = str(_meta0.get("project_slug") or "")
        _refs = [str(x) for x in (proj.conf.get("session_refs") or [])]
        if _pslug != proj.slug and sroot.name not in _refs:
            continue
        conf = Project(sroot.name, sroot).conf
        dlg = m_talk_entries(Project(sroot.name, sroot))
        speakers = sorted({e["speaker"] for e in dlg})
        # 日期取目录名前缀（YYYYMMDD），没有才退回 created
        m_date = re.match(r"^(\d{4})(\d{2})(\d{2})-", sroot.name)
        created = f"{m_date.group(1)}-{m_date.group(2)}-{m_date.group(3)}" if m_date \
            else str(conf.get("created") or "")[:10]
        rec = read_project_id(sroot) or {}
        sid = str(rec.get("id") or "")[:8] or "-"
        digest = _fs.resolve_read(sroot / M_DIGEST)
        summary = ""
        if digest.exists():
            _, dbody, _ = parse_frontmatter(read_text(digest))
            summary = m_first_section(dbody, "做到哪") or ""
            summary = " ".join(summary.split())[:40] or ""
            digest_link = f"[[{digest.relative_to(VAULT).as_posix()[:-3]}|{sroot.name}]]"
        else:
            digest_link = sroot.name
        turns = "纪要" if is_minutes(Project(sroot.name, sroot)) else str(len(dlg))
        rows.append([
            digest_link,
            created or "-",
            sid,
            str(conf.get("title") or sroot.name),
            summary or "-",
            str(conf.get("fidelity") or "summary"),
            "、".join(speakers) or "-",
            turns,
        ])
    rows.sort(key=lambda r: (r[1], r[2]), reverse=True)

    body = [
        f"# {proj.conf.get('title') or proj.slug} · 关联会话",
        "",
        "> 本文件由 `kb sync` 生成，按日期倒序。点会话名进 digest.md 看结构化蒸馏。",
        "",
    ]
    if rows:
        body.append("| 会话 | 日期 | ID | 主题 | 摘要 | 保真度 | 参与模型 | 轮数 |")
        body.append("|---|---|---|---|---|---|---|---|")
        body += ["| " + " | ".join(r) + " |" for r in rows]
    else:
        body.append("_还没有关联会话_")
    body.append("")
    out = proj.root / SPECIALISTS_INDEX_FILE
    write_text(out, compose({
        "type": "specialist-index",
        "project": proj.slug,
        "generated": now_iso(),
        "sessions": len(rows),
    }, "\n".join(body)))


def cmd_sync(args):
    """把会话与主项目双向绑定，并重建 projects/<项目>/03-sessions.md。"""
    sess = resolve_project(args.session)
    if sess.kind not in ("mission", "session", "specialist"):
        die(f"{args.session} 不是会话档案")
    proj = _session_owner(sess)
    if proj is None:
        die("无法确定所属项目：请在会话 _project.yaml 写 project_slug，或先 kb sync")

    _link_ids(sess, proj)

    write_sessions_index(proj)
    ip_id, ip_slug = _ip_project.project_ip(VAULT, proj.slug)
    if ip_slug:
        ip_root = VAULT / "ip-projects" / ip_slug
        if (ip_root / PROJECT_CONF).exists():
            index_project(Project(ip_slug, ip_root))
    ok(f"已绑定 {sess.slug} → {proj.slug}，03-specialists.md 已重建")
    index_project(proj)


def _strip_fm(text: str) -> str:
    if text.startswith("---\n"):
        i = text.find("\n---\n", 3)
        if i > 0:
            return text[i + 5:].strip()
    return text.strip()


def _persona_section(body: str, heading: str) -> str:
    marker = f"## {heading}"
    if marker not in body:
        return ""
    seg = body.split(marker, 1)[1]
    nxt = seg.find("\n## ")
    seg = seg[:nxt] if nxt > 0 else seg
    return f"### {heading}\n\n{seg.strip()}\n\n"


def _session_belongs_to(sess, slug: str) -> bool:
    """会话是否属于这个生命体：conf 优先，其次名字词元，最后 speaker 命中。"""
    conf = sess.path / PROJECT_CONF
    if conf.exists():
        try:
            meta, _b, _s, _e = _fm.parse(_fs.read_text(conf))
            owner = str(meta.get("persona_slug") or "")
            if owner:
                return owner == slug
        except Exception:
            pass
    if slug in sess.slug.split("-"):
        return True
    jl = sess.path / DIALOGUE_JSONL
    if jl.exists():
        recs, _e = _fs.read_jsonl(jl)
        for r in recs[:5]:
            if str((r.get("speaker") or {}).get("persona") or "") == slug:
                return True
    return False


def _emit_context(args, key: str, scope: str, persona_slug, text: str):
    """context 的统一落盘/输出：--json / --out / stdout 三种出口。"""
    if getattr(args, "json", False):
        emit_json({"project": key, "scope": scope, "persona": persona_slug,
                   "characters": len(text), "markdown": text})
        return
    if getattr(args, "out", None):
        out = Path(str(args.out).replace("\\", "/"))
        out = (out if out.is_absolute() else (VAULT / out)).resolve()
        if True:
            try:
                out = VAULT / out.resolve().relative_to(VAULT.resolve())
            except ValueError:
                die(f"--out 只接受库内路径：{args.out}（要落盘到别处请用重定向）")
        write_text(out, text)
        ok(f"已写入 {out.relative_to(VAULT).as_posix()}（{len(text)} 字符）")
        return
    _safe_print([text])


def _ctx_ip(ip_slug: str, prec, limit_projects: int = 8) -> str:
    """IP 主项上下文包：原则 / 路线图 / 契约（截断 120 行）/ 讨论摘要 / 子项目交接。"""
    ip_root = VAULT / "ip-projects" / ip_slug
    if not (ip_root / PROJECT_CONF).exists():
        die(f"找不到 IP 主项：{ip_slug}")
    ip_id = (read_project_id(ip_root) or {}).get("id")
    if prec is not None:
        okp, why = _persona.check_persona_permission(
            prec, project_id=None, rel_path=f"ip-projects/{ip_slug}",
            mode="read", ip_id=ip_id)
        if not okp:
            die(f"生命体 {prec.slug} 无权读取 IP {ip_slug}：{why}")
    parts = []
    if prec is not None:
        parts.append(f"## 零、生命体 · {prec.name}（{prec.slug}）\n\n"
                     + _persona_section(prec.body, "人格与设定")
                     + _persona_section(prec.body, "长期记忆索引"))
    parts.append(f"# IP 上下文包 · {ip_slug}\n\n> 由 kb context --scope ip:{ip_slug} 生成于 {now_iso()}。\n")
    up = _ip_project.universal_path(ip_root)
    if _fs.exists(up):
        parts.append(f"## 一、永久通用规则\n\n{_strip_fm(read_text(up))}\n")
    road = _fs.resolve_read(ip_root / "02-roadmap.md")
    if _fs.exists(road):
        parts.append(f"## 二、IP 路线图（旧，v7 后退役）\n\n{_strip_fm(read_text(road))}\n")
    scoped = _ip_project.scoped_files(ip_root)
    if scoped:
        parts.append("## 二之一、限定执行规范\n")
        for sf in scoped:
            parts.append(f"### {sf.stem}\n\n{_strip_fm(read_text(sf))}\n")
    cdir = _ip_project.contracts_dir(ip_root)
    if cdir.exists():
        parts.append("## 三、跨项目共享契约\n")
        for cf in sorted(cdir.glob("*.md")):
            lines = _strip_fm(read_text(cf)).splitlines()
            snippet = "\n".join(lines[:120])
            suffix = "\n\n_(已截断，完整正文见库内文件)_" if len(lines) > 120 else ""
            parts.append(f"### {cf.stem}\n\n{snippet}{suffix}\n")
    chat_sum = ip_root / "chat" / "summary.md"
    if _fs.exists(chat_sum):
        parts.append(f"## 四、跨项目讨论摘要\n\n{_strip_fm(read_text(chat_sum))}\n")
    conf, _b, _s, _e = _fm.parse(read_text(ip_root / PROJECT_CONF))
    ids = [str(x) for x in (conf.get("projects") or [])]
    if ids:
        parts.append("## 五、关联子项目最新交接\n")
        cnt = 0
        for pid in ids:
            pr = project_by_id(pid)
            if not pr or cnt >= limit_projects:
                continue
            ho = pr.root / "02-status" / "handoff-now.md"
            if _fs.exists(ho):
                parts.append(f"### {pr.slug}\n\n" + "\n".join(
                    _strip_fm(read_text(ho)).splitlines()[:45]) + "\n")
                cnt += 1
    return "\n".join(parts).strip() + "\n"


def _find_subject(target: str):
    base = VAULT / SUBJECTS_DIR
    if not base.exists():
        return None
    for f in sorted(base.glob("sub-*.md")):
        meta, body, _s, _e = _fm.parse(read_text(f))
        if str(meta.get("slug") or "") == target or str(meta.get("life_id") or "") == target:
            return meta, body, f
    return None


def cmd_resume(args):
    """小接手包：从 handoff/digest/最近提交派生，默认不超过 max_chars。"""
    sub = _find_subject(args.target)
    if sub:
        meta, body, sf = sub
        slug = str(meta.get("slug"))
        code = _names.subject_code(meta.get("life_id"))
        mem = VAULT / SUBJECTS_DIR / slug / f"sub-{code}-memory.md"
        src = mem if mem.exists() else sf
        latest = None
        for f in sorted((VAULT / "sessions").glob("*/_project.yaml"), reverse=True):
            sm, _, _, _ = _fm.parse(read_text(f))
            if str(sm.get("subject") or "") == slug:
                latest = f.parent
                break
        nxt = ""
        local = ""
        if latest is not None:
            lconf, _, _, _ = _fm.parse(read_text(latest / PROJECT_CONF))
            local = str(lconf.get("local_session_dir") or "")
            dm = _fs.resolve_read(latest / M_DIGEST)
            if dm.exists():
                nxt = str(_fm.parse(read_text(dm))[0].get("next") or "")
        text = _strip_fm(read_text(src)).strip()
        data = {"target": slug, "kind": "subject",
                "title": str(meta.get("name") or slug), "version": KB_VERSION,
                "head": git("rev-parse", "--short", "HEAD", check=False).stdout.strip(),
                "status": str(meta.get("status") or ""), "next": nxt,
                "local_session_dir": local,
                "source": src.relative_to(VAULT).as_posix(), "body": text[:max(1000, int(getattr(args, "max_chars", 6000) or 6000))],
                "recent_commits": git("log", "-3", "--pretty=format:%h %s", check=False).stdout.strip().splitlines()}
        if getattr(args, "json", False):
            emit_json(data)
            return
        lines = [f"# 接手包 · {slug}", "",
                 f"> {data['title']}｜kb {data['version']}｜HEAD `{data['head']}`",
                 f"> 来源：`{data['source']}`", ""]
        if data.get("local_session_dir"):
            lines += [f"> 本地会话：`{data['local_session_dir']}`", ""]
        if data["next"]:
            lines += ["## 下一步", "", data["next"], ""]
        lines += ["## 长期记忆索引（截断）", "", data["body"], ""]
        if data["recent_commits"]:
            lines += ["## 最近提交", ""] + [f"- `{x}`" for x in data["recent_commits"]] + [""]
        text_out = "\n".join(lines)
        if getattr(args, "out", None):
            write_text(Path(args.out), text_out)
            ok(f"接手包 → {args.out}")
            return
        print(text_out)
        return
    p = resolve_project(args.target)
    is_sess = p.kind in ("session", "mission", "specialist")
    src = _fs.resolve_read(p.root / M_DIGEST) if is_sess else _fs.resolve_read(
        p.root / "02-status" / "handoff-now.md")
    if not src.exists():
        die(f"{p.slug} 缺少 {'digest.md' if is_sess else '02-status/handoff-now.md'}")
    meta, body, _st, _ex = _fm.parse(read_text(src))
    next_text = str(meta.get("next") or "")
    if not next_text and not is_sess:
        next_text = m_first_section(body, "下一步")
    body_plain = _strip_fm(read_text(src)).strip()
    max_chars = max(1000, int(getattr(args, "max_chars", 6000) or 6000))
    body_plain = body_plain[:max_chars]
    recent = git("log", "-3", "--pretty=format:%h %s", check=False).stdout.strip().splitlines()
    data = {
        "target": p.slug, "kind": "session" if is_sess else "project",
        "title": str(p.conf.get("title") or p.slug),
        "version": KB_VERSION, "head": git("rev-parse", "--short", "HEAD", check=False).stdout.strip(),
        "status": str(meta.get("status") or ""), "next": next_text.strip(),
        "local_session_dir": str(p.conf.get("local_session_dir") or ""),
        "source": src.relative_to(VAULT).as_posix(), "body": body_plain,
        "recent_commits": recent,
    }
    if getattr(args, "json", False):
        emit_json(data)
        return
    lines = [f"# 接手包 · {p.slug}", "",
             f"> {data['title']}｜kb {data['version']}｜HEAD `{data['head']}`",
             f"> 来源：`{data['source']}`", ""]
    if data.get("local_session_dir"):
        lines += [f"> 本地会话：`{data['local_session_dir']}`", ""]
    if data["status"]:
        lines += [f"状态：`{data['status']}`", ""]
    if data["next"]:
        lines += ["## 下一步", "", data["next"], ""]
    lines += ["## 当前正文（截断）", "", body_plain, ""]
    if recent:
        lines += ["## 最近提交", ""] + [f"- `{x}`" for x in recent] + [""]
    text = "\n".join(lines)
    if getattr(args, "out", None):
        write_text(Path(args.out), text)
        ok(f"接手包 → {args.out}")
        return
    print(text)


def _ctx_topic(topic: str, prec) -> str:
    troot = CHAT_ROOT / topic
    if not (troot / PROJECT_CONF).exists():
        die(f"找不到讨论话题：ai-chat/{topic}")
    parts = []
    if prec is not None:
        parts.append(f"## 零、生命体 · {prec.name}（{prec.slug}）\n\n"
                     + _persona_section(prec.body, "人格与设定")
                     + _persona_section(prec.body, "长期记忆索引"))
    parts.append(f"# 自由话题上下文 · topic:{topic}\n\n> 生成于 {now_iso()}。\n")
    idx = troot / "index.md"
    if _fs.exists(idx):
        parts.append(f"## 一、话题总览\n\n{_strip_fm(read_text(idx))}\n")
    summ = troot / CHAT_DIR / "summary.md"
    if _fs.exists(summ):
        parts.append(f"## 二、话题摘要\n\n{_strip_fm(read_text(summ))}\n")
    jl = troot / CHAT_DIR / "_dialog.jsonl"
    if jl.exists():
        recs, _e = _fs.read_jsonl(jl)
        if recs:
            parts.append("## 三、最近公共讨论摘录\n")
            for r in recs[-10:]:
                sp = r.get("speaker") or {}
                who = sp.get("persona") or sp.get("engine") or "unknown"
                parts.append(f"- `#{r.get('seq')}` **{who}**：{str(r.get('content') or '')[:240]}")
            parts.append("")
    return "\n".join(parts).strip() + "\n"


def cmd_context(args):
    """把接手一个项目需要的上下文按优先级拼成一份文档。"""
    from . import context_builder

    raw_scope = (getattr(args, "scope", None) or "").strip()
    raw_target = (getattr(args, "project", None) or "").strip()
    effective = raw_scope or raw_target
    if not effective:
        die("必须给项目名或 --scope <ip:...|project:...|topic:...|specialist:...>")
    persona_slug0 = getattr(args, "persona", None)
    prec0 = None
    if persona_slug0:
        try:
            prec0 = _persona.load_persona(VAULT, persona_slug0)
        except FileNotFoundError:
            die(f"找不到生命体 {persona_slug0!r}")
    kind0, sep0, rest0 = effective.partition(":")
    if not sep0:
        kind0, rest0 = "project", effective
    if kind0 == "ip":
        text = _ctx_ip(rest0, prec0)
        return _emit_context(args, rest0, f"ip:{rest0}", persona_slug0, text)
    if kind0 == "topic":
        text = _ctx_topic(rest0, prec0)
        return _emit_context(args, rest0, f"topic:{rest0}", persona_slug0, text)
    if kind0 == "specialist":
        proj_name, _, sess_name = rest0.partition("/")
        args.project = proj_name
    elif kind0 == "project":
        args.project = rest0
    else:
        die(f"未知作用域：{kind0}（支持 ip: / project: / topic: / specialist:）")

    proj = resolve_project(args.project)
    persona_slug = getattr(args, "persona", None)
    prelude = ""
    if persona_slug:
        try:
            prec = load_persona_checked(persona_slug, getattr(args, "agent", ""))
        except FileNotFoundError:
            die(f"找不到生命体 {persona_slug!r}")
        ip_id, ip_slug = _ip_project.project_ip(VAULT, proj.slug)
        okp, why = _persona.check_persona_permission(
            prec, project_id=(read_project_id(proj.root) or {}).get("id"),
            rel_path=proj.rel, mode="read", ip_id=ip_id)
        if not okp:
            die(f"生命体 {persona_slug} 无权读取 {proj.slug}：{why}")
        # 第 1 段：生命体
        prelude += f"## 零、生命体 · {prec.name}（{prec.slug}）\n\n"
        prelude += _persona_section(prec.body, "人格与设定")
        prelude += _persona_section(prec.body, "长期记忆索引")
        # 第 2 段：IP 主项
        if ip_slug:
            ip_root = VAULT / "ip-projects" / ip_slug
            prelude += f"## 零之二、IP 主项 · {ip_slug}\n\n"
            up = _ip_project.universal_path(ip_root)
            if _fs.exists(up):
                prelude += _strip_fm(read_text(up)) + "\n\n"
            road = _fs.resolve_read(ip_root / "02-roadmap.md")
            if _fs.exists(road):
                prelude += _strip_fm(read_text(road)) + "\n\n"
            for f in _ip_project.scoped_files(ip_root, proj.slug):
                prelude += _strip_fm(read_text(f)) + "\n\n"
            for f in sorted(_ip_project.contracts_dir(ip_root).glob("*.md")):
                prelude += _strip_fm(read_text(f)) + "\n\n"
            chat_sum = ip_root / "chat" / "summary.md"
            if _fs.exists(chat_sum):
                prelude += "### 跨项目讨论摘要\n\n" + _strip_fm(read_text(chat_sum)) + "\n\n"

    text = context_builder.build(
        proj.root,
        str(proj.conf.get("title") or proj.slug),
        proj.slug,
        now_iso(),
        args.sessions if args.sessions and args.sessions > 0 else 2,
    )
    # 第 4 段：项目专员的水下最近 K 轮
    tail_n = int(getattr(args, "tail_turns", 0) or 0)
    if tail_n > 0 and persona_slug:
        for sess in sorted(discovery.sessions(), key=lambda x: x.slug, reverse=True):
            if sess.project != proj.slug:
                continue
            # K9：专员目录名不一定是 slug 后缀（如 20261117-01-kouya-trinity-audit）。
            # 先看 _project.yaml 的 persona_slug，再看名字里的 slug 词元。
            if not _session_belongs_to(sess, persona_slug):
                continue
            jl = sess.path / DIALOGUE_JSONL
            if not jl.exists():
                continue
            recs, _e = _fs.read_jsonl(jl)
            if not recs:
                continue
            prelude += f"## 零之三、我的专员档案 · {sess.slug}（最近 {min(tail_n, len(recs))} 轮）\n\n"
            for r in recs[-tail_n:]:
                sp = r.get("speaker") or {}
                who = sp.get("persona") or sp.get("engine")
                prelude += f"- `{r.get('ts')}` **{who}**：{str(r.get('content') or '')[:200]}\n"
            prelude += "\n"
            break

    if prelude:
        text = text.replace("## 一、", "## 一、", 1)
        text = prelude + text
    if getattr(args, "json", False):
        emit_json({"project": proj.slug, "persona": persona_slug,
                   "characters": len(text), "markdown": text})
        return
    if args.out:
        out = Path(str(args.out).replace("\\", "/"))
        out = (out if out.is_absolute() else (VAULT / out)).resolve()
        if True:
            try:
                out = VAULT / out.resolve().relative_to(VAULT.resolve())
            except ValueError:
                die(f"--out 只接受 vault 内的路径：{args.out}（要落盘到别处请用重定向）")
        write_text(out, text)
        ok(f"已写入 {out.relative_to(VAULT).as_posix()}（{len(text)} 字符）")
    else:
        _safe_print([text])


def cmd_check_file(args):
    """校验一个文件是否符合本库的写入约定：LF、无 BOM、frontmatter 闭合、字段在 FIELD_ORDER 里。

    只看 vault 内的文件：外面传绝对路径一律拒绝，避免拿它当通用文件检查器。
    """
    raw_path = str(args.path).replace("\\", "/")
    if raw_path.startswith("./"):
        raw_path = raw_path[2:]
    p = Path(raw_path)
    if p.is_absolute():
        try:
            raw_path = p.resolve().relative_to(VAULT.resolve()).as_posix()
        except ValueError:
            die(f"只接受 vault 内的路径：{raw_path}")
    f = VAULT / raw_path
    if not f.exists():
        die(f"文件不存在：{raw_path}")

    problems, notes = [], []
    raw = f.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        problems.append("含 UTF-8 BOM")
    if b"\r\n" in raw:
        problems.append("含 CRLF 换行（要求 LF）")
    text = raw.decode("utf-8", errors="replace")
    if not text.endswith("\n"):
        notes.append("文件末尾没有换行")

    # 首行 --- 后紧跟 <!-- 的是对话分隔线，不是 frontmatter
    head_text = text[4:] if text.startswith("---\n") else ""
    has_fm = text.startswith("---\n") and not head_text.lstrip().startswith("<!--")
    if has_fm:
        if "\n---\n" not in text:
            problems.append("frontmatter 没有闭合")
        else:
            head = text.split("\n---\n", 1)[0]
            keys = [ln.split(":", 1)[0].strip() for ln in head.split("\n")[1:]
                    if ":" in ln and not ln.startswith((" ", "\t", "-"))]
            unknown = [k for k in keys if k not in _fm.FIELD_ORDER]
            if "_workspace/" in str(args.path).replace("\\", "/"):
                unknown = []      # 草稿区允许扩展字段：stage / baseline / waiting_on 等

            if unknown:
                notes.append(f"字段不在 FIELD_ORDER 里（会排到末尾）：{'、'.join(unknown)}")
    else:
        notes.append("没有 frontmatter（正文文件可忽略）")

    for x in problems:
        print(f"  x   {x}")
    for x in notes:
        print(f"  !   {x}")
    if problems:
        sys.exit(1)
    ok(f"{raw_path} 通过（LF、无 BOM、结构完整）")


def _report_skipped(skipped, chosen=0):
    """跳过要说清是哪一类：白名单外（你的但不该由你提交）与 --path 之外（本次没让它进来）。

    合成一个数字，人会以为是自己漏提交，反复排查。
    """
    scope = [x for k, x in skipped if k == "scope"]
    outside = [x for k, x in skipped if k == "outside"]
    head = f"未提交 {len(skipped)} 个"
    if chosen:
        head += f"（本次提交 {chosen} 个）"
    print(f"  ..  {head}：")
    if scope:
        print(f"       {len(scope)} 个不在你的提交范围：")
        for x in scope[:5]:
            print(f"         - {x}")
    if outside:
        print(f"       {len(outside)} 个在 --path 之外：")
        for x in outside[:5]:
            print(f"         - {x}")


def _actor_keys(who: str) -> set[str]:
    """同一主体的多种写法归一：persona slug、引擎全名、模型名、harness。

    `creator: example-agent` 与调用方 `example-model@example-agent` 是同一个人，
    直接字符串比较会误判「不属于你」。已知代价：同 harness 的两个人格会被视为同一主体
    —— 身份本身不可离线证明（README「已知边界」），这里不假装能区分。
    """
    x = str(who or "").strip().lower()
    if not x:
        return set()
    keys = {x}
    if "@" in x:
        model, harness = x.split("@", 1)
        keys.update({model, harness})
    return keys


def _session_backup_guard(paths, me: str, persona_slug: str | None) -> list[str]:
    """sessions/ 是会话的无损备份：写权只归创建者，其余人只读（2026-11-22 裁定）。

    调用方 = --persona 的 slug，否则身份 id；owner.* 保留兜底写权。
    """
    caller = persona_slug or me
    bad = []
    for rel in paths:
        m = re.match(r"^sessions/([^/]+)/", rel)
        if not m:
            continue
        if me.startswith(OWNER_PREFIXES):
            continue
        _dirname = m.group(1)
        conf = VAULT / "sessions" / _dirname / PROJECT_CONF
        owner_slug = creator = ""
        if conf.exists():
            try:
                meta, _b, _s, _e = _fm.parse(_fs.read_text(conf))
                owner_slug = str(meta.get("persona_slug") or "")
                creator = str(meta.get("creator") or "")
            except Exception:
                pass
        if not owner_slug and not creator:
            continue          # 两者都没登记：不追溯，保持可写
        mine = _actor_keys(caller)
        theirs = _actor_keys(owner_slug) | _actor_keys(creator)
        if mine & theirs:
            continue
        bad.append(f"{rel}（属于 {owner_slug or creator or '未知'} 的会话备份）")
    return bad


def _mail_module():
    from . import mail as _mail
    return _mail


def cmd_mail_init(args):
    require_owner(args, "建邮箱账号")
    m = _mail_module()
    made = m.init_accounts(getattr(args, "who", None))
    if getattr(args, "json", False):
        emit_json({"accounts": made})
        return
    ok(f"已建号 {len(made)} 个")


def cmd_mail_whoami(args):
    m = _mail_module()
    print(m.account_of(args.persona))


def cmd_mail_send(args):
    m = _mail_module()
    _require_mail_right(args.persona, args.agent, "发邮件")
    body_file = getattr(args, "body_file", None)
    if body_file:
        bf = Path(body_file)
        if not bf.exists():
            die(f"正文文件不存在：{body_file}")
        body = _fs.read_text(bf)
    else:
        body = args.message or ""
    att = [Path(x) for x in (getattr(args, "attach", None) or [])]
    missing = [str(p) for p in att if not p.exists()]
    if missing:
        die("附件不存在：" + "、".join(missing))
    try:
        r = m.send(args.persona, args.to, args.subject, body, att)
    except FileNotFoundError as e:
        die(str(e))
    if has_git():
        to_path = m.account_dirs(r["to"])["inbox"] / r["file"]
        sent_path = m.account_dirs(r["from"])["sent"] / r["file"]
        seal_commit(
            [to_path, sent_path],
            f"mail({args.persona}): 投递 {r['file']} -> {r['to']}",
            quiet=bool(getattr(args, "json", False)),
        )
    if getattr(args, "json", False):
        emit_json(r)
        return
    ok(f"已投递 {r['file']} → {r['to']}")


def cmd_mail_list(args):
    m = _mail_module()
    _require_mail_right(args.persona, getattr(args, "agent", ""), "查看邮件")
    try:
        rows = m.listing(args.persona, getattr(args, "box", "inbox"))
    except FileNotFoundError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"box": getattr(args, "box", "inbox"),
                   "count": len(rows),
                   "mails": [{k: v for k, v in r.items() if k != "path"} for r in rows]})
        return
    if not rows:
        info("（空）")
        return
    for r in rows:
        mark = "已读" if r["read"] else "未读"
        print(f"  {mark}  {r['sent_at']}  {r['from']:<28}  {r['subject']}  {r['file']}")


def cmd_mail_read(args):
    m = _mail_module()
    reader = str(getattr(args, "agent", "") or "")
    _require_mail_right(args.persona, reader, "读邮件")
    if getattr(args, "latest", False):
        box = m.listing(args.persona, "inbox")
        if not box:
            die("收件箱是空的")
        args.file = box[0]["file"]
    try:
        r = m.read(args.persona, args.file, reader)
    except FileNotFoundError as e:
        die(str(e))
    except ValueError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"meta": r["meta"], "body": r["body"], "moved": r["moved"]})
        return
    if r["moved"]:
        info("已标记为已读（移入 inbox/read/）")
    print(r["body"].rstrip("\n"))


def _commit_locked(fn):
    def wrapper(args):
        with commit_lock():
            return fn(args)
    wrapper.__name__ = fn.__name__
    return wrapper


@_commit_locked
def cmd_commit(args):
    global _CUR_PERSONA
    _CUR_PERSONA[0] = getattr(args, "persona", None)
    if not has_git():
        die("外部仓库不存在，先跑 kb git-init")
    if not args.message.strip():
        die("提交信息不能为空")
    if not args.agent:
        die("必须指定 --agent：没有归属标记的提交在验收里会被判「归属不明」。")

    ident = require_identity(args.agent, "提交")
    me = str(ident["meta"].get("id")) if ident else args.agent.strip()
    prec = load_persona_checked(args.persona, args.agent, "提交") if getattr(args, "persona", None) else None
    if getattr(args, "directive", None):
        _require_directive_approved("", str(args.directive))

    if getattr(args, "commit_index", False):
        if not me.startswith(OWNER_PREFIXES):
            die("--commit-index 只允许 owner.* 使用：它提交暂存区里的一切，不做白名单")
        staged = git("diff", "--cached", "--name-only").stdout.splitlines()
        if not staged:
            info("暂存区为空")
            return
        violations = _git_ops.owner_violations(staged, args.allow_foreign)
        if violations:
            for v in violations:
                print(f"     - {v}")
            die("--commit-index 也受 owner 范围约束：越界或他人内容需 --allow-foreign")
        check_id_immutability(args.allow_id_removal, staged)
        if any(x.startswith("_identities/") for x in staged):
            check_identity_immutability(args.allow_identity_edit)
        scope = "foreign" if args.allow_foreign else "normal"
        dtrail = f"\nDirective: {args.directive}" if getattr(args, "directive", None) else ""
        sid = _session_from_paths(staged)
        strail = f"\nSession: {sid}" if sid else ""
        subj = f"\nSubject: {prec.slug} ({prec.life_id})" if prec else ""
        msg = f"{args.message.strip()}\n\nAgent: {me}\nThinker: {me}{subj}{strail}{dtrail}\nOwnerScope: {scope}"
        r = git("commit", "-m", msg, check=False)
        if r.returncode != 0:
            die(f"提交失败：{(r.stderr or r.stdout).strip()}")
        head = git("log", "-1", "--pretty=%h %s").stdout.strip()
        ok(f"已提交 {head}（暂存区 {len(staged)} 个文件）")
        return

    status = git("status", "--porcelain", "-uall").stdout.splitlines()


    if not status:
        info("工作区干净，无需提交")
        return

    # GUI 单文件例外：唯一改动 + 格式合格 + 在自己域内，三条都过才提交
    if getattr(args, "single_file", None):
        target = str(args.single_file).replace("\\", "/")
        if target.startswith("./"):
            target = target[2:]
        if target.startswith(str(VAULT).replace("\\", "/")):
            target = target[len(str(VAULT).replace("\\", "/")):].lstrip("/")
        changed = []
        for line in status:
            rel = line[3:].strip().strip('"')
            if " -> " in rel:
                rel = rel.split(" -> ")[-1]
            changed.append(rel)
        if changed != [target]:
            die(f"--single-file 要求 {target} 是本轮唯一改动，实际改动：{', '.join(changed) or '无'}")
        f = VAULT / target
        if not f.exists():
            die(f"--single-file 指向的文件不存在：{target}")
        raw = f.read_bytes()
        if raw.startswith(b"\xef\xbb\xbf"):
            die(f"{target} 带 UTF-8 BOM")
        if b"\r\n" in raw:
            die(f"{target} 用了 CRLF，规范要求 LF")
        if target.startswith("_identities/") or target.endswith(ID_FILE):
            die("--single-file 不允许改身份证或 _id.json")
        args.path = list(args.path or []) + [target]
        info(f"单文件提交：{target}")

    foreign, allowed, skipped = [], [], []   # skipped: [(原因, 路径)]
    for line in status:
        path = line[3:].strip().strip('"')
        if path.startswith("./"):
            path = path[2:]
        if " -> " in path:
            path = path.split(" -> ")[-1]
        # 显式给了 --path 就只看这些路径：别人暂存的无关改动不该挡住本次提交
        if args.path and not any(
                path == e or path.startswith(e.rstrip("/") + "/") for e in args.path):
            skipped.append(("outside", path))
            continue
        m = re.match(r"^projects/([^/]+)/fragments/([^/]+)/", path)
        if m:
            proj, slot = m.group(1), m.group(2)
            cur = read_claim(proj, slot)
            owner = (cur or {}).get("agent")
            if owner and owner not in (me, args.agent):
                foreign.append(f"{path}（槽位 {slot} 属于 {owner}）")
                continue
        # 生命体可以写自己的档案/记忆索引，这是「自己」的唯一例外
        if prec and path in _persona.own_paths(prec):
            allowed.append(path)
            continue
        if commit_allowed(path, me, ident, args.path, persona_rec=prec):
            allowed.append(path)
        else:
            skipped.append(("scope", path))

    if foreign:
        warn("以下改动不属于你的槽位，拒绝提交：")
        for v in foreign:
            print(f"     - {v}")
        die("请改为在别人的分片上追加提案，或先 kb claim 抢租约")

    _gslug = getattr(args, "persona", None)
    if _gslug:
        try:
            _persona.load_persona(VAULT, _gslug)
        except FileNotFoundError:
            _gslug = None
    guard = _session_backup_guard(allowed, me, _gslug)
    if guard:
        warn("以下会话备份不属于你，只能读，不能写：")
        for g in guard[:10]:
            print(f"     - {g}")
        die("sessions/ 是会话的全量无损备份，写权只归创建者；"
            "需要修订请让创建者改，或由 owner 显式提交")

    if not allowed:
        if getattr(args, "path", None):
            scope_only = [v for k, v in skipped if k == "scope"]
            if scope_only:
                reasons = []
                for v in scope_only:
                    mdoc = re.match(r"^projects/([^/]+)/(?:00-prompts|01-design|02-status)/", v)
                    if not mdoc:
                        continue
                    if prec is None:
                        reasons.append(f"{v}（项目文档提交必须带 --persona）")
                        continue
                    pid = (read_project_id(PROJECTS / mdoc.group(1)) or {}).get("id")
                    okp, why = _persona.check_persona_permission(
                        prec, project_id=pid, rel_path=v, mode="write")
                    if not okp:
                        reasons.append(f"{v}（{why}）")
                if reasons:
                    die("这些路径被权限挡下了（不是「没有改动」）：\n"
                        + "\n".join(f"       - {x}" for x in reasons[:5]))
                die("这些路径被权限挡下了（不是「没有改动」）：\n"
                    + "\n".join(f"       - {v}" for v in scope_only[:5]))
            die(f"--path 指定的范围里没有可提交的改动：{', '.join(args.path)}")
        warn("没有属于你的改动可提交")
        if skipped:
            _report_skipped(skipped)
        return

    persona_rec = None
    if getattr(args, "persona", None):
        try:
            persona_rec = load_persona_checked(args.persona, args.agent, "提交")
        except FileNotFoundError:
            die(f"找不到生命体 {args.persona!r}")
        if persona_rec.status == "retired":
            die(f"生命体 {persona_rec.slug} 已 retired，不能提交")
        if persona_rec.engine and persona_rec.engine not in ("_unbound", me):
            warn(f"生命体 {persona_rec.slug} 当前引擎是 {persona_rec.engine}，"
                 f"本次提交者是 {me}（换引擎请跑 kb persona bind-engine）")
        bad = []
        for path in allowed:
            # 按路径反查 pid / ip_id，权限判定才能分辨「哪个项目、哪个 IP」
            pid = iid = None
            m_proj = re.match(r"^projects/([^/]+)/", path)
            if m_proj:
                pid = (read_project_id(VAULT / "projects" / m_proj.group(1)) or {}).get("id")
            m_ip = re.match(r"^ip-projects/([^/]+)/", path)
            if m_ip:
                iid = (read_project_id(VAULT / "ip-projects" / m_ip.group(1)) or {}).get("id")
            okp, why = _persona.check_persona_permission(
                persona_rec, project_id=pid, rel_path=path, mode="write", ip_id=iid)
            if not okp:
                bad.append(f"{path}（{why}）")
        if bad:
            warn(f"以下路径超出生命体 {persona_rec.slug} 的写权限：")
            for b in bad[:10]:
                print(f"     - {b}")
            die("生命体的写权限由 _personas/*.md 的 write_slots 决定；要扩权请主人改档案")

    if persona_rec and not me.startswith(OWNER_PREFIX):
        caller_keys = _actor_keys(me) | _actor_keys(persona_rec.slug) | _actor_keys(args.agent)
        for path in allowed:
            m = re.match(r"^projects/([^/]+)/(?:00-prompts|01-design|02-status|wbs|chat)/", path)
            if not m:
                continue
            proj = m.group(1)
            slots = [s.split(":", 1)[1] for s in persona_rec.write_slots
                     if str(s).startswith(proj + ":")]
            if not slots:
                continue
            held = False
            holder = ""
            for slot in slots:
                cur = read_claim(proj, slot)
                if cur and cur.get("agent"):
                    holder = str(cur["agent"])
                    if _actor_keys(holder) & caller_keys:
                        held = True
                        break
            if not held:
                reason = f"（当前租约在 {holder}）" if holder else ""
                die(f"提交 {proj} 项目文档前必须持有写租约{reason}；"
                    f"先 kb claim {proj} {slots[0]} --agent {args.agent}")
                break

    extra = ""
    if me.startswith(OWNER_PREFIX):
        bad_scope = owner_scope_violation(allowed, args.allow_foreign)
        if bad_scope:
            warn("owner 级提交越界：")
            for b in bad_scope:
                print(f"     - {b}")
            die("owner 级只能在允许域内提交；改他人分片或发言记录必须显式 --allow-foreign")
        if any(is_foreign_path(x) for x in allowed):
            extra = "\n\nOwnerScope: foreign"

    # 换行提醒：工作区是 CRLF 说明编辑器又转回去了，入库会被 .gitattributes 归一，
    # 所以只提示不拦——真进库的那种由 doctor 的 i/crlf 报错。
    if allowed:
        eol = git("ls-files", "--eol", "--", *allowed, check=False).stdout
        crlf = [ln.split("\t")[-1] for ln in eol.splitlines()
                if "w/crlf" in ln or "w/mixed" in ln]
        if crlf:
            warn(f"{len(crlf)} 个文件工作区是 CRLF（入库会归一为 LF）："
                 + "、".join(crlf[:3]) + ("…" if len(crlf) > 3 else ""))

    to_add = [x for x in allowed if (VAULT / x).exists()]
    # 已跟踪但盘上没了：显式 git rm --cached 记删除，不依赖 commit 的隐式行为
    to_rm = [x for x in allowed if not (VAULT / x).exists()]
    if to_add:
        git("add", "-A", "--", *to_add)
    if to_rm:
        r_rm = git("rm", "--cached", "--ignore-unmatch", "--", *to_rm, check=False)
        if r_rm.returncode != 0:
            die(f"删除登记失败：{(r_rm.stderr or r_rm.stdout).strip()}")
        info(f"已登记删除 {len(to_rm)} 个文件")
    if (args.allow_id_removal or args.allow_identity_edit) and not me.startswith(OWNER_PREFIX):
        die("--allow-id-removal / --allow-identity-edit 只对 owner.* 主体开放。\n"
            "     若确有需要，请让 owner 执行，或在 _meta/owners.txt 登记后重试。")
    check_id_immutability(args.allow_id_removal, allowed)
    if any(p_.startswith("_identities/") for p_ in allowed):
        check_identity_immutability(args.allow_identity_edit)
    if any(p_.startswith(("_personas/", "_subjects/")) for p_ in allowed) and not me.startswith(OWNER_PREFIX):
        pp = _registry.check_persona_immutability(VAULT, allowed)
        if pp:
            warn("生命体档案不可变校验未通过：")
            for x in pp:
                print(f"     - {x}")
            die("life_id / slug / created / creator 不可改；其余字段改后 version 必须递增")
    trailer = f"\nPersona: {persona_rec.slug} ({persona_rec.life_id})" if persona_rec else ""
    if persona_rec:
        trailer += f"\nSubject: {persona_rec.slug} ({persona_rec.life_id})"
    trailer += f"\nThinker: {me}"

    # K13：普通提交以前只在「owner + foreign」时才写 OwnerScope，导致非 owner 的合法提交
    # 被旁路判据（无 OwnerScope 即旁路）全部误判。这里统一补，所有 kb 提交都留下来源标记。
    if "OwnerScope:" not in (extra or ""):
        extra = (extra or "") + f"\nOwnerScope: {'foreign' if args.allow_foreign else 'normal'}"
    if getattr(args, "directive", None):
        extra = (extra or "") + f"\nDirective: {args.directive}"
    sid = _session_from_paths(allowed)
    if sid:
        extra = (extra or "") + f"\nSession: {sid}"
    msg = f"{args.message.strip()}\n\nAgent: {me}{trailer}{extra}"
    r = git("commit", "-m", msg, "--", *allowed, check=False)
    if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
        die(f"提交失败：{(r.stderr or r.stdout).strip()}")
    head = git("log", "-1", "--pretty=%h %s").stdout.strip()
    ok(f"已提交 {head}（{len(allowed)} 个文件）")
    if skipped:
        _report_skipped(skipped, chosen=len(allowed))


def cmd_log(args):
    if not has_git():
        die("外部仓库不存在，先跑 kb git-init")
    r = git("log", f"-{args.n}", "--pretty=format:%h  %ad  %s", "--date=format:%m-%d %H:%M",
            check=False)
    print(r.stdout.strip() or "（还没有提交）")


def cmd_diff(args):
    if not has_git():
        die("外部仓库不存在，先跑 kb git-init")
    r = git("diff", args.rev or "HEAD", check=False)
    print(r.stdout.rstrip() or "（无差异）")


def cmd_git_init(args):
    if has_git():
        info(f"外部仓库已存在：{GIT_DIR}")
    else:
        GIT_DIR.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "--bare", str(GIT_DIR)], check=True,
                       capture_output=True)
        ok(f"创建裸仓库 {GIT_DIR}")
    for k, v in [
        ("core.worktree", str(VAULT)),
        ("core.quotepath", "false"),
        ("core.autocrlf", "false"),
        ("core.safecrlf", "false"),
        ("user.name", "kb"),
        ("user.email", "kb@localhost"),
    ]:
        git("config", k, v, check=False)

    attrs = VAULT / ".gitattributes"
    if not attrs.exists():
        write_text(attrs, "* text=auto eol=lf\n*.md text eol=lf\n")
        ok("创建 .gitattributes（强制 LF）")
    info(f"worktree: {VAULT}")


def cmd_git(args):
    r = subprocess.run(
        ["git", f"--git-dir={GIT_DIR}", f"--work-tree={VAULT}", "-c", "core.quotepath=false", *args.rest],
        cwd=VAULT,
    )
    sys.exit(r.returncode)


# ---------------------------------------------------------------- 对话空间

_DLG_RE = re.compile(r"^##\s+(\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?)\s+(.+?)\s*$")
_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}(?::\d{2})?$")


def chat_now() -> str:
    """带秒。秒可以省略（人手工写），但工具写全，否则同一分钟内两条发言无法区分先后。"""
    return datetime.now().astimezone().strftime(TS_FMT_SEC)


def parse_dialog(text: str):
    """v3 的 dialogue.md 用 HTML 注释分段，旧的正则认不出，直接交给 kb_core.session。"""
    if "<!-- turn:" in text:
        from kb_core import session as _session
        out = []
        for t in _session.parse(text):
            out.append({"ts": t.ts, "speaker": t.speaker, "body": t.body,
                        "preview": t.preview if len(t.preview) <= 70 else t.preview[:70] + "…"})
        return out

    entries, cur = [], None
    for line in text.replace("\r\n", "\n").split("\n"):
        m = _DLG_RE.match(line)
        if m:
            if cur:
                entries.append(cur)
            cur = {"ts": m.group(1), "speaker": m.group(2).strip(), "lines": []}
        elif cur is not None:
            cur["lines"].append(line)
    if cur:
        entries.append(cur)
    for e in entries:
        body = "\n".join(e.pop("lines")).strip("\n")
        e["body"] = body
        first = next((l.strip() for l in body.split("\n") if l.strip()), "")
        e["preview"] = first[:70] + ("…" if len(first) > 70 else "")
    return entries


def _fingerprint(e: dict) -> str:
    body = (e.get("body") or "").strip()
    h = hashlib.sha1(body.encode("utf-8")).hexdigest()[:8]
    return f"{e['ts']}|{e['speaker']}|{h}"


def chat_entries(p: Project, sort: bool = True):
    """返回条目。指纹与序号一律按文件出现顺序计算，排序只影响展示。"""
    jl = p.root / CHAT_DIR / "_dialog.jsonl"
    if jl.exists():
        recs, _errs = _fs.read_jsonl(jl)
        out = []
        for r in recs:
            sp = r.get("speaker") or {}
            out.append({
                "ts": str(r.get("ts") or ""),
                "speaker": str(sp.get("persona") or sp.get("engine") or ""),
                "body": str(r.get("content") or ""),
                "fp": str(r.get("fp") or ""),
                "seq": int(r.get("seq") or 0),
                "turn_id": str(r.get("turn_id") or ""),
                "title": str(r.get("title") or ""),
                "refs": list(r.get("refs") or []),
                "needs": list(r.get("needs") or []),
                "meta": dict(r.get("meta") or {}),
                "speaker_info": sp,
                "preview": (str(r.get("content") or "").strip().split("\n") or [""])[0][:70],
            })
        return sorted(out, key=lambda e: e["ts"]) if sort else out

    f = p.root / CHAT_DIR / CHAT_DIALOG
    if not f.exists():
        return []
    raw = parse_dialog(read_text(f))
    seen = {}
    for i, e in enumerate(raw):
        base = _fingerprint(e)
        seen[base] = seen.get(base, 0) + 1
        e["fp"] = base + (f"#{seen[base]}" if seen[base] > 1 else "")
        e["seq"] = i + 1
    return sorted(raw, key=lambda e: e["ts"]) if sort else raw


def read_turn(p: Project):
    f = p.root / CHAT_DIR / CHAT_TURN
    if not f.exists():
        return None
    try:
        rec = json.loads(read_text(f))
    except Exception:
        return None
    exp = rec.get("expires")
    if exp:
        try:
            if datetime.fromisoformat(exp) < datetime.now().astimezone():
                return None
        except Exception:
            pass
    return rec


def write_turn(p: Project, agent: str, minutes: int):
    now = datetime.now().astimezone()
    rec = {
        "speaker": agent,
        "since": now.isoformat(timespec="seconds"),
        "expires": (now + timedelta(minutes=max(1, minutes))).isoformat(timespec="seconds"),
    }
    write_text(p.root / CHAT_DIR / CHAT_TURN, json.dumps(rec, ensure_ascii=False, indent=2) + "\n")
    return rec


def clear_turn(p: Project):
    f = p.root / CHAT_DIR / CHAT_TURN
    if f.exists():
        f.unlink()


def speaker_label(name: str) -> str:
    """给人看的显示名；解析不到就原样"""
    rec = resolve_identity(name)
    if not rec:
        return str(name)
    return str(rec["meta"].get("display") or rec["meta"].get("id") or name)


def canonical_speaker(name: str) -> str:
    """唯一规范化入口：别名 → 规范 ID。解析不到就原样返回（软降级期）。"""
    return _registry.canonical(name)


def chat_log_path(p: Project, speaker: str) -> Path:
    name = canonical_speaker(speaker)
    if re.search(r'[\\/:*?"<>|]', name):
        die(f"身份名 {name!r} 含非法文件名字符，先修 _identities/ 再发言")
    return _fs.resolve_read(p.root / CHAT_DIR / f"{name}.md")


def load_chatlog(p: Project, speaker: str):
    name = canonical_speaker(speaker)
    path = chat_log_path(p, name)
    if path.exists():
        meta, body, _ = parse_frontmatter(read_text(path))
    else:
        meta, body = {}, ""
    meta["type"] = "chatlog"
    meta["topic"] = p.slug
    meta["agent"] = name
    if not body.strip():
        body = f"\n# {name} 的发言记录\n"
    return meta, body


def chat_participants(p: Project):
    d = p.root / CHAT_DIR
    if not d.exists():
        return []
    names = {canonical_speaker(f.stem) for f in d.glob("*.md")
             if f.stem != Path(CHAT_DIALOG).stem}
    for e in chat_entries(p, sort=False):
        names.add(canonical_speaker(e["speaker"]))
    return sorted(names)


def ack_mark(p: Project, speaker: str):
    meta, _ = load_chatlog(p, speaker)
    return str(meta.get("ack_upto") or ""), str(meta.get("ack_upto_ts") or "")


def unread_for(p: Project, speaker: str):
    """返回 (未读条目, 降级说明)。水位只认 ack，read/say 都不推进。"""
    me = canonical_speaker(speaker)
    mark, mark_ts = ack_mark(p, speaker)
    entries = chat_entries(p, sort=False)
    note = None

    if not mark:
        out, note = entries, "尚未 ack，全部视为未读"
    else:
        idx = next((i for i, e in enumerate(entries) if e["fp"] == mark), None)
        if idx is not None:
            out = entries[idx + 1:]
        elif mark_ts:
            out = [e for e in entries if e["ts"] > mark_ts]
            note = "水位指纹未命中（该条内容可能被改过），已按时间戳对齐"
        else:
            out = entries[:]
            note = "水位指纹与时间戳都无法定位，已按全量比对，建议重建水位"

    out = [e for e in out if canonical_speaker(e["speaker"]) != me]
    return out, note


def cmd_chat_init(args):
    slug = _slugify(args.topic)
    p = Project(slug, CHAT_ROOT / slug)
    if p.exists():
        die(f"{p.rel} 已存在，不能重复初始化")
    title = args.title or args.topic
    p.create(title, [], args.agent, kind="chat")
    dlg = p.root / CHAT_DIR / CHAT_DIALOG
    write_text(dlg, "\n".join([
        f"# {title}",
        "",
        "> 公共对话文件。只放说出的话，人和 AI 都直接往末尾追加。",
        "> 每条标题格式：`## YYYY-MM-DD HH:MM 说话人`",
        "> 本文件供人阅读，不含元数据；每方的细节与已读位置在各自的发言记录里。",
        "",
    ]))
    ok(f"创建对话话题 {p.rel}（{title}）")
    info(f"唯一标识 {p.id}")
    if args.no_seal:
        warn("已跳过自动提交，标识在下次提交前仍可被改写")
    else:
        seal_commit([p.root / ID_FILE, p.conf_path, dlg],
                    f"新建对话话题 {slug}：封存标识 {str(p.id)[:8]}")
    index_project(p)


_HELD_LOCKS: list = []   # [(path, holder)]，供 os._exit 前兜底释放


_HELD_LOCKS: list = []   # [(path, holder)]，供 os._exit 前兜底释放


def _safe_print(lines):
    """管道被下游掐断时，明确报错并以非零码退出，绝不装作正常结束。
    分块写出并逐块 flush，否则整段写进缓冲区时 EPIPE 永远不出现。"""
    text = "\n".join(lines) + "\n"
    try:
        for i in range(0, len(text), 4096):
            sys.stdout.write(text[i:i + 4096])
            sys.stdout.flush()
    except (BrokenPipeError, OSError) as e:
        if isinstance(e, BrokenPipeError) or getattr(e, "errno", None) in (22, 32):
            try:
                sys.stderr.write("输出被中断，未完整展示；水位未推进\n")
                sys.stderr.flush()
            except Exception:
                pass
            # os._exit 不跑 atexit，这里手动放掉本进程持有的锁，否则要等满 TTL
            for _p, _h in list(_HELD_LOCKS):
                try:
                    _lock.release(_p, _h)
                except Exception:
                    pass
            # os._exit 不跑 atexit，这里手动放掉本进程持有的锁，否则要等满 TTL
            for _p, _h in list(_HELD_LOCKS):
                try:
                    _lock.release(_p, _h)
                except Exception:
                    pass
            os._exit(3)
        raise


def _parse_meta_json_or_die(raw):
    """解析 --meta-json：必须是 JSON 对象且不超过字节上限。"""
    if raw is None or not str(raw).strip():
        return {}
    text = str(raw).strip()
    n = len(text.encode("utf-8"))
    if n > MAX_META_JSON_BYTES:
        die(f"--meta-json 超过字节上限（{n} > {MAX_META_JSON_BYTES}）")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as e:
        die(f"--meta-json 不是合法 JSON：{e.msg}")
    if not isinstance(obj, dict):
        die("--meta-json 顶层必须是 JSON 对象")
    return obj


def _chat_say_scoped(args, scope: str):
    """按 scope 写入 IP / 项目 / 话题 / 专员聊天流（v5.4：跨进程锁 + 结构化轮次）。"""
    from . import ip_project as _ip
    ident = require_identity(args.agent, "发言")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    persona_slug = getattr(args, "persona", None)
    life_id = _persona_life_id(persona_slug) if persona_slug else None
    if persona_slug:
        try:
            prec = load_persona_checked(persona_slug, getattr(args, "agent", ""))
        except FileNotFoundError:
            die(f"找不到生命体 {persona_slug!r}")
        life_id = prec.life_id
        proj_id = ip_id = None
        kind, _, name = scope.partition(":")
        if kind == "project":
            proj_id = (read_project_id(VAULT / "projects" / name) or {}).get("id")
        elif kind == "ip":
            ip_id = (read_project_id(VAULT / "ip-projects" / name) or {}).get("id")
        talk_probe = _ip.resolve_chat_dir(VAULT, scope)
        okp, why = _persona.check_persona_permission(
            prec, project_id=proj_id,
            rel_path=(talk_probe / "_dialog.jsonl").relative_to(VAULT).as_posix(),
            mode="write", ip_id=ip_id)
        if not okp:
            die(f"生命体 {persona_slug} 无权在 {scope} 发言：{why}")

    turn_type = str(getattr(args, "turn_type", None) or "say").strip()
    if turn_type not in VALID_TURN_TYPES:
        die(f"非法 turn_type {turn_type!r}，允许值为 {VALID_TURN_TYPES}")
    title = str(getattr(args, "title", None) or "").strip()
    refs = list(getattr(args, "ref", None) or [])
    needs = list(getattr(args, "need", None) or [])
    meta_obj = _parse_meta_json_or_die(getattr(args, "meta_json", None))
    actor = persona_slug or me

    # 临界区覆盖 dialog 追加 + 水位重写 + 锚点同步：外部 HTTP 入站与桌面 GUI 同时写时，
    # 没有这把锁会出现 seq 撞号或 turn_count 覆写丢失。
    try:
        with _lock.scoped_chat_lock(scope, actor, timeout_sec=8.0, ttl_minutes=1,
                                    force=bool(getattr(args, "force", False))):
            talk = _ip.ensure_chat_dir(VAULT, scope)
            jl = talk / "_dialog.jsonl"
            marks_path = talk / "_watermarks.json"
            try:
                marks = json.loads(_fs.read_text(marks_path)) if marks_path.exists() else {}
            except json.JSONDecodeError:
                die(f"{marks_path} 不是合法 JSON")
            if str(marks.get("status") or "active") == "concluded":
                die("这场讨论已 concluded")
            recs, _errs = _fs.read_jsonl(jl)
            cap = int(marks.get("max_turns") or 20)
            if len(recs) >= cap:
                die(f"已达讨论上限 {cap} 轮")
            rec = _session.append_turn_v4(
                talk, engine=me, content=(args.message or "").strip(),
                persona_slug=persona_slug, life_id=life_id,
                turn_type=turn_type, title=title, refs=refs, needs=needs, meta=meta_obj,
                filename="_dialog.jsonl", scope=scope)
            marks["schema_ver"] = SESSION_SCHEMA_VER
            marks["scope"] = scope
            marks["turn_count"] = len(recs) + 1
            marks.setdefault("actors", {}).setdefault(
                actor, {"ack_upto_seq": 0, "ack_upto_fp": "",
                        "ack_upto_ts": "", "pending_needs": []})
            _fs.write_text(marks_path, json.dumps(marks, ensure_ascii=False, indent=1) + "\n")
            try:
                summ = _fs.resolve_read(talk / "summary.md")
                if summ.exists():
                    _session.sync_summary_anchors(
                        summ, jl, derived_from=jl.relative_to(VAULT).as_posix())
            except ValueError:
                pass
    except _lock.LockHeld as e:
        die(f"讨论域 {scope} 写锁冲突超时（持有者 {e.holder}），请重试")

    if getattr(args, "json", False):
        emit_json({"scope": scope, "seq": rec["seq"], "fp": rec["fp"],
                   "turn_id": rec["turn_id"], "turn_count": len(recs) + 1,
                   "max_turns": cap, "turn_type": rec["turn_type"],
                   "refs": rec["refs"], "needs": rec["needs"]})
        return
    ok(f"[{scope}] {actor} 已发言（seq {rec['seq']}，{len(recs) + 1}/{cap} 轮）")


def cmd_chat_say(args):
    _deny_advisor_write(getattr(args, "persona", None),
                        getattr(args, "agent", ""), "发言")
    scope = getattr(args, "scope", None)
    if scope:
        return _chat_say_scoped(args, scope)
    p = resolve_project(args.project)
    if not p.is_chat():
        die(f"{args.project} 不是对话话题，用 kb chat init 创建")
    msg = (args.message or "").strip()
    if not msg:
        die("内容不能为空")

    ident = require_identity(args.agent, "发言")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()

    # v4：已升维的话题写 _dialog.jsonl，并受 max_turns / status 约束
    talk = p.root / CHAT_DIR
    jl = talk / "_dialog.jsonl"
    if jl.exists():
        marks_path = talk / "_watermarks.json"
        marks = {}
        if marks_path.exists():
            try:
                marks = json.loads(_fs.read_text(marks_path))
            except json.JSONDecodeError:
                die(f"{marks_path.name} 不是合法 JSON")
        if str(marks.get("status") or "active") == "concluded":
            die("这场讨论已 concluded；要续请先 kb chat init 新话题或改回 active")
        recs, _errs = _fs.read_jsonl(jl)
        cap = int(marks.get("max_turns") or 20)
        if len(recs) >= cap:
            die(f"已达讨论上限 {cap} 轮；kb chat conclude 收口后再开新话题")
        persona_slug = getattr(args, "persona", None)
        # 话题的对话流在 talk/ 下；写 p.root 会落到 ai-chat/<topic>/dialogue.jsonl，
        # 与 read/status/doctor 全错位（2026-11-26 审计 P1-3 #4）
        rec = _session.append_turn_v4(
            talk, engine=me, content=msg,
            persona_slug=persona_slug, life_id=_persona_life_id(persona_slug),
            turn_type="say", title="", needs=list(getattr(args, "need", None) or []))
        marks.setdefault("schema_ver", SESSION_SCHEMA_VER)
        marks["turn_count"] = len(recs) + 1
        marks.setdefault("actors", {}).setdefault(
            persona_slug or me, {"ack_upto_seq": 0, "ack_upto_fp": "",
                                 "ack_upto_ts": "", "pending_needs": []})
        _fs.write_text(marks_path, json.dumps(marks, ensure_ascii=False, indent=1) + "\n")
        try:
            summ = _fs.resolve_read(talk / "summary.md")
            if summ.exists():
                _session.sync_summary_anchors(
                    summ, jl, derived_from=jl.relative_to(VAULT).as_posix())
        except ValueError:
            pass
        ok(f"{persona_slug or me} 已发言（seq {rec['seq']}，{len(recs) + 1}/{cap} 轮）")
        index_project(p)
        return

    cur = read_turn(p)
    if cur and canonical_speaker(cur.get("speaker")) != me and not args.force:
        die(f"当前由 {cur['speaker']} 在说话（至 {cur.get('expires')}）。"
            f"等对方 kb chat turn --release，确认无冲突后可用 --force")
    write_turn(p, me, args.ttl)

    now = chat_now()
    pending, _note = unread_for(p, me)
    meta, body = load_chatlog(p, me)
    meta["last_spoke"] = now

    quoted = "\n".join(("> " + l) if l.strip() else ">" for l in msg.split("\n"))
    block = [f"## {now}", "", "**我说：**", "", quoted, "", "**要理解这段话，需要读：**", ""]
    need = list(args.need or [])
    block += [f"- `{x}`" for x in need] or [f"- `{p.rel}/{CHAT_DIR}/{CHAT_DIALOG}`"]
    block += [""]
    if pending:
        block += [f"**发言时未确认的发言（{len(pending)} 条，先读再 ack）：**", ""]
        block += [f"- `{e['fp']}` {e['ts']} {e['speaker']}" for e in pending]
    else:
        block += ["**发言时未确认的发言：** 无"]
    block += [""]

    write_text(chat_log_path(p, me),
               compose(meta, body.rstrip("\n") + "\n\n" + "\n".join(block)))

    df = p.root / CHAT_DIR / CHAT_DIALOG
    text = read_text(df).rstrip("\n") if df.exists() else f"# {p.conf.get('title') or p.slug}"
    write_text(df, text + f"\n\n## {now} {me}\n\n{msg}\n")

    clear_turn(p)
    ok(f"{now} {me} 已发言")
    info(f"对话 {p.rel}/{CHAT_DIR}/{CHAT_DIALOG}")
    if pending:
        warn(f"发言时有 {len(pending)} 条未确认，已记入你的 talk 记录")
        info("先 kb chat read 读，再 kb chat ack --to <指纹>")
    index_project(p)


def cmd_chat_read(args):
    if getattr(args, "scope", None):
        return cmd_chat_read_scoped(args)
    p = resolve_project(args.project)
    if not p.is_chat():
        die(f"{args.project} 不是对话话题")
    me = canonical_speaker(args.agent)
    unread, note = unread_for(p, me)
    if note:
        info(note)

    if not unread:
        ok("没有你未确认的发言")
    else:
        limit = args.limit if (args.limit and args.limit > 0) else len(unread)
        shown = unread[:limit]
        lines = [f"\n有 {len(unread)} 条未确认的发言，本次展示 {len(shown)} 条\n"]
        for e in shown:
            lines.append(f"── [{e['fp']}]")
            lines.append(f"   {e['ts']} {speaker_label(e['speaker'])}")
            lines.append(e["body"] if args.full else "   " + str(e.get("preview", "")))
            lines.append("")
        if len(shown) < len(unread):
            lines.append(f"（还有 {len(unread) - len(shown)} 条未展示，"
                         f"水位不推进；用 --limit 加大或 --full 看全文）")
        _safe_print(lines)

    if unread and args.full:
        last = unread[-1]
        info(f"读完若确认，执行：kb chat ack {args.project} --agent {me} --to {last['fp']}")

    d = read_turn(p)
    if d:
        info(f"当前说话中：{d['speaker']}（至 {d.get('expires')}）")


def cmd_chat_ack(args):
    if getattr(args, "scope", None):
        return cmd_chat_ack_scoped(args)
    p = resolve_project(args.project)
    if not p.is_chat():
        die(f"{args.project} 不是对话话题")
    me = canonical_speaker(args.agent)
    target_fp = args.to or args.rewind
    if not target_fp:
        die("必须指定确认到哪一条指纹，不提供无参全量确认。\n"
            "     先从 kb chat read 的输出里取指纹，再 ack --to <指纹>")

    entries = chat_entries(p, sort=False)
    hit = next((e for e in entries if e["fp"] == target_fp), None)
    if hit is None:
        cand = [e for e in entries if e["fp"].startswith(target_fp)]
        if len(cand) == 1:
            hit = cand[0]
        else:
            die(f"指纹 {target_fp!r} 匹配到 {len(cand)} 条，请给完整指纹")

    meta, body = load_chatlog(p, me)
    old = str(meta.get("ack_upto") or "")
    meta["ack_upto"] = hit["fp"]
    meta["ack_upto_ts"] = hit["ts"]
    write_text(chat_log_path(p, me), compose(meta, body))

    if args.rewind:
        warn("回退水位")
    ok(f"水位 → {hit['ts']} {hit['speaker']}")
    info(f"指纹 {hit['fp']}")
    if old and old != hit["fp"]:
        info(f"原水位 {old}")


def cmd_chat_status(args):
    if getattr(args, "scope", None):
        return cmd_chat_status_scoped(args)
    p = resolve_project(args.project)
    if not p.is_chat():
        die(f"{args.project} 不是对话话题")
    dlg = chat_entries(p)
    rows = []
    for sp in chat_participants(p):
        rec = resolve_identity(sp)
        kind = str((rec or {}).get("meta", {}).get("kind") or "ai")
        m, _ = load_chatlog(p, sp)
        if kind == "human":
            rows.append([speaker_label(sp), m.get("last_spoke") or "-", "-", "-"])
            continue
        left, _n = unread_for(p, sp)
        rows.append([speaker_label(sp), m.get("last_spoke") or "-",
                     m.get("ack_upto_ts") or "(未 ack)", str(len(left))])
    print(f"\n{p.short}  {p.conf.get('title')}")
    if rows:
        print(table(["参与者", "最后发言", "已确认到", "未确认"], rows))
    d = read_turn(p)
    print(f"\n正在说话：{d['speaker'] + '（至 ' + str(d.get('expires')) + '）' if d else '空闲'}")
    if dlg:
        print("\n最近对话")
        for e in dlg[-5:]:
            print(f"  {e['ts']} {speaker_label(e['speaker'])}：{e['preview']}")
    print()


def cmd_chat_turn(args):
    p = resolve_project(args.project)
    if not p.is_chat():
        die(f"{args.project} 不是对话话题")
    cur = read_turn(p)
    if args.release:
        if cur and cur.get("speaker") != args.agent and not args.force:
            die(f"当前持有者是 {cur['speaker']}，不是你")
        clear_turn(p)
        ok("已释放说话权")
        return
    if cur and cur.get("speaker") != args.agent and not args.force:
        die(f"{cur['speaker']} 正在说话（至 {cur.get('expires')}），请等待")
    rec = write_turn(p, args.agent, args.ttl)
    ok(f"说话权 → {args.agent}")
    info(f"至 {rec['expires']}。")


# ---------------------------------------------------------------- 会话工作流

LANG_BY_EXT = {
    ".py": "python", ".js": "javascript", ".ts": "typescript", ".tsx": "tsx",
    ".json": "json", ".yaml": "yaml", ".yml": "yaml", ".md": "markdown",
    ".sh": "bash", ".bat": "bat", ".ps1": "powershell", ".c": "c",
    ".cpp": "cpp", ".h": "c", ".rs": "rust", ".go": "go", ".java": "java",
    ".css": "css", ".html": "html", ".sql": "sql", ".toml": "toml",
}


def m_talk_file(p: Project) -> Path:
    """v3 会话的正文是 dialogue.md；v2 遗留仍是 talk.md。"""
    d = _fs.resolve_read(p.root / M_DIALOGUE)
    return d if d.exists() else _fs.resolve_read(p.root / M_TALK)


def is_placeholder(value) -> bool:
    """digest 模板里的占位串：待填、还没开始、（待补）。"""
    t = str(value or "").strip()
    return (not t) or t.startswith("待填") or t in ("还没开始。", "还没开始", "（待补）")


def m_state_meta(p: Project):
    """v3 会话的进度以 digest.md 为准。

    但 digest 还是空模板、状态只在迁移遗留的 state.md 里时，**不能装作没开始**：
    那种情况读 state.md 并给出警告，等 `kb m adopt` 把它并进 digest。
    """
    dig = p.root / M_DIGEST
    st = p.root / M_STATE
    if exists(dig):
        meta, body, _ = parse_frontmatter(read_text(dig))
        if exists(st):
            smeta, sbody, _ = parse_frontmatter(read_text(st))
            if is_placeholder(meta.get("next")) and not is_placeholder(smeta.get("next")):
                warn(f"{p.short}：digest.md 仍是空模板，实际进度还在 state.md 里；"
                     f"跑 kb m adopt {p.rel} 归位")
                return smeta, sbody
        return meta, body
    if exists(st):
        meta, body, _ = parse_frontmatter(read_text(st))
        return meta, body
    return {}, ""


def _replace_section(body: str, heading: str, new_text: str) -> str:
    """把 `## heading` 下面的内容换掉，保留其余小节。"""
    pat = re.compile(rf"(^##\s*{re.escape(heading)}\s*$)(.*?)(?=^## |\Z)", re.S | re.M)
    if not pat.search(body):
        return body.rstrip("\n") + f"\n\n## {heading}\n\n{new_text}\n"
    return pat.sub(lambda m: m.group(1) + "\n\n" + new_text.strip() + "\n\n", body, count=1)


def m_first_section(body: str, heading: str) -> str:
    """取二级标题下的正文，直到下一个同级标题"""
    lines = body.split("\n")
    out, grab = [], False
    for line in lines:
        if line.startswith("## "):
            grab = (line.strip() == f"## {heading}")
            continue
        if grab:
            out.append(line)
    return "\n".join(out).strip()


def m_talk_entries(p: Project, sort: bool = False):
    # v4：dialogue.jsonl 是主载体，转成与旧解析同形的条目供下游复用
    jl = p.root / DIALOGUE_JSONL
    if jl.exists():
        recs, _errs = _fs.read_jsonl(jl)
        out = []
        for r in recs:
            sp = (r.get("speaker") or {})
            out.append({
                "ts": str(r.get("ts") or ""),
                "speaker": str(sp.get("persona") or sp.get("engine") or ""),
                "body": str(r.get("content") or ""),
                "fp": str(r.get("fp") or ""),
                "seq": int(r.get("seq") or 0),
                "turn_type": str(r.get("turn_type") or "say"),
            })
        if sort:
            out.sort(key=lambda e: e["ts"])
        return out

    f = m_talk_file(p)
    if not f.exists():
        return []
    raw = parse_dialog(read_text(f))
    seen = {}
    for i, e in enumerate(raw):
        base = _fingerprint(e)
        seen[base] = seen.get(base, 0) + 1
        e["fp"] = base + (f"#{seen[base]}" if seen[base] > 1 else "")
        e["seq"] = i + 1
    return sorted(raw, key=lambda x: x["ts"]) if sort else raw


def m_lock_path(p: Project) -> Path:
    return M_LOCK_DIR / f"{p.slug}.json"


def read_m_lock(p: Project):
    """读锁；过期或损坏返回 None。实现在 kb_core.lock。"""
    return _lock.read(m_lock_path(p))


def write_m_lock(p: Project, holder: str, minutes: int, force: bool = False):
    """取锁；已被他人持有时返回 None（同持有者续期，force 直接接管）。"""
    try:
        return _lock.acquire(m_lock_path(p), holder, minutes, force)
    except _lock.LockHeld:
        return None


def clear_m_lock(p: Project, holder: str | None = None):
    """释放锁。给了 holder 就只放自己的——atexit 不能清掉别人的在持锁。"""
    if holder is None:
        return _lock.release(m_lock_path(p), "", force=True)
    try:
        return _lock.release(m_lock_path(p), holder)
    except _lock.LockHeld:
        return False


def ensure_m_lock(p: Project, me: str, ttl: int, force: bool):
    """共享文件（digest/dialogue/context-init）同一时刻只允许一人写。

    自动锁使用 per-process token 且禁止同身份重入：同一 SI 的两个进程/会话
    不能互相把对方当成「续期」放行。手动 `kb m lock` 仍是身份级显式锁。
    """
    token = f"{me}#pid{os.getpid()}.{uuid.uuid4().hex[:6]}"
    try:
        rec = _lock.acquire(m_lock_path(p), token, max(1, ttl or 30), force,
                            allow_reentrant=False)
    except _lock.LockHeld as e:
        die(f"{e.holder} 正在改这个工作项（至 {e.expires}）。\n"
            f"     等对方 kb m lock {p.short} --release，或确认无冲突后加 --force")
    if force:
        warn(f"已强行接管锁（{me}）")
    p._m_token = token
    atexit.register(clear_m_lock, p, token)
    _HELD_LOCKS.append((m_lock_path(p), token))
    return rec


def cmd_m_lock(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    me = canonical_speaker(args.agent)
    if args.release:
        cur = read_m_lock(p)
        if not cur:
            info("当前没有锁")
            return
        if cur.get("holder") != me and not args.force:
            die(f"锁在 {cur['holder']} 手里，不是你")
        clear_m_lock(p, me if cur.get("holder") == me else None)
        ok("已释放")
        return
    rec = write_m_lock(p, me, args.ttl, args.force)
    if rec is None:
        cur = read_m_lock(p) or {}
        die(f"{p.short} 的锁在 {cur.get('holder') or '未知'} 手里"
            f"（至 {cur.get('expires')}），先 --release 或加 --force")
    ok(f"锁 → {me}")
    info(f"至 {rec['expires']}；state/brief/context/talk 的写操作都受它保护")
    return


def m_unacked(p: Project, speaker: str):
    """talk.md 的未读：按指纹定位，排除自己的发言"""
    me = canonical_speaker(speaker)
    meta, _ = load_chatlog_m(p, me)
    mark = str(meta.get("ack_upto") or "")
    entries = m_talk_entries(p)
    if not mark:
        out = entries
    else:
        idx = next((i for i, e in enumerate(entries) if e.get("fp") == mark), None)
        out = entries[idx + 1:] if idx is not None else entries
    return [e for e in out if canonical_speaker(e["speaker"]) != me]


def load_chatlog_m(p: Project, speaker: str):
    """工作项的操作流水文件，复用 chatlog 的 ack_upto 约定"""
    me = canonical_speaker(speaker)
    path = p.root / M_LOG / f"{me}.md"
    if path.exists():
        meta, body, _ = parse_frontmatter(read_text(path))
    else:
        meta, body = {}, ""
    meta.setdefault("type", "mission-log")
    meta.setdefault("project", p.slug)
    meta["agent"] = me
    if not body.strip():
        body = f"\n# {me} 的操作流水\n"
    return meta, body


def cmd_m_read(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    me = canonical_speaker(args.agent)
    unread = m_unacked(p, me)
    if getattr(args, "json", False):
        emit_json({"session": p.rel, "unread": len(unread),
                   "records": unread[: (args.limit or None)] if args.limit else unread})
        return
    if not unread:
        ok("没有你未确认的发言")
        return
    limit = args.limit if (args.limit and args.limit > 0) else len(unread)
    shown = unread[:limit]
    lines = [f"\n有 {len(unread)} 条未确认，本次展示 {len(shown)} 条\n"]
    for e in shown:
        lines.append(f"── [{e['fp']}]")
        lines.append(f"   {e['ts']} {speaker_label(e['speaker'])}")
        lines.append(e["body"] if args.full else "   " + str(e.get("preview", "")))
        lines.append("")
    if len(shown) < len(unread):
        lines.append(f"（还有 {len(unread) - len(shown)} 条未展示，水位不推进）")
    _safe_print(lines)
    if args.full:
        info(f"确认到：kb m ack {p.short} --agent {me} --to {unread[-1]['fp']}")


def cmd_m_ack(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    me = canonical_speaker(args.agent)
    if not args.to:
        die("必须指定确认到哪一条指纹，不提供无参全量确认")
    entries = m_talk_entries(p)
    hit = next((e for e in entries if e["fp"] == args.to), None)
    if hit is None:
        cand = [e for e in entries if e["fp"].startswith(args.to)]
        if len(cand) == 1:
            hit = cand[0]
        else:
            die(f"指纹 {args.to!r} 匹配到 {len(cand)} 条，请给完整指纹")
    meta, body = load_chatlog_m(p, me)
    meta["ack_upto"] = hit["fp"]
    meta["ack_upto_ts"] = hit["ts"]
    (p.root / M_LOG).mkdir(exist_ok=True)
    write_text(p.root / M_LOG / f"{me}.md", compose(meta, body))
    ok(f"水位 → {hit['ts']} {speaker_label(hit['speaker'])}")


LINKS_FILE = "links.md"
PIPE = chr(92) + "|"


def project_by_id(pid):
    for pr in all_projects():
        rec = read_project_id(pr.root) or {}
        if str(rec.get("id")) == str(pid):
            return pr
    return None


def read_link_rows(p: Project):
    """从 links.md 读现有关联（保序、保留关系说明）"""
    f = p.root / LINKS_FILE
    rows = []
    if not f.exists():
        return rows
    _meta, body, _ = parse_frontmatter(read_text(f))
    for line in body.split("\n"):
        if not line.startswith("| ") or "---" in line or "对方 id" in line:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) >= 4 and cells[0]:
            rows.append({"id": cells[0].strip("`"), "path": cells[1],
                         "role": cells[2], "mine": cells[3]})
    return rows


def conf_mode(p: Project) -> str:
    return str(p.conf.get("mode") or ("conversation" if p.kind == "mission" else "project"))


def is_minutes(p: Project) -> bool:
    """纪要型档案：内容是事后纪要，不是逐字对话，行首不是「时间 说话人」，解析不出轮次。"""
    return str(p.conf.get("fidelity") or "") == "minutes"


def conf_fidelity(p: Project) -> str:
    return str(p.conf.get("fidelity") or "summary")


def write_link_file(p: Project, given=None):
    rec = read_project_id(p.root) or {}
    conf = p.conf or {}
    ids = [str(x) for x in (conf.get("links") or [])]
    rows = []
    for pid in ids:
        other = project_by_id(pid)
        if not other:
            rows.append([f"`{pid}`", "-", "（找不到）", "-"])
            continue
        old = None
        if given:
            old = next((r for r in given if r["id"] == pid), None)
        if old is None:
            old = next((r for r in read_link_rows(p) if r["id"] == pid), None)
        idx = _fs.resolve_read(other.root / "index.md")
        if idx.exists():
            link_cell = f"[[{idx.relative_to(VAULT).as_posix()[:-3]}{PIPE}{other.short}]]"
        else:
            link_cell = other.short
        rows.append([f"`{pid}`", link_cell,
                     (old or {}).get("role") or "-", (old or {}).get("mine") or "-"])
    body = [
        f"# {p.conf.get('title') or p.slug} · 关联",
        "",
        "> 本文件由 `kb link` 生成，双向维护。一对多、多对多都支持，以 id 为准而非路径。",
        "",
        f"- 本项 id：`{rec.get('id')}`",
        f"- 类型：{p.kind}　mode：{conf_mode(p)}　fidelity：{conf_fidelity(p)}",
        "",
    ]
    if rows:
        body += ["| 对方 id | 路径 | 关系 | 我的角色 |", "|---|---|---|---|"]
        body += ["| " + " | ".join(r) + " |" for r in rows]
    else:
        body.append("_还没有关联_")
    body.append("")
    write_text(p.root / LINKS_FILE, compose({
        "type": "links", "project_id": rec.get("id"), "project": p.slug,
        "updated": now_iso(), "links": ids,
    }, "\n".join(body)))
    return len(rows)


LINK_RE = re.compile(r"\[\[([^\]]+?)\]\]")


def scan_links():
    """扫全库 wikilink，判断每条能否唯一解析。

    解析规则与 Obsidian 一致：含 / 的按路径（允许后缀匹配），不含的按文件名。
    返回 (ok, broken, ambiguous)，每项是 (来源文件, 链接目标, 命中数)。
    """
    ok, broken, ambiguous = 0, [], []
    stems = {}
    for f in VAULT.rglob("*.md"):
        if ".obsidian" in f.parts or "_state" in f.parts or "mail" in f.parts:
            continue
        stems.setdefault(f.stem, []).append(f.relative_to(VAULT).as_posix())
    for f in VAULT.rglob("*.md"):
        if ".obsidian" in f.parts or "_state" in f.parts or "mail" in f.parts:
            continue
        rel = f.relative_to(VAULT).as_posix()
        body = read_text(f)
        body = re.sub(r"```.*?```", "", body, flags=re.S)   # 围栏代码块里的示例不算
        body = re.sub(r"`[^`\n]*`", "", body)               # 行内代码同理
        body = re.sub(r"<!--.*?-->", "", body, flags=re.S)
        for m in LINK_RE.finditer(body):
            target = m.group(1).split("|")[0].split("#")[0].strip().rstrip("\\")
            if not target:
                continue
            if "/" in target:
                want = target[:-3] if target.endswith(".md") else target
                hits = [v for v in stems.get(want.split("/")[-1], [])
                        if v[:-3] == want or v[:-3].endswith("/" + want)]
            else:
                hits = stems.get(target[:-3] if target.endswith(".md") else target, [])
            if not hits:
                broken.append((rel, target, 0))
            elif len(hits) > 1:
                ambiguous.append((rel, target, len(hits)))
            else:
                ok += 1
    return ok, broken, ambiguous


def cmd_check_links(args):
    """检查所有 wikilink 能否唯一解析——Obsidian 遇歧义会静默选一个，所以要在写侧拦。"""
    ok_n, broken, ambiguous = scan_links()
    broken = [(r, t, n) for r, t, n in broken if t not in TEMPLATE_PLACEHOLDER_LINKS]
    if getattr(args, "json", False):
        emit_json({"verdict": "fail" if (broken or ambiguous) else "pass",
                   "resolved": ok_n,
                   "broken": [{"file": r, "target": t} for r, t, _ in broken],
                   "ambiguous": [{"file": r, "target": t, "hits": n} for r, t, n in ambiguous]},
                  ok=not broken and not ambiguous)
        if broken or ambiguous:
            sys.exit(1)
        return
    if broken:
        print(f"\n断链 {len(broken)} 条：")
        for rel, target, _ in broken[:20]:
            print(f"  x   {rel} → [[{target}]]")
    if ambiguous:
        print(f"\n歧义 {len(ambiguous)} 条（Obsidian 会静默选一个）：")
        for rel, target, n in ambiguous[:20]:
            print(f"  !   {rel} → [[{target}]] 命中 {n} 个文件")
            hits = [x.relative_to(VAULT).as_posix() for x in VAULT.rglob(f"{target}.md")
                    if ".obsidian" not in x.parts][:3]
            for h in hits:
                print(f"        候选：[[{h}|{target}]]")
    if not broken and not ambiguous:
        ok(f"{ok_n} 条内部链接全部唯一可解析")
        return
    sys.exit(1)


def cmd_normalize_links(args):
    """把路径形式的 wikilink 改成纯文件名（Obsidian 按名解析，搬家不再断）。

    只在「该文件名在库里唯一」时改；有歧义的保持原样并报告。
    """
    stems = {}
    for f in VAULT.rglob("*.md"):
        if ".obsidian" in f.parts or "_state" in f.parts or "mail" in f.parts:
            continue
        stems.setdefault(f.stem, []).append(f.relative_to(VAULT).as_posix())

    changed_files, skipped, replaced = 0, [], []
    for f in VAULT.rglob("*.md"):
        if ".obsidian" in f.parts or "_state" in f.parts or "mail" in f.parts:
            continue
        text = read_text(f)
        hits = []

        def repl(m):
            inner = m.group(1)
            target = inner.split("|")[0].split("#")[0].strip().rstrip("\\")
            if "/" not in target:
                return m.group(0)
            stem = target[:-3] if target.endswith(".md") else target.split("/")[-1]
            if len(stems.get(stem, [])) != 1:
                skipped.append((f.relative_to(VAULT).as_posix(), target))
                return m.group(0)
            replaced.append((target, stem))
            return "[[" + inner.replace(target, stem, 1) + "]]"

        new_text = LINK_RE.sub(repl, text)
        if new_text != text:
            changed_files += 1
            if args.apply:
                write_text(f, new_text)

    print(f"可规范化 {len(replaced)} 条链接，涉及 {changed_files} 个文件")
    if skipped:
        print(f"保持原样（文件名不唯一）{len(skipped)} 条：")
        for rel, t in skipped[:10]:
            print(f"  !   {rel} → [[{t}]]")
    if args.apply:
        ok(f"已改写 {changed_files} 个文件")
    else:
        info("这是 dry-run，加 --apply 生效")


def cmd_file_index(args):
    """生成文件名索引：给 Bases 用的 .base 文件 + 人读的 md 清单。"""
    rows = {}
    for f in VAULT.rglob("*.md"):
        if ".obsidian" in f.parts or "_state" in f.parts:
            continue
        rows.setdefault(f.stem, []).append(f.relative_to(VAULT).as_posix())
    dup = {k: v for k, v in rows.items() if len(v) > 1}

    lines = ["---", "type: file-index", "generated: true",
             f"updated: {now_iso()}", f"files: {sum(len(v) for v in rows.values())}",
             f"names: {len(rows)}", f"duplicates: {len(dup)}", "---", "",
             "# 文件名索引", "",
             "> 由 `kb file-index` 生成。Obsidian 的 bare link `[[名称]]` 按文件名解析，",
             "> 因此**重名会导致静默歧义**。下表列出全部重名。", ""]
    if dup:
        lines.append("## 重名")
        lines.append("")
        for k in sorted(dup):
            refs = "、".join(f"`{v}`" for v in dup[k])
            lines.append(f"- **{k}**（{len(dup[k])} 处）：{refs}")
    else:
        lines.append("## 重名")
        lines.append("")
        lines.append("_无_")
    lines.append("")
    lines.append("## 全部文件名")
    lines.append("")
    for k in sorted(rows):
        lines.append(f"- `{k}` → {rows[k][0] if len(rows[k]) == 1 else '（重名，见上）'}")
    write_text(VAULT / META_DIR / "file-index.md", "\n".join(lines) + "\n")

    base = ["filters:", "  and:", "    - 'file.ext == \"md\"'", "properties:",
            "  file.name:", '    displayName: 文件名',
            "  file.folder:", '    displayName: 目录',
            "  file.mtime:", '    displayName: 修改时间',
            "views:", '  - type: table', '    name: 文件名（按名分组）',
            "    order: [file.name, file.folder, file.mtime]",
            "    groupBy:", "      property: file.name", "      direction: ASC"]
    write_text(VAULT / META_DIR / "file-index.base", "\n".join(base) + "\n")
    ok(f"已生成 _meta/file-index.md 与 _meta/file-index.base（重名 {len(dup)} 组）")


def cmd_link(args):
    a = resolve_project(args.a)
    b = resolve_project(args.b)
    ia = str((read_project_id(a.root) or {}).get("id") or "")
    ib = str((read_project_id(b.root) or {}).get("id") or "")
    if not ia or not ib:
        die("两边都必须有 _id.json，否则关联不牢")
    if ia == ib:
        die("不能和自己关联")

    for p, other, pid, role_me, role_other in (
            (a, b, ib, args.role, args.role_other),
            (b, a, ia, args.role_other, args.role)):
        conf = p.conf
        ids = [str(x) for x in (conf.get("links") or [])]
        if pid not in ids:
            ids.append(pid)
            conf["links"] = ids
            p.save_conf()
        old = read_link_rows(p)
        kept = [r for r in old if r["id"] != pid]
        kept.append({"id": pid, "path": other.short, "role": role_other or "关联",
                     "mine": role_me or "关联"})
        conf["links"] = [r["id"] for r in kept if project_by_id(r["id"])]
        p.save_conf()
        write_link_file(p, kept)
    ok(f"已双向关联：{a.short} ⇄ {b.short}")


@_generated_locked
def cmd_links(args):
    """列出关联，并顺手重建 links.md（它是生成物，列表与文件必须一致）。"""
    p = resolve_doc_target(args.project)
    ids = [str(x) for x in (p.conf.get("links") or [])]
    print(f"\n{p.short}　id `{(read_project_id(p.root) or {}).get('id')}`")
    if not ids:
        info("没有关联")
        return
    rows = []
    for pid in ids:
        other = project_by_id(pid)
        rows.append([other.short if other else "（找不到）", other.kind if other else "-",
                     f"`{pid[:8]}`"])
    print(table(["关联项目", "类型", "id 前 8 位"], rows))
    write_link_file(p)


def _age_hours(stamp: str):
    try:
        dt = datetime.fromisoformat(str(stamp))
    except Exception:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return (datetime.now().astimezone() - dt).total_seconds() / 3600.0


def cmd_m_check(args):
    """备份自检：档案是否够格被称作「完整备份」"""
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    good, warn, bad = [], [], []

    tf = m_talk_file(p)          # v3 是 dialogue.md，v2 遗留才是 talk.md
    n = len(m_talk_entries(p))
    total = 0
    if (p.root / DIALOGUE_JSONL).exists():
        total = n
    elif tf.exists():
        total = sum(1 for ln in read_text(tf).split("\n") if ln.startswith("## "))
    if n:
        good.append(f"可解析对话 {n} 段（{M_TALK} 共 {total} 个二级段落）")
    elif is_minutes(p):
        warn.append(f"fidelity=minutes：{total} 个段落是事后纪要，不参与轮次统计（内容仍在，只是不可逐条重放）")
    elif total:
        bad.append(f"{M_TALK} 有 {total} 个段落，但没有一个符合「## 时间 说话人」，格式错了")
    elif exists(p.root / M_DIALOGUE):
        warn.append("对话还没开始（新档案，正常）")
    else:
        bad.append(f"{M_TALK} 里没有任何对话段")
    if n and total > n:
        warn.append(f"另有 {total - n} 段不符合对话格式，未计入（附录或小标题）")

    fid = conf_fidelity(p)
    if fid == "verbatim":
        good.append("fidelity=verbatim（声明逐字）")
    else:
        warn.append(f"fidelity={fid}（不是逐字，使用者要知情）")

    for name, field, limit in (("env.md", "captured", 24), ("restore.md", "generated", 24)):
        f = _fs.resolve_read(p.root / name)
        if not f.exists():
            bad.append(f"缺少 {name}，跑 kb m env / kb m restore")
            continue
        m, _, _ = parse_frontmatter(read_text(f))
        age = _age_hours(m.get(field) or "")
        if age is None:
            warn.append(f"{name} 没有可解析的 {field}")
        elif age > limit:
            warn.append(f"{name} 已 {age:.0f} 小时未更新（>{limit}h）")
        else:
            good.append(f"{name} {age:.1f} 小时前更新")

    smeta, _ = m_state_meta(p)
    st = str(smeta.get("status") or "").lower()
    where = "digest.md" if exists(p.root / M_DIGEST) else M_STATE
    if st in ("done", "archived", "closed"):
        good.append(f"状态 {st}（{where}）")
    elif smeta.get("next") and not is_placeholder(smeta.get("next")):
        good.append("已登记下一步")
    elif is_placeholder(smeta.get("next")):
        bad.append(f"{where} 的 next 还是模板占位「{smeta.get('next')}」，等于没登记")
    else:
        bad.append(f"{where} 既没 done 也没 next，接手者会卡住")

    ids = [str(x) for x in (p.conf.get("links") or [])]
    if ids:
        good.append(f"关联 {len(ids)} 个项目")
    elif args.require_links:
        bad.append("要求关联但 links 为空")

    dirty = [ln for ln in git("status", "--porcelain", "-uall",
                              p.rel).stdout.splitlines() if p.rel in ln]
    if dirty:
        warn.append(f"{len(dirty)} 个文件未提交")
    else:
        good.append("工作区干净")

    if getattr(args, "json", False):
        emit_json({"session": p.rel, "ok": not bad, "good": good,
                   "warn": warn, "bad": bad,
                   "counts": {"good": len(good), "warn": len(warn), "bad": len(bad)}})
        if bad:
            sys.exit(1)
        return

    for x in good:
        print(f"  ok  {x}")
    for x in warn:
        print(f"  !   {x}")
    for x in bad:
        print(f"  x   {x}")
    print(f"\n{len(good)} 合格 / {len(warn)} 提示 / {len(bad)} 不合格")
    if bad:
        sys.exit(1)


def cmd_m_env(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    ident = require_identity(args.agent, "环境快照")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()

    import platform
    py = platform.python_version()
    reg = load_identities()
    _ie, _iw = identity_problems()
    verified = "是" if not _ie else f"否（{len(_ie)} 条问题）"
    write_text(p.root / "env.md", compose({
        "type": "mission-env",
        "project": p.slug,
        "captured": now_iso(),
        "captured_by": me,
    }, f"""
# 环境快照

> 用于「无损唤起」：换一台机器、换一个模型，照着这张表就能把当时的条件还原。

## 运行时

| 项 | 值 |
|---|---|
| 采集时间 | {now_iso()} |
| 采集者 | {me} |
| Python | {py} |
| 平台 | {platform.platform()} |
| vault | `{VAULT.as_posix()}` |
| 版本库 | `{GIT_DIR.as_posix() if has_git() else '（无）'}` |
| 注册表自检 | {verified} |

## 参与身份

""" + "\n".join(f"- `{i}`（{rec['meta'].get('display') or i}，{rec['meta'].get('status') or 'active'}）"
                 for i, rec in sorted(reg.items())) + """

## 复现要点

- 代码在 `_tools/`，不在 vault 内；第三方如需读码，看 `code/` 里的 markdown 化副本
- 结论依赖的命令与参数见 `log/` 各人的流水
- 环境变量 `KB_VAULT` / `KB_GIT_DIR` 可把工具指向副本，用于演练
"""))
    ok(f"环境快照 → {(p.root / 'env.md').relative_to(VAULT).as_posix()}")
    index_project(p)


def cmd_m_restore(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    smeta, sbody = m_state_meta(p)
    snaps = sorted(m_code_dir(p).glob("*.md")) if m_code_dir(p).exists() else []
    dlg = m_talk_entries(p)
    talk_n = len(dlg)
    if not talk_n:
        tf = p.root / M_TALK
        if tf.exists():
            talk_n = sum(1 for ln in read_text(tf).split("\n") if ln.startswith("## "))
    rows = []
    for sm in snaps:
        m, _, _ = parse_frontmatter(read_text(sm))
        rows.append([f"`{m.get('origin')}`", str(m.get('lines')), str(m.get('sha1'))[:12],
                     str(m.get('captured'))[:19]])
    body = [
        "# 无损唤起步骤",
        "",
        f"> 生成于 {now_iso()}。目标：让另一个人或另一个模型，在不问你任何问题的前提下接上。",
        "",
        "## 1. 先读这三份",
        "",
        "| 顺序 | 文件 | 为什么 |",
        "|---|---|---|",
        f"| 1 | `{M_STATE}` | 做到哪、下一步、卡点 |",
        f"| 2 | `{M_CONTEXT}` | 背景、已定决策、踩过的坑 |",
        f"| 3 | `{M_TALK}` | 完整对话，共 {talk_n} 段 |",
        "",
        "## 2. 环境",
        "",
        (f"见 `env.md`（{now_iso()[:10]} 采集）" if _fs.exists(p.root / "env.md")
         else "**还没有环境快照**，先跑 `kb m env`"),
        "",
        "## 3. 代码位置",
        "",
    ]
    if rows:
        body += ["| 原件 | 行数 | sha1 | 抓取时间 |", "|---|---|---|---|"]
        body += ["| " + " | ".join(r) + " |" for r in rows]
    else:
        body.append("_没有代码快照_")
    body += [
        "",
        "## 4. 接着干",
        "",
        f"下一步：{smeta.get('next') or '（未填，先问主人）'}",
        "",
        "```bash",
        f"kb m read {p.short} --agent <你>",
        f"kb m state {p.short} --agent <你> --next \"...\"",
        "```",
        "",
        "## 5. 别重踩的坑",
        "",
        m_first_section(sbody, "卡点") or "见 context.md",
        "",
    ]
    write_text(p.root / "restore.md", compose({
        "type": "mission-restore", "project": p.slug, "generated": now_iso(),
        "talk_entries": talk_n, "snapshots": len(snaps),
    }, "\n".join(body)))
    ok(f"唤起步骤 → {_fs.resolve_write(p.root / 'restore.md').relative_to(VAULT).as_posix()}")


def cmd_m_bump(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    ident = require_identity(args.agent, "登记变更")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    # v3 会话没有 brief/context，对应物是 context-init.md
    mapping = {"brief": "context-init.md", "context": "context-init.md",
               "digest": M_DIGEST, "context-init": "context-init.md"}
    name = mapping.get(args.file, args.file)
    f = _fs.resolve_read(p.root / name)
    if not f.exists() and exists(p.root / M_DIGEST):
        f = _fs.resolve_read(p.root / "context-init.md")
    if not f.exists():
        die(f"缺少 {name}")

    ensure_m_lock(p, me, args.ttl, args.force)
    meta, body, _ = parse_frontmatter(read_text(f))
    meta["version"] = int(meta.get("version") or 1) + 1
    meta["updated"] = now_iso()
    meta["updated_by"] = me
    entry = f"- {chat_now()}　v{meta['version']}　{args.note.strip()}（{me}）"
    body = body.rstrip("\n")
    if "## 变更记录" in body:
        body = body + "\n" + entry + "\n"
    else:
        body = body + "\n\n## 变更记录\n\n" + entry + "\n"
    write_text(f, compose(meta, body))
    clear_m_lock(p, getattr(p, "_m_token", me))
    ok(f"{name} → v{meta['version']}")
    index_project(p)


def cmd_m_inbox(args):
    me = canonical_speaker(args.agent)
    rows = []
    for p in all_projects():
        if p.kind not in ("mission", "session", "specialist"):
            continue
        unread = m_unacked(p, me)
        if args.unread_only and not unread:
            continue
        smeta, _ = m_state_meta(p)
        lk = read_m_lock(p)
        rows.append([p.slug, str(smeta.get("status") or "open"), str(len(unread)),
                     (lk or {}).get("holder") or "空闲",
                     str(smeta.get("next") or "-")[:36]])
    if not rows:
        info("没有需要处理的工作项")
        return
    rows.sort(key=lambda r: (-int(r[2]), r[0]))
    print(table(["工作项", "状态", "我未确认", "当前锁", "下一步"], rows))
    print()


def refresh_subject_memory(slug: str) -> Path | None:
    if not slug:
        return None
    hits = list((VAULT / SUBJECTS_DIR).glob(f"sub-*-{slug}.md"))
    if len(hits) != 1:
        return
    meta, _body, _s, _e = _fm.parse(read_text(hits[0]))
    code = str(meta.get("life_id") or "").replace("-", "")[:12]
    rows = []
    for f in sorted((VAULT / "sessions").glob("*/_project.yaml")):
        sm, _, _, _ = _fm.parse(read_text(f))
        if str(sm.get("subject") or "") != slug:
            continue
        rows.append(f"| `{f.parent.name}` | {sm.get('title') or f.parent.name} | "
                    f"`{sm.get('thinking_model') or ''}` | {sm.get('status') or ''} |")
    lines = [f"# {meta.get('name') or slug} · 长期记忆索引", "",
             "> SI 长期记忆只读索引；记忆碎片唯一载体是 `sessions/<session>/`。",
             "> 不复制 digest 正文，只做入口。", "", "## 记忆碎片", "",
             "| 会话 | 标题 | 思维模型 | 状态 |", "|---|---|---|---|"]
    lines += rows or ["| - | - | - | - |"]
    lines += ["", f"共 {len(rows)} 个碎片。", ""]
    out = VAULT / SUBJECTS_DIR / slug / f"sub-{code}-memory.md"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(_fm.dump({"type": "subject-memory", "subject": slug,
                             "subject_code": code, "life_id": meta.get("life_id"),
                             "updated": now_iso(), "updated_by": "kb"},
                            "\n".join(lines)), encoding="utf-8", newline="\n")
    return out


def cmd_m_new(args):
    """建一份会话档案：sessions/<日期>-<序号>-<主题>/。"""
    raw_name = _slugify(getattr(args, "name", "") or "")
    project = (getattr(args, "project_slug", None) or "").strip()

    flat_root = VAULT / "sessions"
    if project:
        proj_root = PROJECTS / project
        if not (proj_root / PROJECT_CONF).exists():
            die(f"项目不存在：projects/{project}")
    base = flat_root
    base.mkdir(parents=True, exist_ok=True)

    # v5.10 命名：<yyyymmddHHMMSS>-<8 位唯一码>（标题进 frontmatter，不进目录名）。
    # 显式传入旧式 <yyyymmdd-NN-主题> 时保留，兼容既有脚本与测试。
    ts = now_stamp()
    if raw_name and re.match(r"^\d{8}-\d{2}-", raw_name):
        slug = raw_name
    else:
        uid = uuid.uuid4().hex[:8]
        slug = f"{ts}-{uid}" + (f"-{raw_name}" if raw_name else "")

    root = base / slug
    if root.exists():
        die(f"{root.relative_to(VAULT).as_posix()} 已存在")

    p = Project(slug, root)
    persona_slug = getattr(args, "persona", None)
    # K10：带 --persona 建的是「项目专员」，不是 v3 的普通会话；
    # 不写 persona_slug 的话，之后换引擎、权限判定、tail-turns 全部认不出归属。
    kind = "specialist" if persona_slug else "session"
    p.create(args.title or slug, [], args.agent or DEFAULT_AGENT, kind=kind)
    conf = p.conf
    conf["kind"] = kind
    conf["slug"] = slug
    if project:
        conf["project_slug"] = project
    if persona_slug:
        try:
            prec = load_persona_checked(persona_slug, getattr(args, "agent", ""))
        except FileNotFoundError:
            die(f"找不到生命体 {persona_slug!r}")
        conf["persona_slug"] = persona_slug
        conf["life_id"] = prec.life_id
        conf["engine"] = prec.engine
    # creator 必须落在会话 conf 里：kb list 与 008 §10 写权判定都读它。
    # 历史会话没有这行，list 侧做了三级回退（creator → persona_slug → _id.json）。
    conf["creator"] = persona_slug or str(args.agent or DEFAULT_AGENT)
    tm = canonical_speaker(str(args.agent or ""))
    conf["subject"] = persona_slug or ""
    conf["thinking_model"] = tm
    conf["initial_thinking_model"] = tm
    conf["fidelity"] = "verbatim" if getattr(args, "verbatim", False) else "summary"
    local_dir = str(getattr(args, "local_session", None) or "").strip()
    if not local_dir:
        local_dir = "unknown"
        warn("未提供 --local-session，登记为 unknown；可稍后 kb s local 补录")
    elif local_dir != "unknown" and not Path(local_dir).is_absolute():
        die("--local-session 必须是绝对路径或 unknown")
    conf["local_session_dir"] = local_dir
    conf["local_session_agent"] = (tm.split("@", 1)[1] if "@" in tm else "unknown")
    conf["local_session_updated"] = now_iso()
    p.save_conf()

    for d in ("artifacts",):
        (root / d).mkdir(parents=True, exist_ok=True)

    if getattr(args, "legacy_md", False):
        write_text(root / M_DIALOGUE, compose(
        {"type": "dialogue", "session": slug,
         "title": args.title or slug}, ""))
    else:
        # v4：主载体是 JSONL，建档时先落一个空文件，首轮 talk 再追加
        (root / DIALOGUE_JSONL).write_bytes(b"")

    write_text(root / M_DIGEST, compose({
        "type": "session-digest",
        "session": slug,
        "project": project or "_inbox",
        "status": "open",
        "step": 0,
        "updated": now_iso(),
        "updated_by": args.agent or "-",
        "next": "待填：接手的人第一步该做什么",
    }, """
# 蒸馏

## 做到哪

还没开始。

## 决策与排除的方案

（待补）

## 遗留问题

（待补）
"""))

    write_text(root / "context-init.md", compose({
        "type": "session-context",
        "session": slug,
        "project": project or "_inbox",
        "created_by": args.agent or "-",
    }, """
# 开场上下文

## 这次对话为什么发生

（待补：目标、边界、不做什么）

## 背景与资料

（待补：相关文件、前置结论、外部链接）
"""))

    # 建完就把 env / restore 一并生成，否则新档案立刻通不过 m check
    import types
    _a = types.SimpleNamespace(project=root.relative_to(VAULT).as_posix(),
                               agent=args.agent or DEFAULT_AGENT)
    for _fn in (cmd_m_env, cmd_m_restore):
        try:
            _fn(_a)
        except SystemExit:
            pass

    ok(f"新建会话 {root.relative_to(VAULT).as_posix()}（{args.title or slug}）")
    info(f"唯一标识 {p.id}")
    if project:
        info(f"归属项目 {project}，绑定后跑 kb sync {root.relative_to(VAULT).as_posix()}")
    else:
        info("未指定 --project，暂放 _inbox；确定归属后再迁移或 kb sync")
    mem = refresh_subject_memory(persona_slug) if persona_slug else None
    if getattr(args, "no_seal", False):
        warn("已跳过自动提交，标识在下次提交前仍可被改写")
    else:
        paths = [root / ID_FILE, p.conf_path,
                 root / ("dialogue.md" if getattr(args, "legacy_md", False) else DIALOGUE_JSONL),
                 root / M_DIGEST]
        if mem is not None:
            paths.append(mem)
        seal_commit(paths, f"新建会话 {slug}：封存标识 {str(p.id)[:8]}")
    index_project(p)
    if getattr(args, "json", False):
        emit_json({"session": root.relative_to(VAULT).as_posix(), "slug": slug,
                   "project": project or "_inbox", "session_id": str(p.id),
                   "fidelity": (p.conf or {}).get("fidelity", "summary"),
                   "dialogue": "dialogue.md" if getattr(args, "legacy_md", False)
                   else DIALOGUE_JSONL})


def load_persona_checked(slug: str, acting: str, action: str = "写入"):
    """加载 persona 并校验「本次写入的引擎 == 人格登记的引擎」。

    这是纠错措施：人格绑死 model+harness，若写入方不是登记的那一个，
    多半是顶了别人的身份——直接拒绝，并要求先问主人，而不是静默放行。
    """
    rec = _persona.load_persona(VAULT, slug)
    want = str(rec.meta.get("current_engine") or "").strip().strip('"')
    got = str(acting or "").strip().strip('"')

    def _canon(name: str) -> str:
        """把旧名/槽位名/别名归一成身份 id，避免 example-agent 与 deepseek_...@example-agent 互不认。"""
        if not name or name.startswith(OWNER_PREFIXES):
            return name
        r = resolve_identity(name)
        return str((r or {}).get("meta", {}).get("id") or name)

    if want and got and _canon(want) != _canon(got):
        die(f"{action}：身份错认——persona「{slug}」登记的引擎是 {want}，"
            f"而本次写入来自 {got}。\n"
            f"     可能原因：① 你顶了别人的身份；② 该人格刚换了引擎但档案没更新。\n"
            f"     请先询问主人这是哪一种，确认之前不要重试。")
    return rec


def _deny_advisor_write(persona_slug: str | None, acting: str, action: str) -> None:
    """顾问（advisor）全局只读：除本人会话记录外，拒绝所有写动作。"""
    if not persona_slug:
        return
    prec = load_persona_checked(persona_slug, acting, action)
    if str(prec.meta.get("world_role") or "") == "advisor":
        die(f"{action}：顾问为全局只读，只能写本人会话记录")


def _require_mail_right(persona_slug: str | None, acting: str, action: str):
    """邮件是人格权利：默认 enabled，不随 world_role 变化；disabled 仅由主人显式设置。"""
    if not persona_slug:
        die(f"{action}：缺少 --persona")
    if not str(acting or "").strip():
        die(f"{action}：必须提供 --agent（或设置 KB_AGENT），否则无法校验人格绑定")
    if acting:
        prec = load_persona_checked(persona_slug, acting, action)
    else:
        try:
            prec = _persona.load_persona(VAULT, persona_slug)
        except FileNotFoundError:
            die(f"找不到生命体 {persona_slug!r}")
    if not prec.mail_enabled:
        die(f"{action}：邮件权已被主人限制")
    return prec


def require_session_write(p: "Project", persona_slug: str | None, acting: str = "") -> None:
    """带 --persona 时必须过会话所有权（008 §10）。talk / log / state 共用。"""
    if not persona_slug:
        return
    prec = load_persona_checked(persona_slug, acting, "发言/记录")
    rel = p.root.relative_to(VAULT).as_posix() + "/dialogue.jsonl"
    okp, why = _persona.check_persona_permission(prec, project_id=None,
                                                rel_path=rel, mode="write", ip_id=None)
    if not okp:
        die(f"不能写这个会话：{why}")


def cmd_m_local(args):
    """登记/修正会话的 agent 本地会话目录。"""
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    ident = require_identity(args.agent, "登记本地会话")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    persona = getattr(args, "persona", None)
    if not me.startswith(OWNER_PREFIX):
        if not persona:
            die("登记本地会话需要 --persona（本人）或 owner")
        require_session_write(p, persona, args.agent)
    raw = str(args.path or "").strip()
    if raw != "unknown" and not Path(raw).is_absolute():
        die("本地会话目录必须是绝对路径或 unknown")
    conf = p.conf
    tm = canonical_speaker(str(conf.get("thinking_model") or conf.get("engine") or args.agent or ""))
    conf["local_session_dir"] = raw
    conf["local_session_agent"] = (tm.split("@", 1)[1] if "@" in tm else "unknown")
    conf["local_session_updated"] = now_iso()
    p.save_conf()
    if getattr(args, "json", False):
        emit_json({"session": p.rel, "local_session_dir": raw,
                   "local_session_agent": conf["local_session_agent"]})
        return
    ok(f"{p.slug} 本地会话目录 → {raw}")


def cmd_m_talk(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    msg = (args.message or "").strip()
    if not msg:
        die("内容不能为空")
    ident = require_identity(args.agent, "发言")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    # v5.13.1：带 --persona 时必须过会话所有权（008 §10：只有创建者可写）。
    # 之前 talk/log 完全没校验——非创建者能直接往别人会话里写，G4 判据一抓到的就是这条。
    require_session_write(p, getattr(args, "persona", None), getattr(args, "agent", ""))
    ensure_m_lock(p, me, args.ttl, args.force)
    ensure_thinking_model(
        p, me, getattr(args, "allow_model_switch", False),
        persona_slug=getattr(args, "persona", None),
        life_id=_persona_life_id(getattr(args, "persona", None)),
    )
    conf = p.conf

    # v4：有 dialogue.jsonl 或会话已是 v4（无 dialogue.md）→ 写 JSONL
    if (p.root / DIALOGUE_JSONL).exists() or not (p.root / M_DIALOGUE).exists():
        rec = _session.append_turn_v4(
            p.root, engine=me,
            persona_slug=getattr(args, "persona", None),
            life_id=_persona_life_id(getattr(args, "persona", None)),
            turn_type=getattr(args, "turn_type", None) or "say",
            title=getattr(args, "title", None) or "",
            content=msg,
            refs=list(getattr(args, "ref", None) or []),
            needs=list(getattr(args, "need", None) or []),
        )
        clear_m_lock(p, getattr(p, "_m_token", me))
        refresh_subject_memory(str(conf.get("subject") or getattr(args, "persona", "") or ""))
        index_project(p)
        if getattr(args, "json", False):
            emit_json({"session": p.rel, "seq": rec["seq"], "fp": rec["fp"],
                       "turn_id": rec["turn_id"], "turn_type": rec["turn_type"]})
            return
        ok(f"{me} 已记录（seq {rec['seq']}，fp {rec['fp']}）")
        return

    # v3 兼容：写 dialogue.md（HTML 注释分段）
    f = m_talk_file(p)
    if f.exists():
        text = read_text(f)
    else:
        text = compose({"type": "dialogue", "session": p.slug,
                        "title": p.conf.get("title") or p.slug}, "")
    ts = datetime.now().astimezone().isoformat(timespec="seconds")
    write_text(f, _session.append(text, me, ts, msg))
    clear_m_lock(p, getattr(p, "_m_token", me))
    refresh_subject_memory(str(conf.get("subject") or getattr(args, "persona", "") or ""))
    ok(f"{me} 已记录")
    index_project(p)


def ensure_thinking_model(p: Project, me: str, allow: bool = False,
                          persona_slug: str | None = None,
                          life_id: str | None = None) -> None:
    conf = p.conf
    old = canonical_speaker(str(conf.get("thinking_model") or conf.get("engine") or ""))
    if not old:
        warn(f"历史会话 {p.slug} 无 thinking_model，已登记为 {me}")
        conf["thinking_model"] = me
        conf.setdefault("initial_thinking_model", me)
        p.save_conf()
        return
    if old != me:
        if not allow:
            die(f"会话 {p.slug} 固定思维模型为 {old}，本次是 {me}。\n"
                f"     确认要换模请加 --allow-model-switch；会写入换模事件轮。")
        hist = list(conf.get("thinking_model_history") or [])
        hist.append(f"{now_iso()} {old} -> {me}")
        conf["thinking_model"] = me
        conf["thinking_model_history"] = hist
        conf.setdefault("initial_thinking_model", old)
        p.save_conf()
        _session.append_turn_v4(
            p.root, engine=me, persona_slug=persona_slug, life_id=life_id,
            turn_type="state", title="thinking-model-switch",
            content=f"thinking_model: {old} -> {me}", refs=[], needs=[],
        )


def cmd_m_log(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    ident = require_identity(args.agent, "记录")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    require_session_write(p, getattr(args, "persona", None), getattr(args, "agent", ""))
    ensure_thinking_model(
        p, me, getattr(args, "allow_model_switch", False),
        persona_slug=getattr(args, "persona", None),
        life_id=_persona_life_id(getattr(args, "persona", None)),
    )
    d = p.root / M_LOG
    d.mkdir(exist_ok=True)
    path = d / f"{me}.md"

    if not path.exists():
        write_text(path, compose({
            "type": "mission-log",
            "project": p.slug,
            "agent": me,
        }, f"\n# {me} 的操作流水\n"))

    meta, body, _ = parse_frontmatter(read_text(path))
    block = [f"## {chat_now()}", "", f"- 动作：{args.message.strip()}"]
    if args.cmd:
        block.append(f"- 命令：`{args.cmd}`")
    if args.files:
        block.append("- 影响：" + "、".join(f"`{x}`" for x in args.files))
    if args.result:
        block.append(f"- 结果：{args.result}")
    block.append("")
    write_text(path, compose(meta, body.rstrip("\n") + "\n\n" + "\n".join(block)))
    if getattr(args, "json", False):
        emit_json({"session": p.rel, "log": path.relative_to(VAULT).as_posix()})
        return
    ok(f"已追加到 {path.relative_to(VAULT).as_posix()}")
    index_project(p)


def m_history_rows(body: str):
    rows, grab = [], False
    for line in body.split("\n"):
        if line.startswith("## "):
            grab = line.strip() == "## 版本历史"
            continue
        if grab and line.startswith("| "):
            plain = line.replace("|", "").replace(" ", "")
            if not plain or not plain.strip("-:"):
                continue
            if "sha1" in line:
                continue
            rows.append(line)
    return rows


def cmd_m_snap(args):
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    ident = require_identity(args.agent, "快照")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()

    src = Path(args.file)
    if not src.exists():
        die(f"文件不存在：{args.file}")
    text = src.read_text(encoding="utf-8", errors="replace")
    lines = text.split("\n")
    total = len(lines)
    if args.lines:
        try:
            a, _, b = args.lines.partition(":")
            lo = max(1, int(a or 1))
            hi = min(total, int(b) if b else total)
        except ValueError:
            die("--lines 格式：起:止，例如 1:120")
        lines = lines[lo - 1:hi]
    body = "\n".join(lines)
    digest = hashlib.sha1(body.encode("utf-8")).hexdigest()

    try:
        origin_rel = src.relative_to(VAULT).as_posix()
    except ValueError:
        origin_rel = str(src).replace("\\", "/")
        parts_ = [x for x in origin_rel.split("/") if x and not x.endswith(":")]
        origin_rel_label = "__".join(parts_[-3:])
    else:
        origin_rel_label = origin_rel

    flat = re.sub(r"[^0-9A-Za-z._-]+", "__", origin_rel_label)
    flat = re.sub("^_{2,}|_{2,}$", "", flat)
    out = _fs.resolve_write(m_code_dir(p) / f"{flat}.md")
    out.parent.mkdir(parents=True, exist_ok=True)

    hist = []
    if out.exists():
        old_meta, old_body, _ = parse_frontmatter(read_text(out))
        old_sha = str(old_meta.get("sha1") or "")
        if old_sha == digest:
            ok(f"内容未变（sha1 {digest[:12]}），跳过")
            return
        hist = m_history_rows(old_body)
        hist.insert(0, f"| `{old_sha[:12]}` | {old_meta.get('lines') or '-'} | "
                       f"{old_meta.get('captured') or '-'} | {old_meta.get('captured_by') or '-'} |")
        hist = hist[:9]

    fence = "~~~~" if "```" in body else "```"
    lang = LANG_BY_EXT.get(src.suffix.lower(), "")
    tail = ""
    if hist:
        tail = ("\n## 版本历史\n\n| 旧 sha1 | 行数 | 抓取时间 | 抓取者 |\n"
                "|---|---|---|---|\n" + "\n".join(hist) + "\n")

    write_text(out, compose({
        "type": "code-snapshot",
        "project": p.slug,
        "origin": origin_rel,
        "lines": len(lines),
        "sha1": digest,
        "lang": lang or "text",
        "captured": now_iso(),
        "captured_by": me,
        "revisions": len(hist) + 1,
    }, f"""
# {src.name}

来源：`{origin_rel}`　行数：{len(lines)}　sha1：`{digest[:12]}`

> 这是代码的 markdown 化副本，供无法访问该路径的第三方 AI 阅读。
> 原件改了它不会跟着变，重新跑 `kb m snap` 刷新；历次版本见文末表格。

{fence}{lang}
{body}
{fence}
{tail}"""))
    suffix = f"（第 {len(hist) + 1} 版，旧版留痕）" if hist else ""
    ok(f"已快照 {origin_rel} → {out.relative_to(VAULT).as_posix()}{suffix}")
    index_project(p)


def cmd_m_adopt(args):
    """把迁移遗留的 state.md 并进 digest.md（v3 的唯一进度出处），可选择删掉旧文件。

    只填 digest 里仍是占位/零值的字段，已有的真实内容一律不覆盖。
    """
    p = resolve_project(args.project)
    st, dig = _fs.resolve_read(p.root / M_STATE), _fs.resolve_read(p.root / M_DIGEST)
    if not st.exists():
        info(f"{p.short} 没有 state.md，无需归位")
        return
    if not dig.exists():
        die("这不是 v3 会话（没有 digest.md）；v2 请直接用 state.md")
    ident = require_identity(args.agent, "归位状态")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    ensure_m_lock(p, me, args.ttl, args.force)

    smeta, sbody, _ = parse_frontmatter(read_text(st))
    dmeta, dbody, _ = parse_frontmatter(read_text(dig))

    moved = []
    for k in ("status", "step", "next"):
        cur = dmeta.get(k)
        old = smeta.get(k)
        if old in (None, "") or is_placeholder(old):
            continue
        if k == "step":
            if int(cur or 0) < int(old or 0):
                dmeta[k] = old
                moved.append(f"step {cur or 0}→{old}")
        elif is_placeholder(cur):
            dmeta[k] = old
            moved.append(f"{k}「{old}」")

    for sec, src in (("做到哪", "做到哪"), ("卡点", "卡点")):
        cur = m_first_section(dbody, sec)
        old = m_first_section(sbody, src)
        if old and is_placeholder(cur) and not is_placeholder(old):
            dbody = _replace_section(dbody, sec, old)
            moved.append(f"「{sec}」段落")

    dmeta["adopted_from"] = "state.md"
    dmeta["adopted_by"] = me
    dmeta["adopted_at"] = now_iso()
    dmeta["updated"] = now_iso()
    dmeta["updated_by"] = me
    if args.apply:
        write_text(dig, compose(dmeta, dbody))
        st.unlink()
        moved.append("已删除 state.md")
    clear_m_lock(p, getattr(p, "_m_token", me))

    if not moved:
        diff = []
        for k in ("next", "status", "step"):
            a, b = dmeta.get(k), smeta.get(k)
            if a not in (None, "") and b not in (None, "") and str(a) != str(b):
                diff.append(f"{k}：digest「{a}」／state「{b}」")
        info("digest 已有进度，未覆盖任何字段")
        if diff:
            print("     两边不一致，请人工确认（未改动）：")
            for d_ in diff:
                print(f"     - {d_}")
    else:
        for m_ in moved:
            print(f"     - {m_}")
        if args.apply:
            ok(f"{p.short} 状态已归位到 digest.md")
        else:
            info("这是 dry-run，加 --apply 落盘并删除 state.md")
    index_project(p)


def cmd_m_state(args):
    if getattr(args, "persona", None):
        load_persona_checked(args.persona, getattr(args, "agent", ""), "写入")
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    require_session_write(p, getattr(args, "persona", None), getattr(args, "agent", ""))
    ident = require_identity(args.agent, "更新状态")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    ensure_thinking_model(
        p, me, getattr(args, "allow_model_switch", False),
        persona_slug=getattr(args, "persona", None),
        life_id=_persona_life_id(getattr(args, "persona", None)),
    )
    ensure_m_lock(p, me, args.ttl, args.force)
    meta, body = m_state_meta(p)

    done = getattr(args, "done", None) or m_first_section(body, "做到哪") or "还没开始。"
    nxt = getattr(args, "next", None)
    nxt = nxt if nxt is not None else str(meta.get("next") or "待填。")
    block = getattr(args, "block", None)
    block = block if block is not None else (m_first_section(body, "卡点") or "无。")

    meta.update({
        "type": "mission-state",
        "project": p.slug,
        "status": args.status or str(meta.get("status") or "open"),
        "step": int(args.step) if args.step is not None else int(meta.get("step") or 0),
        "updated": now_iso(),
        "updated_by": me,
        "next": nxt,
    })
    # v3 会话写 digest.md，不再生成 state.md（否则 doctor 会一直报「迁移遗留」）
    if exists(p.root / M_DIGEST):
        dmeta, dbody, _ = parse_frontmatter(read_text(p.root / M_DIGEST))
        dmeta.update({k: meta[k] for k in ("status", "step", "updated", "updated_by", "next")})
        write_text(p.root / M_DIGEST, compose(dmeta, dbody))
        clear_m_lock(p, getattr(p, "_m_token", me))
        refresh_subject_memory(str(p.conf.get("subject") or getattr(args, "persona", "") or ""))
        ok(f"状态已写入 digest.md（{dmeta.get('status')}，第 {dmeta.get('step')} 步，{me}）")
        index_project(p)
        return

    write_text(p.root / M_STATE, compose(meta, f"""
# 当前状态

## 做到哪

{done}

## 下一步

{nxt}

## 卡点

{block}
"""))
    clear_m_lock(p)
    ok(f"状态已更新（{meta['status']}，第 {meta['step']} 步，{me}）")
    index_project(p)


def _session_index_v3(p: Project) -> str:
    """v3 会话的 index：只读 digest / context-init，不再假装有 brief 与 context。"""
    meta, dbody = m_state_meta(p)
    ci = p.root / "context-init.md"
    ci_body = ""
    if _fs.exists(ci):
        _, ci_body, _ = parse_frontmatter(read_text(ci))
    title = str(p.conf.get("title") or p.slug)
    dlg = m_talk_entries(p)
    lock = read_m_lock(p)
    parts = [
        dump_frontmatter({
            "type": "index",
            "project": p.slug,
            "project_id": p.id,
            "title": title,
            "generated": True,
            "updated": now_iso(),
        }),
        f"# {title}", "",
        "> 会话档案，自动生成。先看「状态」与「下一步」，细节去 dialogue.md。", "",
        "## 一句话状态", "",
        f"- 状态：**{meta.get('status') or 'open'}**　fidelity：{conf_fidelity(p)}",
        f"- 最后更新：{meta.get('updated') or '-'}　由 {meta.get('updated_by') or '-'}",
        "- 当前锁：" + (f"{lock['holder']}（至 {lock['expires']}）" if lock else "空闲"),
        f"- **下一步：{meta.get('next') or '未填'}**",
        f"- 对话轮数：{len(dlg)}", "",
        "## 蒸馏（digest.md）", "",
        (m_first_section(dbody, "做到哪") or "_未填_"), "",
        "## 开场上下文（context-init.md）", "",
        (m_first_section(ci_body, "原始 brief.md") or "_见 context-init.md_"), "",
    ]
    return "\n".join(parts)


def mission_index(p: Project):
    if _fs.exists(p.root / M_DIGEST):
        return write_text(p.root / "index.md", _session_index_v3(p))
    meta, sbody = m_state_meta(p)
    brief = read_text(p.root / M_BRIEF) if _fs.exists(p.root / M_BRIEF) else ""
    _, bbody, _ = parse_frontmatter(brief) if brief else ({}, "", False)
    ctx = read_text(p.root / M_CONTEXT) if _fs.exists(p.root / M_CONTEXT) else ""
    _, cbody, _ = parse_frontmatter(ctx) if ctx else ({}, "", False)
    title = str(p.conf.get("title") or p.slug)

    parts = [
        dump_frontmatter({
            "type": "index",
            "project": p.slug,
            "project_id": p.id,
            "title": title,
            "generated": True,
            "updated": now_iso(),
        }),
        f"# {title}",
        "",
        "> 工作项总览，自动生成。接手的人先读这一页，再按「必读」顺序读。",
        "",
        "## 一句话状态",
        "",
        f"- 状态：**{meta.get('status') or 'open'}**　第 {meta.get('step') or 0} 步"
        f"　mode：{conf_mode(p)}　fidelity：{conf_fidelity(p)}",
        f"- 最后更新：{meta.get('updated') or '-'}　由 {meta.get('updated_by') or '-'}",
        ("- 当前锁：" + (lambda lk: f"{lk['holder']}（至 {lk['expires']}）" if lk else "空闲")(read_m_lock(p))),
        f"- **下一步：{meta.get('next') or '未填'}**",
        "",
        "## 目标",
        "",
        (m_first_section(bbody, "目标") or "_未填_"),
        "",
        "## 验收标准",
        "",
        (m_first_section(bbody, "验收标准") or "_未填_"),
        "",
        "## 必读",
        "",
        (m_first_section(cbody, "必读") or "_未填_"),
        "",
        "## 当前进度",
        "",
        (m_first_section(sbody, "做到哪") or "_未填_"),
        "",
        "## 卡点",
        "",
        (m_first_section(sbody, "卡点") or "无"),
        "",
        "## 参与过的身份",
        "",
    ]

    rows = []
    logd = p.root / M_LOG
    if logd.exists():
        for f in sorted(logd.glob("*.md")):
            m, b, _ = parse_frontmatter(read_text(f))
            blocks = re.findall(r"(?m)^## (.+)$", b)
            rows.append([speaker_label(f.stem), str(len(blocks)),
                         blocks[-1].strip() if blocks else "-"])
    parts.append(md_table(["身份", "操作条数", "最后一条时间"], rows) if rows else "_还没有操作记录_")

    dlg = m_talk_entries(p)
    tf = p.root / M_TALK
    parts += ["", "## 对话", ""]
    if dlg:
        for e in dlg[-5:]:
            parts.append(f"**{e['ts']} {speaker_label(e['speaker'])}**")
            parts.append("")
            parts.append(e["body"])
            parts.append("")
    elif tf.exists():
        n = len(read_text(tf).splitlines())
        parts.append(f"记录在 [[{p.rel}/{M_TALK[:-3]}|talk.md]]，共 {n} 行。"
                     "本工作项的对话是纪要体，不按发言标题解析。")
        parts.append("")
    else:
        parts += ["_还没有对话记录_", ""]

    snaps = sorted(m_code_dir(p).glob("*.md")) if m_code_dir(p).exists() else []
    parts += ["## 代码快照", ""]
    if snaps:
        for s in snaps:
            m, _, _ = parse_frontmatter(read_text(s))
            parts.append(f"- [[{s.relative_to(VAULT).with_suffix('').as_posix()}"
                         f"|{Path(str(m.get('origin') or s.stem)).name}]]"
                         f"　`{m.get('origin')}`　{m.get('lines')} 行")
    else:
        parts.append("_还没有代码快照_")

    ids = [str(x) for x in (p.conf.get("links") or [])]
    if ids:
        parts += ["", "## 关联项目", ""]
        for pid in ids:
            other = project_by_id(pid)
            parts.append(f"- {('[[%s/index|%s]]' % (other.rel, other.short)) if other else '`' + pid + '`'}"
                         f"　{other.kind if other else '?'}")
    parts += ["", "## 怎么接手", "",
              "```",
              f"kb m state {p.short} --agent <你> --next \"第一步\"",
              f"kb m log   {p.short} --agent <你> -m \"做了什么\"",
              f"kb m snap  {p.short} <文件> --agent <你>",
              "```",
              ""]
    write_text(p.root / "index.md", "\n".join(parts))
    ok(f"重建 {p.rel}/index.md")


# ---------------------------------------------------------------- 提交审计

def _wbs_module():
    from . import wbs as _wbs
    return _wbs


def _wbs_project(name: str) -> "Project":
    p = resolve_project(name)
    if p.kind == "ip" or p.is_chat():
        die(f"{name} 不是项目，WBS 只能挂在项目下")
    return p


def require_owner(args, action):
    """管理命令（建人格 / 绑引擎 / 建 IP / 绑 IP）只对 owner.* 开放。"""
    me = str(getattr(args, "agent", "") or "")
    if not me.startswith(OWNER_PREFIXES) or not owner_allowed(me):
        die(f"{action}：只有 owner.* 主体可执行（当前 {me or '未提供 --agent'}）。"
            f" 这类操作改变身份与授权边界，必须留痕到 owner 名下。")
    return me


def _pm_allows(proj, persona: str, node: str | None = None) -> bool:
    f = _fs.resolve_read(proj.root / "wbs" / "permissions.md")
    if not f.exists():
        return False
    for line in read_text(f).splitlines():
        if not line.startswith("|") or "---" in line or "persona" in line:
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 2 or cells[0] != persona:
            continue
        scope = cells[1]
        if scope == "all" or (node and scope == node):
            return True
    return False


def require_wbs_write(proj, args, action: str = "写 WBS"):
    """WBS 写入门禁（2026-11-26 审计 P0-5）。

    之前 13 个子命令零校验：任何 `--agent` 都能改任意项目的树。
    现在：身份必须注册；owner 直通；带 --persona 走项目写权；
    不带 --persona 时，调用方必须出现在该项目的写槽位里。
    """
    me = str(getattr(args, "agent", "") or "")
    require_identity(me, action)
    if me.startswith(OWNER_PREFIXES):
        return
    ps = getattr(args, "persona", None)
    if ps:
        prec = load_persona_checked(ps, me, action)
        if _pm_allows(proj, ps, getattr(args, "ref", None)):
            return
        rel = f"projects/{proj.slug}/wbs/_tree.json"
        okp, why = _persona.check_persona_permission(
            prec, project_id=None, rel_path=rel, mode="write", ip_id=None)
        if not okp:
            die(f"{action}：不能改 {proj.slug} 的 WBS —— {why}")
        return
    slots = [str(x).split(":")[-1] for x in proj.slots()]
    if slots and me not in slots:
        die(f"{action}：{proj.slug} 的写槽位是 {', '.join(slots)}，"
            f"而你以 {me} 身份写入。\n"
            f"     请带 --persona <槽位> 说明你是其中哪一个，或让 owner 执行。")


def cmd_wbs_init(args):
    """建 wbs/_tree.json（幂等）。v5.5.0 只碰 projects/<p>/wbs/。"""
    w = _wbs_module()
    p = _wbs_project(args.project)
    require_wbs_write(p, args)
    f = w.tree_path(p.root)
    if f.exists() and not getattr(args, "force", False):
        info(f"{p.slug} 已有 WBS 树：{f.relative_to(VAULT).as_posix()}")
        if getattr(args, "json", False):
            emit_json(w.summary(w.recompute(w.load(p.root, p.slug))))
        return
    data = w.new_tree(p.slug)
    w.save(p.root, data, holder=str(args.agent))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "tree": f.relative_to(VAULT).as_posix(), "created": True})
        return
    ok(f"{p.slug} 的 WBS 树已建：{f.relative_to(VAULT).as_posix()}")


def cmd_wbs_add(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    require_wbs_write(p, args)
    try:
        with w.transaction(p.root, p.slug, str(args.agent)) as data:
            node = w.add_node(data, args.title, parent_ref=getattr(args, "parent", None),
                              weight=(1 if getattr(args, "weight", None) is None else args.weight),
                              self_weight=getattr(args, "self_weight", 0) or 0,
                              owner=getattr(args, "owner", None),
                              gate=getattr(args, "gate", None))
    except w.WbsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "node": node})
        return
    ok(f"已加入 [{node['wbs_code']}] {node['title']}（{node['id']}）")


def cmd_wbs_show(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    try:
        data = w.recompute(w.load(p.root, p.slug))
        node = w.resolve(data, args.ref)
    except w.WbsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "node": node})
        return
    print(f"\n[{node['wbs_code']}] {node['title']}　({node['id']})")
    print(f"  状态 {node.get('status')}　进度 {node.get('progress')}%　"
          f"层级 L{node.get('level')}　权重 {node.get('weight')}")
    if node.get("owner_persona"):
        print(f"  负责人 {node['owner_persona']}")
    if node.get("gate"):
        print(f"  门禁 {node['gate']}")


def cmd_wbs_list(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    try:
        data = w.recompute(w.load(p.root, p.slug))
    except w.WbsError as e:
        die(str(e))
    nodes = sorted(data["nodes"].values(), key=lambda n: [int(x) for x in str(n["wbs_code"]).split(".")])
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "summary": w.summary(data), "nodes": nodes})
        return
    s0 = w.summary(data)
    print(f"\n{p.slug}　{s0['nodes']} 个内箱　最深 L{s0['max_level']}　总进度 {s0['progress']}%")
    for n in nodes:
        pad = "  " * (int(n["level"]) - 1)
        print(f"  {str(n['wbs_code']):<10} {pad}{n['title'][:28]:<30} "
              f"{n.get('status'):<6} {n.get('progress'):>3}%  {n.get('owner_persona') or '-'}")


def cmd_wbs_doc(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    try:
        data = w.recompute(w.load(p.root, p.slug))
        node = w.resolve(data, args.ref)
        doc_info = w.read_doc(p.root, node)
    except w.WbsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, **{k: v for k, v in doc_info.items() if k != "body"},
                   "body": doc_info.get("body", "")})
        return
    if not doc_info.get("exists"):
        info(f"[{node['wbs_code']}] {node['title']} 还没有文档")
        return
    print(doc_info["body"].rstrip("\n"))


def cmd_wbs_doc_patch(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    require_wbs_write(p, args)
    content = str(args.content or "")
    if getattr(args, "content_file", None):
        f = Path(str(args.content_file))
        if not f.exists():
            die(f"找不到内容文件：{args.content_file}")
        content = _fs.read_text(f)
    try:
        with w.scoped_wbs_lock(p.slug, str(args.agent)):
            data = w.recompute(w.load(p.root, p.slug))
            node = w.resolve(data, args.ref)
            res = w.patch_doc(p.root, node, args.section, content, args.mode,
                              getattr(args, "expect", None), by=str(args.agent))
            refs = w.extract_box_refs(content)
            if refs:
                for ref in refs:
                    try:
                        if ":" in ref:
                            other, dst_ref = ref.split(":", 1)
                            troot = PROJECTS / other
                            if not (troot / PROJECT_CONF).exists():
                                continue
                            tdata = w.recompute(w.load(troot, other))
                            tnode = w.resolve(tdata, dst_ref)
                            w.add_cross_edge(data, node["id"], other, tnode["id"],
                                             tnode.get("wbs_code") or "", "REF",
                                             by=str(args.agent))
                        else:
                            w.add_edge(data, node["id"], ref, "REF", by=str(args.agent))
                    except w.WbsError:
                        continue
                w._write(p.root, data)
    except w.WbsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, **res})
        return
    ok(f"[{node['wbs_code']}] {res['section']} 已写入（rev {res['rev']}，{res['hash']}）")


def cmd_wbs_link(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    require_wbs_write(p, args)
    raw_dst = str(args.dst or "")
    other, dst_ref = ("", raw_dst)
    if ":" in raw_dst:
        other, dst_ref = raw_dst.split(":", 1)
    try:
        if other and other != p.slug:
            tp = _wbs_project(other)
            tdata = w.recompute(w.load(tp.root, tp.slug))
            tnode = w.resolve(tdata, dst_ref)
            ps = getattr(args, "persona", None)
            if ps:
                prec = load_persona_checked(ps, str(args.agent), "读 WBS")
                okp, why = _persona.check_persona_permission(
                    prec, project_id=None,
                    rel_path=f"projects/{tp.slug}/wbs/_tree.json", mode="read", ip_id=None)
                if not okp:
                    die(f"跨项目 WBS 引用：不能读 {tp.slug} 的 WBS —— {why}")
            with w.transaction(p.root, p.slug, str(args.agent)) as data:
                edge = w.add_cross_edge(
                    data, args.src, tp.slug, tnode["id"], tnode.get("wbs_code") or "",
                    args.type, getattr(args, "anchor", "") or "", by=str(args.agent))
            edge = {**edge, "to_project": tp.slug}
        else:
            with w.transaction(p.root, p.slug, str(args.agent)) as data:
                edge = w.add_edge(data, args.src, dst_ref, args.type,
                                  getattr(args, "anchor", "") or "", by=str(args.agent))
    except w.WbsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "edge": edge})
        return
    target = f"{edge.get('to_project')}:{edge['to']}" if edge.get("to_project") else edge["to"]
    ok(f"{edge['id']}　{edge['from']} →({edge['type']})→ {target}")


def cmd_wbs_unlink(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    require_wbs_write(p, args)
    try:
        with w.transaction(p.root, p.slug, str(args.agent)) as data:
            gone = w.del_edge(data, args.id)
    except w.WbsError as e:
        die(str(e))
    if not gone:
        die(f"没有这条边：{args.id}")
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "removed": args.id})
        return
    ok(f"已删除 {args.id}")


def cmd_wbs_refs(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    try:
        data = w.recompute(w.load(p.root, p.slug))
        info = w.edges_of(data, args.ref)
    except w.WbsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, **info})
        return
    n = info["node"]
    print(f"\n[{n['wbs_code']}] {n['title']}")
    print(f"  出边 {len(info['out'])}　入边 {len(info['in'])}")
    for e in info["out"]:
        tgt = data["nodes"].get(e["to"], {})
        if e.get("to_project"):
            try:
                tp = Project(e["to_project"], PROJECTS / e["to_project"])
                tgt = w.load(tp.root, tp.slug)["nodes"].get(e["to"], {})
            except Exception:
                tgt = {"wbs_code": e.get("to_code"), "title": f"(跨项目 {e.get('to_project')})"}
        prefix = f"{e['to_project']}:" if e.get("to_project") else ""
        print(f"   →({e['type']})  [{prefix}{tgt.get('wbs_code')}] {tgt.get('title')}")
    for e in info["in"]:
        src = data["nodes"].get(e["from"], {})
        print(f"   ←({e['type']})  [{src.get('wbs_code')}] {src.get('title')}")


def cmd_wbs_check(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    try:
        data = w.recompute(w.load(p.root, p.slug))
    except w.WbsError as e:
        die(str(e))
    problems = w.check(data)
    for e in data.get("edges", []):
        other = str(e.get("to_project") or "")
        if not other or other == p.slug:
            continue
        root = PROJECTS / other
        if not (root / PROJECT_CONF).exists():
            problems.append(f"跨项目边 {e.get('id')}：目标项目 {other} 不存在")
            continue
        try:
            tdata = w.load(root, other)
            if e.get("to") not in tdata["nodes"]:
                problems.append(f"跨项目边 {e.get('id')}：{other}:{e.get('to')} 不存在")
        except w.WbsError as exc:
            problems.append(f"跨项目边 {e.get('id')}：{exc}")
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "ok": not problems, "problems": problems,
                   "nodes": len(data["nodes"]), "edges": len(data.get("edges", []))})
        if problems:
            sys.exit(1)
        return
    if not problems:
        ok(f"{len(data['nodes'])} 个内箱、{len(data.get('edges', []))} 条引用边，无异常")
        return
    for x in problems:
        print(f"  x   {x}")
    sys.exit(1)


def cmd_wbs_set(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    require_wbs_write(p, args)
    owner = getattr(args, "owner", None)
    if owner:
        if not (VAULT / PERSONAS_DIR / f"{owner}.md").exists():
            die(f"负责人 {owner!r} 不是已登记的生命体")
    fields = {}
    for k in ("title", "status", "progress", "owner", "gate", "weight", "self_weight"):
        v = getattr(args, k, None)
        if v is not None:
            fields[k] = v
    if not fields:
        die("没有要改的字段（--status / --progress / --owner / --gate / --weight / --title）")
    try:
        with w.transaction(p.root, p.slug, str(args.agent)) as data:
            node = w.set_node(data, args.ref, **fields)
    except w.WbsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "node": node})
        return
    ok(f"[{node['wbs_code']}] {node['title']}　{node['status']}　{node['progress']}%")


def cmd_wbs_move(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    require_wbs_write(p, args)
    to_project = getattr(args, "to_project", None)
    if to_project:
        tp = _wbs_project(to_project)
        if str(p.conf.get("ip_id") or "") != str(tp.conf.get("ip_id") or ""):
            die("跨 IP 的 WBS 移动未授权：v7 只允许同一 IP 内跨项目移动")
        pm = getattr(args, "pm_directive", None)
        ipd = getattr(args, "ip_directive", None)
        if not pm or not ipd:
            die("跨项目 WBS 移动需要 --pm-directive 与 --ip-directive 双签")
        if str(pm) == str(ipd):
            die("PM 与 IP 指令书不能是同一份，双签必须独立")
        r1 = _require_directive_approved(p.slug, str(pm))
        r2 = _require_directive_approved(p.slug, str(ipd))
        for rec in (r1, r2):
            if str(rec.get("project") or "") != p.slug:
                die("指令书项目与源项目不一致")
            if "move" not in str(rec.get("scope") or "").lower() \
                    and "wbs" not in str(rec.get("scope") or "").lower():
                die("指令书 scope 必须包含 move 或 wbs")
        try:
            src = w.recompute(w.load(p.root, p.slug))
            dst = w.recompute(w.load(tp.root, tp.slug))
            node = w.resolve(src, args.ref)
            if any(n.get("parent_id") == node["id"] for n in src["nodes"].values()):
                die("v7 基线只支持跨项目移动叶子节点（无子节点）")
            if any(node["id"] in (e.get("from"), e.get("to")) for e in src.get("edges", [])):
                die("v7 基线只支持无引用边的节点跨项目移动")
            if node["id"] in dst["nodes"]:
                die("目标项目已有同 ID 节点")
            for other in all_projects():
                if other.slug in (p.slug, tp.slug):
                    continue
                try:
                    od = w.load(other.root, other.slug)
                except w.WbsError:
                    continue
                if any(e.get("to_project") == p.slug and e.get("to") == node["id"]
                       for e in od.get("edges", [])):
                    die(f"节点被 {other.slug} 跨项目引用，先解除引用再移动")
            require_wbs_write(tp, args, "跨项目 WBS 目标写入")
            tgt = w.resolve(dst, args.target) if getattr(args, "target", None) else None
            src_doc = _fs.resolve_read(w.doc_path(p.root, node["id"]))
            dst_doc = _fs.resolve_write(w.doc_path(tp.root, node["id"]))
            dst["nodes"][node["id"]] = node
            node["parent_id"] = tgt["id"] if tgt else None
            node["sort_order"] = len([n for n in dst["nodes"].values()
                                      if (n.get("parent_id") or None) == node["parent_id"]])
            del src["nodes"][node["id"]]
            w.recompute(dst)
            w.recompute(src)
            import contextlib
            with contextlib.ExitStack() as stack:
                for name in sorted({p.slug, tp.slug}):
                    stack.enter_context(w.scoped_wbs_lock(name, str(args.agent)))
                if src_doc.exists():
                    if dst_doc.exists():
                        die(f"目标节点文档已存在：{dst_doc}")
                    dst_doc.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(src_doc, dst_doc)
                w._write(tp.root, dst)
                w._write(p.root, src)
        except w.WbsError as e:
            die(str(e))
        if getattr(args, "json", False):
            emit_json({"from": p.slug, "to": tp.slug, "node": node})
            return
        ok(f"{node['title']} 跨项目移动：{p.slug} → {tp.slug}")
        return
    try:
        with w.transaction(p.root, p.slug, str(args.agent)) as data:
            node = w.move_node(data, args.ref, args.mode, getattr(args, "target", None))
    except w.WbsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "node": node})
        return
    ok(f"{node['title']} → [{node['wbs_code']}]（{args.mode}）")


@_generated_locked
def cmd_wbs_board(args):
    w = _wbs_module()
    p = _wbs_project(args.project)
    require_wbs_write(p, args)
    try:
        data = w.recompute(w.load(p.root, p.slug))
    except w.WbsError as e:
        die(str(e))
    md = w.board_md(data)
    target = p.root / w.DIR / w.BOARD
    write_text(target, md)
    target_real = _fs.resolve_write(target)
    if getattr(args, "commit", False):
        rel = target_real.relative_to(VAULT).as_posix()
        with commit_lock():
            git("add", "--", rel)
            msg = f"chore: 重建 {rel}\n\nAgent: {args.agent}\nOwnerScope: normal"
            r = git("commit", "-m", msg, "--", rel, check=False)
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            die(f"生成物提交失败：{(r.stderr or r.stdout).strip()}")
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "board": target_real.relative_to(VAULT).as_posix(),
                   "summary": w.summary(data)})
        return
    ok(f"已重建 {target_real.relative_to(VAULT).as_posix()}")


def cmd_view(args):
    """确定性人读视图（格式分层约定 §3 E3/E4）。

    同一份数据、任何人跑，输出必须一致：不含时间戳、不排序随机、不省略关键字段。
    唯一例外是 --json（原样返回数据，供程序用）。
    """
    kind = args.what
    if kind == "wbs":
        if not args.target:
            # 「可选项目」= 库中真正建过 WBS 树的项目（有 _tree.json），不是全部项目
            avail = []
            for node in discovery.projects():
                tp = node.path / "wbs" / "_tree.json"
                if not tp.exists():
                    continue
                try:
                    n = len(json.loads(_fs.read_text(tp)).get("nodes") or {})
                except (json.JSONDecodeError, OSError):
                    n = "?"
                avail.append((node.slug, n))
            if not avail:
                die("库中还没有任何项目建过 WBS 树；先跑 kb wbs init <project>")
            for slug, n in sorted(avail):
                print(f"  {slug:<28} {n} 个节点")
            die(f"view wbs 需要指定项目：kb view wbs <project>（上面是当前可选的 {len(avail)} 个）")
        proj = resolve_project(args.target)
        from . import wbs as _wbs
        try:
            data = _wbs.load(proj.root, proj.slug)
        except _wbs.WbsError as e:
            die(f"{proj.slug}：{e}")
        data = _wbs.recompute(data)
        nodes = data.get("nodes") or {}
        if getattr(args, "json", False):
            emit_json({"project": proj.slug, "tree": data, "summary": _wbs.summary(data)})
            return
        print(f"# WBS {proj.slug}　节点 {len(nodes)}　边 {len(data.get('edges') or [])}")
        print(f"# 数据：projects/{proj.slug}/wbs/_tree.json　视图：kb view wbs {proj.slug}")
        print()
        def walk(parent: str | None, depth: int):
            kids = [n for n in nodes.values() if (n.get("parent_id") or None) == parent]
            def _k(n):
                code = str(n.get("wbs_code") or "")
                parts = []
                for seg in code.replace("-", ".").split("."):
                    parts.append((0, int(seg)) if seg.isdigit() else (1, 0))
                return (parts, str(n.get("id") or ""))
            kids.sort(key=_k)
            for n in kids:
                ind = "  " * depth
                st = str(n.get("status") or "-")
                pg = n.get("self_progress")
                pg = "-" if pg is None else f"{pg}%"
                print(f"{ind}- [{n.get('wbs_code') or '?'}] {n.get('title') or '(无标题)'}"
                      f"　{st} {pg}　{n.get('id')}")
                walk(n.get("id"), depth + 1)
        walk(None, 0)
        return

    if kind == "sessions":
        rows = []
        for n in discovery.sessions():
            conf = Project(n.slug, n.path).conf
            rows.append({"slug": n.slug, "project": n.project or "-",
                         "persona": conf.get("persona_slug") or "-",
                         "creator": (conf.get("creator") or conf.get("persona_slug")
                                     or (read_project_id(n.path) or {}).get("creator") or "-")})
        if getattr(args, "json", False):
            emit_json({"count": len(rows), "sessions": rows})
            return
        print(f"# 会话 {len(rows)} 条")
        print("# 数据：sessions/*/_project.yaml + _id.json　复现：kb view sessions")
        print()
        ws = max([len(r["slug"]) for r in rows] + [12])
        wp = max([len(str(r["project"])) for r in rows] + [8])
        wg = max([len(str(r["persona"])) for r in rows] + [6])
        print(f"{'slug'.ljust(ws)}  {'项目'.ljust(wp)}  {'专员'.ljust(wg)}  创建者")
        for r in sorted(rows, key=lambda x: x["slug"]):
            print(f"{r['slug'].ljust(ws)}  {str(r['project']).ljust(wp)}  "
                  f"{str(r['persona']).ljust(wg)}  {r['creator']}")
        return

    if kind == "ip":
        from . import ip_project as _ip
        ips = _ip.list_ip_projects(VAULT)
        pick = [x for x in ips if not args.target or x["slug"] == args.target]
        if args.target and not pick:
            die(f"没有 IP 主项 {args.target!r}；现有：{', '.join(x['slug'] for x in ips) or '（无）'}")
        if getattr(args, "json", False):
            emit_json({"ips": pick})
            return
        for ip in pick:
            print(f"# IP {ip['slug']}　成员 {len(ip.get('projects') or [])}")
            print(f"# 数据：ip-projects/{ip['slug']}/_project.yaml　复现：kb view ip {ip['slug']}")
            print()
        return

    if kind == "mail":
        root = VAULT / "mail"
        if not root.exists():
            die("还没有 mail/ 目录（v7 才建，当前未迁移）")
        rows = []
        for acc in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith("_")):
            inbox = list((acc / "inbox").glob("*.mail.md")) if (acc / "inbox").exists() else []
            read = list((acc / "inbox" / "read").glob("*.mail.md")) if (acc / "inbox" / "read").exists() else []
            rows.append({"account": acc.name, "unread": len(inbox), "read": len(read)})
        if getattr(args, "json", False):
            emit_json({"accounts": rows})
            return
        print(f"# 邮箱 {len(rows)} 个　视图：kb view mail")
        for r in rows:
            print(f"  {r['account']:<34} 未读 {r['unread']:<3} 已读 {r['read']}")
        return

    die(f"不支持的视图类型 {kind!r}（可选 wbs / sessions / ip / mail）")


def cmd_list(args):
    """给 GUI/编排层的统一清单：IP、项目、专员、生命体、话题，一次拿全。"""
    ips = []
    for node in discovery.projects_ips():
        pj = Project(node.slug, node.path)
        pid = (read_project_id(node.path) or {}).get("id")
        ips.append({"slug": node.slug, "id": pid,
                    "title": pj.conf.get("title") or node.slug,
                    "projects": [str(x) for x in (pj.conf.get("projects") or [])]})
    projects = []
    for node in discovery.projects():
        pj = Project(node.slug, node.path)
        specs = list(pj.conf.get("session_refs") or [])   # 扁平库以 session_refs 为准
        projects.append({"slug": node.slug, "id": (read_project_id(node.path) or {}).get("id"),
                         "title": pj.conf.get("title") or node.slug,
                         "ip_slug": pj.conf.get("ip_slug"),
                         "specialists": sorted(specs),
                         "session_refs": sorted(specs),
                         "slots": [str(x) for x in (pj.conf.get("slots") or [])]})
    specialists = []
    for sess in discovery.sessions():
        jl = sess.path / DIALOGUE_JSONL
        recs, _e = _fs.read_jsonl(jl) if jl.exists() else ([], [])
        dg = sess.path / "digest.md"
        synced = 0
        status = ""
        if _fs.exists(dg):
            dm, _b, _s, _e2 = _fm.parse(_fs.read_text(dg))
            synced = int(dm.get("synced_upto_seq") or 0)
            status = str(dm.get("status") or "")
        sconf = Project(sess.slug, sess.path).conf
        specialists.append({"path": sess.rel, "project": sess.project, "slug": sess.slug,
                            "persona_slug": sconf.get("persona_slug"),
                            "creator": (sconf.get("creator")
                                        or sconf.get("persona_slug")
                                        or (read_project_id(sess.path) or {}).get("creator")),
                            "engine": sconf.get("engine"),
                            "turns": len(recs), "synced_upto": synced,
                            "status": status, "lag": max(0, len(recs) - synced)})
    personas = []
    for rec in _persona.list_personas(VAULT):
        meta = rec.meta
        personas.append({"slug": meta.get("slug"), "name": meta.get("name"),
                         "life_id": meta.get("life_id"), "engine": meta.get("current_engine"),
                         "status": meta.get("status"), "role": meta.get("world_role")})
    chats = []
    for label, base in (("ip", VAULT / "ip-projects"), ("project", PROJECTS),
                        ("topic", VAULT / "ai-chat")):
        if not base.exists():
            continue
        for d in sorted(base.glob("*/chat")) + sorted(base.glob("*/talk")):
            jl = d / "_dialog.jsonl"
            recs, _e = _fs.read_jsonl(jl) if jl.exists() else ([], [])
            wm = d / "_watermarks.json"
            wmeta = {}
            if wm.exists():
                try:
                    wmeta = json.loads(_fs.read_text(wm))
                except json.JSONDecodeError:
                    wmeta = {}
            chats.append({"scope": f"{label}:{d.parent.name}",
                          "path": d.relative_to(VAULT).as_posix(),
                          "turns": len(recs), "status": wmeta.get("status") or "active",
                          "max_turns": int(wmeta.get("max_turns") or 20),
                          "actors": sorted((wmeta.get("actors") or {}).keys())})

    sessions_view = [{"path": x["path"], "project": x["project"], "slug": x["slug"],
                      "persona_slug": x["persona_slug"], "creator": x.get("creator"),
                      "engine": x["engine"],
                      "turns": x["turns"], "synced_upto": x["synced_upto"],
                      "status": x["status"], "lag": x["lag"]} for x in specialists]
    data = {"ips": ips, "projects": projects,
            "sessions": sessions_view,          # v5.10 新键
            "specialists": specialists,         # 旧键，保留一版给 magiOS
            "personas": personas, "chats": chats,
            "counts": {"ips": len(ips), "projects": len(projects),
                       "sessions": len(sessions_view),
                       "specialists": len(specialists), "personas": len(personas),
                       "chats": len(chats)}}
    if getattr(args, "json", False):
        emit_json(data)
        return
    print(f"\nIP {len(ips)}　项目 {len(projects)}　专员 {len(specialists)}　"
          f"生命体 {len(personas)}　话题 {len(chats)}\n")
    for x in ips:
        print(f"  IP    {x['slug']:<18} {len(x['projects'])} 个项目")
    for x in projects:
        print(f"  项目  {x['slug']:<18} IP={x['ip_slug'] or '-'} 专员 {len(x['specialists'])}")
    if specialists:
        print()
        print(table(["专员", "项目", "轮数", "滞后"],
                    [[s2["slug"], s2["project"], str(s2["turns"]), str(s2["lag"])]
                     for s2 in specialists]))


def cmd_handover(args):
    """交接前自检：这次导入是否完整，下一个 AI 能不能直接接手"""
    good, warn, bad = [], [], []

    reg = load_identities()
    if reg:
        good.append(f"身份注册表 {len(reg)} 份")
    else:
        bad.append("没有 _identities/，任何 AI 都无法用注册身份发言")
    ie, iw = identity_problems()
    se, sw = slot_problems()
    bad += [f"注册表: {x}" for x in ie + se]
    warn += [f"身份: {x}" for x in iw + sw + identity_version_drift()]
    if (VAULT / PERSONAS_DIR).exists():
        pe, pw = _persona.problems(VAULT, {f.stem for f in IDENTITIES.glob("*.md")})
        bad += [f"生命体: {x}" for x in pe]
        warn += [f"生命体: {x}" for x in pw]
    if reg and not (ie or se):
        good.append("注册表校验通过")

    # v4/v4.1：水上滞后与矛盾同样阻断交接
    stale = []
    for jl in [x for r in session_roots() for x in r.rglob(DIALOGUE_JSONL)] \
            + list(CHAT_ROOT.rglob("_dialog.jsonl")):
        recs, _errs = _fs.read_jsonl(jl)
        if _errs:
            # G4 判据二：手交班必须与 doctor 一样看见坏行，否则交接会在坏档上通过
            bad.append(f"{jl.relative_to(VAULT).as_posix()}: "
                       f"{len(_errs)} 行无法解析（{str(_errs[0])[:50]}）")
        if not recs:
            continue
        summ = _fs.resolve_read(jl.parent / "digest.md")
        if not summ.exists():
            summ = _fs.resolve_read(jl.parent / "summary.md")
        if not summ.exists():
            continue
        smeta, _, _st, _ex = _fm.parse(_fs.read_text(summ))
        facts = _session.extract_auto_facts(recs)
        if facts["latest_seq"] > int(smeta.get("synced_upto_seq") or 0):
            stale.append(f"{summ.relative_to(VAULT).as_posix()}: 水上滞后（水下 {facts['latest_seq']} 轮）")
        if facts["has_open_errors"] and str(smeta.get("status") or "") in ("done", "archived"):
            stale.append(f"{summ.relative_to(VAULT).as_posix()}: 水下有错而水上标 done")
    from . import ip_project as _ip2
    stale += [f"IP 绑定: {x}" for x in _ip2.binding_problems(VAULT)]
    if stale:
        bad += stale
    else:
        good.append("水上/水下对齐，IP 绑定一致")

    projs = all_projects()
    lost = [pr.rel for pr in projs if not (pr.root / ID_FILE).exists()]
    if lost:
        bad += [f"{x}: 缺 _id.json" for x in lost]
    else:
        good.append(f"全部 {len(projs)} 个项目都有 _id.json")

    miss_arch = []
    for pr in projs:
        if pr.kind not in ("mission", "session", "specialist"):
            continue
        if exists(pr.root / "digest.md"):
            dlg = pr.root / DIALOGUE_JSONL
            if not dlg.exists():
                dlg = pr.root / "dialogue.md"
            miss = [x for x in ("digest.md", "context-init.md")
                    if not exists(pr.root / x)]
            if not exists(dlg):
                miss.append(DIALOGUE_JSONL)
            n = len(m_talk_entries(pr))
            if not n and exists(dlg) and dlg.suffix == ".md":
                from kb_core import session as _s
                n = len(_s.parse(dlg.read_text(encoding="utf-8")))
            if miss:
                miss_arch.append(f"{pr.slug}: 缺 {', '.join(miss)}")
            else:
                good.append(f"{pr.slug}: v3 会话，{n} 轮，三件齐全")
            continue

        tf = pr.root / M_TALK
        n = len(m_talk_entries(pr))
        if not n and exists(tf):
            n = sum(1 for ln in read_text(tf).split("\n") if ln.startswith("## "))
        missing = [x for x in ("env.md", "restore.md") if not exists(pr.root / x)]
        smeta, _ = m_state_meta(pr)
        if not n:
            miss_arch.append(f"{pr.slug}: 没有对话段")
        elif missing:
            miss_arch.append(f"{pr.slug}: 缺 {', '.join(missing)}")
        elif str(smeta.get("status")) != "done" and not smeta.get("next"):
            miss_arch.append(f"{pr.slug}: state 既无 done 也无 next")
        else:
            good.append(f"{pr.slug}: {n} 段，env/restore 齐全，状态明确")
    bad += miss_arch

    broken = []
    for pr in projs:
        ids = [str(x) for x in (pr.conf.get("links") or [])]
        pid = str((read_project_id(pr.root) or {}).get("id") or "")
        for oid in ids:
            other = project_by_id(oid)
            if not other:
                broken.append(f"{pr.short} → {oid[:8]}… 找不到")
                continue
            back = [str(x) for x in (other.conf.get("links") or [])]
            if pid not in back:
                broken.append(f"{pr.short} → {other.short} 未回指")
    if broken:
        bad += broken
    else:
        good.append("所有双向关联一致")

    st = git("status", "--porcelain", "-uall").stdout.splitlines()
    if st:
        warn.append(f"工作区有 {len(st)} 个未提交文件")
    else:
        good.append("工作区干净")

    ag = read_text(VAULT / "AGENTS.md") if (VAULT / "AGENTS.md").exists() else ""
    need = ["开场指令", "八条铁律", "目录", "会话怎么开", "kb context", "交接前自检"]
    miss = [x for x in need if x not in ag]
    if miss:
        bad.append(f"AGENTS 缺小节：{'、'.join(miss)}")
    else:
        good.append(f"AGENTS 关键小节齐全（{len(need)} 项）")

    if getattr(args, "json", False):
        emit_json({"verdict": "fail" if bad else "pass", "good": good,
                   "warn": warn, "bad": bad,
                   "counts": {"good": len(good), "warn": len(warn), "bad": len(bad)}},
                  ok=not bad)
        if bad:
            sys.exit(1)
        return

    for x in good:
        print(f"  ok  {x}")
    for x in warn:
        print(f"  !   {x}")
    for x in bad:
        print(f"  x   {x}")
    print(f"\n{len(good)} 合格 / {len(warn)} 提示 / {len(bad)} 不合格")
    print("\n另需人工跑两项：bash acceptance.sh（副本验收）、kb audit -n 20（提交归属）")
    if bad:
        sys.exit(1)


def cmd_identity_set_body(args):
    """只改身份证正文并递增 version；结构锁定字段一个字都不许动。"""
    ident = require_identity(args.agent, "更新身份证正文")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    if not me.startswith(OWNER_PREFIX):
        die(f"更新身份证正文只允许已登记 owner.* 执行，收到 {me!r}")
    rec = resolve_identity(args.name)
    if not rec:
        die(f"找不到身份：{args.name}")
    target = rec["path"].resolve()
    rel = target.relative_to(VAULT.resolve()).as_posix()
    if not rel.startswith("_identities/"):
        die(f"拒绝修改非身份证目录的文件：{rel}")
    if getattr(args, "body_file", None):
        bf = Path(str(args.body_file))
        if not bf.exists():
            die(f"找不到正文文件：{args.body_file}")
        new_body = bf.read_text(encoding="utf-8")
    elif getattr(args, "body", None) is not None:
        new_body = str(args.body)
    else:
        die("必须给 --body 或 --body-file")

    meta, _old, styles, extra = _fm.parse(_fs.read_text(target))
    before = {k: meta.get(k) for k in _registry.STRUCT_FIELDS}
    meta["version"] = int(meta.get("version") or 0) + 1
    meta["updated"] = now_iso()
    meta["updated_by"] = me
    clean = new_body.replace("\r\n", "\n").strip() + "\n"
    _fs.write_text(target, _fm.dump(meta, "\n" + clean, styles, extra))
    after = {k: (_fm.parse(_fs.read_text(target))[0]).get(k) for k in _registry.STRUCT_FIELDS}
    if before != after:
        die("结构字段被改动了，已拒绝（这是 bug，请报告）")

    committed = False
    if getattr(args, "commit", False) and has_git():
        with commit_lock():
            git("add", "--", rel)
            msg = f"chore(identity): 更新 {rel} 正文至 v{meta['version']}\n\nAgent: {me}\nOwnerScope: normal"
            r = git("commit", "-m", msg, "--", rel, check=False)
        if r.returncode != 0 and "nothing to commit" not in (r.stdout + r.stderr):
            die(f"提交身份证变更失败：{(r.stderr or r.stdout).strip()}")
        committed = True
    if getattr(args, "json", False):
        emit_json({"id": str(meta.get("id") or target.stem), "path": rel,
                   "version": meta["version"], "committed": committed})
        return
    ok(f"已更新 {rel} 正文（v{meta['version']}）" + ("，已提交" if committed else ""))


def cmd_audit(args):
    """逐笔检查提交归属：trailer 是否存在、路径是否越界。"""
    if not has_git():
        die("外部仓库不存在")
    n = args.limit or 20
    shas = git("log", f"-{n}", "--pretty=format:%H").stdout.split()
    bad, legacy, owners, okn, bypass = [], [], [], 0, []
    attested = []
    # 主人追认清单：因工具白名单缺口而只能走 git 的正当修复，由 owner 事后追认。
    # 追认不是"洗白"：每条必须写明授权来源、范围与代理执行人，且只对列出的 sha 生效。
    attested_map = {}
    att_file = VAULT / META_DIR / "owner-attestations.json"
    if att_file.exists():
        try:
            for item in json.loads(_fs.read_text(att_file)).get("attested", []):
                attested_map[str(item.get("sha", ""))[:7]] = item
        except json.JSONDecodeError:
            pass

    ts_file = VAULT / META_DIR / "audit-trailer-since.txt"
    if ts_file.exists():
        trailer_since = _fs.read_text(ts_file).strip()
    else:
        trailer_since = git("rev-parse", "HEAD", check=False).stdout.strip()
        _fs.write_text(ts_file, trailer_since + "\n")
        info("已记录 OwnerScope 约定的起点，之后的新提交才检查旁路")
    # K13 修复点：此前的「非 owner 无 OwnerScope」是工具缺陷造成的，不追溯。
    scope_file = VAULT / META_DIR / "audit-normal-scope-since.txt"
    if scope_file.exists():
        km = _fs.read_text(scope_file).strip()
        if km:
            # 取更晚的那个起点：K13 修复点之后的提交才检查旁路
            if git("merge-base", "--is-ancestor", trailer_since, km,
                   check=False).returncode == 0:
                trailer_since = km
    else:
        cur = git("rev-parse", "HEAD", check=False).stdout.strip()
        _fs.write_text(scope_file, cur + "\n")
        trailer_since = cur
        info("已记录 K13 修复起点：此前的旁路一律按历史豁免，不追溯")

    for sha in shas:
        subject = git("log", "-1", "--pretty=format:%s", sha, check=False).stdout.strip()
        body = git("log", "-1", "--pretty=format:%B", sha, check=False).stdout
        m = re.search(r"(?m)^Agent:\s*(\S+)\s*$", body)
        agent = m.group(1) if m else None
        subj_m = re.search(r"(?m)^Subject:\s*(\S+)\s*\(([0-9a-f-]{36})\)\s*$", body)
        if subj_m:
            try:
                _persona.load_persona(VAULT, subj_m.group(1))
            except Exception:
                bad.append((sha[:7], subject, f"(Subject {subj_m.group(1)} 不存在)", []))
                continue
        thinker_m = re.search(r"(?m)^Thinker:\s*(\S+)\s*$", body)
        if thinker_m and not thinker_m.group(1).startswith(OWNER_PREFIXES) and resolve_identity(thinker_m.group(1)) is None:
            bad.append((sha[:7], subject, f"(Thinker {thinker_m.group(1)} 未登记)", []))
            continue
        sess_m = re.search(r"(?m)^Session:\s*(\S+)\s*$", body)
        if sess_m and not (VAULT / "sessions" / sess_m.group(1)).exists():
            bad.append((sha[:7], subject, f"(Session {sess_m.group(1)} 不存在)", []))
            continue
        if sess_m and not (agent or "").startswith(OWNER_PREFIXES) and agent != "system.seal":
            sconf = VAULT / "sessions" / sess_m.group(1) / PROJECT_CONF
            if sconf.exists():
                smeta, _, _, _ = _fm.parse(read_text(sconf))
                subj = str(smeta.get("subject") or smeta.get("persona_slug") or "")
                if subj:
                    persona_m = re.search(
                        r"(?m)^Persona:\s*([a-z0-9][a-z0-9_-]*)\s*\(([0-9a-f-]{36})\)\s*$", body)
                    lid = str(smeta.get("life_id") or "")
                    if not agent or "@" not in agent:
                        bad.append((sha[:7], subject,
                                    f"(Session {sess_m.group(1)} 的 Agent 不是 model@agent)", []))
                        continue
                    if resolve_identity(agent) is None:
                        bad.append((sha[:7], subject, f"(Agent {agent} 未登记)", []))
                        continue
                    if (not persona_m or persona_m.group(1) != subj
                            or (lid and persona_m.group(2) != lid)
                            or not subj_m or subj_m.group(1) != subj
                            or (lid and subj_m.group(2) != lid)):
                        bad.append((sha[:7], subject,
                                    f"(Session {sess_m.group(1)} 的 Persona/Subject trailer 缺失或不匹配)",
                                    []))
                        continue
        stat = git("show", "--name-only", "--pretty=format:", sha, check=False).stdout
        paths = [x for x in stat.splitlines() if x.strip()]

        has_id_layer = bool(git("ls-tree", "--name-only", sha, "--", "_identities/",
                                check=False).stdout.strip())
        if not has_id_layer:
            legacy.append((sha[:7], subject, len(paths)))
            continue
        if not agent:
            if sha[:7] in attested_map:
                attested.append((sha[:7], agent, subject))
            else:
                bad.append((sha[:7], subject, "(无 trailer)", ["身份层之后仍无归属标记"]))
            continue
        # 旁路判定只对「约定生效之后」的提交有意义：早期提交没有 OwnerScope trailer 是正常的。
        # K13：kb 来源有两种痕迹——OwnerScope trailer，或生命体提交的 Persona trailer。
        # 只有两者都没有，且晚于约定起点，才算「没走 kb」。
        # 严格化：只有 `Persona: <slug> (<life_id>)` 才算 kb 写的；
        # 光有 `Persona: xxx` 是手写 git commit 也能凑出来的痕迹。
        kb_sourced = ("OwnerScope:" in body) or bool(
            re.search(r"(?m)^Persona: *[a-z0-9][a-z0-9_-]* *\([0-9a-f-]{36}\)\s*$", body))
        if not kb_sourced and trailer_since and \
                git("merge-base", "--is-ancestor", sha, trailer_since,
                    check=False).returncode != 0:
            if sha[:7] in attested_map:
                attested.append((sha[:7], agent, subject))
            else:
                bypass.append((sha[:7], agent, subject, len(paths)))
            continue
        if agent.startswith(OWNER_PREFIX):
            base = audit_baseline()
            if base and git("merge-base", "--is-ancestor", sha, base,
                            check=False).returncode == 0:
                legacy.append((sha[:7], subject, len(paths)))
                continue
            allow_foreign = "OwnerScope: foreign" in body
            viol = owner_scope_violation(paths, allow_foreign)
            if viol:
                if sha[:7] in attested_map:
                    attested.append((sha[:7], agent, subject))
                else:
                    bad.append((sha[:7], subject, agent, viol))
            elif allow_foreign:
                owners.append((sha[:7], agent + "（改他人记录）", subject, paths))
            else:
                owners.append((sha[:7], agent, subject, paths))
            continue
        if agent == "system.seal":
            # 这一类提交只由 seal_commit 产生（它直接调 git，不经过 cmd_commit 的门禁）。
            # 门禁那边对 system.* 一律拒绝，两边不是「两套权限」，而是「一个入口 + 一条旁路」。
            birth = ("dialogue.md", DIALOGUE_JSONL, "digest.md", "context-init.md",
                     "env.md", "restore.md", "index.md", "links.md")
            chat_birth = ("_dialog.md", "_dialog.jsonl", "_watermarks.json", "summary.md", "index.md")
            out_of_scope = [x for x in paths
                            if not (x.endswith(ID_FILE) or x.endswith(PROJECT_CONF)
                                    or (x.startswith("sessions/")
                                        and _names.strip_prefix(Path(x).name) in birth)
                                    or (x.startswith("ai-chat/")
                                        and _names.strip_prefix(Path(x).name) in chat_birth)
                                    or _names.SUBJECT_MEMORY_RE.match(x)
                                    or re.match(r"^mail/(?!_)[^/]+/(?:inbox|sent)/[^/]+\.mail\.md$", x))]
            if out_of_scope:
                if sha[:7] in attested_map:
                    attested.append((sha[:7], agent, subject))
                else:
                    bad.append((sha[:7], subject, agent, out_of_scope))
            else:
                okn += 1
            continue

        ident = resolve_identity(agent)
        if not ident:
            bad.append((sha[:7], subject, agent, ["身份未注册"]))
            continue
        out_of_scope = [x for x in paths if not _git_ops.allowed(
            x, agent, [], None, is_owner=agent.startswith(OWNER_PREFIXES))]
        # K8：带 Persona: trailer 的提交，按生命体权限再判一次——
        # 生命体写自己的档案/授权范围内文件是合法路径，不该被算成越界。
        pm = re.search(r"(?m)^Persona: *([a-z0-9][a-z0-9_-]*)", body)
        if out_of_scope and pm:
            slug = pm.group(1)
            try:
                prec = _persona.load_persona(VAULT, slug)
            except FileNotFoundError:
                prec = None
            if prec:
                still = []
                for x in out_of_scope:
                    if x in _persona.own_paths(prec):
                        continue          # 自己的档案：与 cmd_commit 同一条例外
                    pid = iid = None
                    mp = re.match(r"^projects/([^/]+)/", x)
                    if mp:
                        pid = (read_project_id(VAULT / "projects" / mp.group(1)) or {}).get("id")
                    mi = re.match(r"^ip-projects/([^/]+)/", x)
                    if mi:
                        iid = (read_project_id(VAULT / "ip-projects" / mi.group(1)) or {}).get("id")
                    okp, _why = _persona.check_persona_permission(
                        prec, project_id=pid, rel_path=x, mode="write", ip_id=iid)
                    if not okp:
                        still.append(x)
                out_of_scope = still
        if out_of_scope:
            if sha[:7] in attested_map:
                attested.append((sha[:7], agent, subject))
            else:
                bad.append((sha[:7], subject, agent, out_of_scope))
        else:
            okn += 1

    if getattr(args, "json", False):
        emit_json({"verdict": "fail" if bad else "pass", "window": n, "bypass": len(bypass),
                   "counts": {"compliant": okn, "legacy": len(legacy),
                              "owner": len(owners), "attested": len(attested),
                              "violation": len(bad)},
                   "violations": [{"sha": s2, "agent": a2, "subject": u2, "paths": p2}
                                  for s2, u2, a2, p2 in bad],
                   "owners": [{"sha": s2, "agent": a2, "files": len(p2), "subject": u2}
                              for s2, a2, u2, p2 in owners]},
                  ok=not bad)
        if bad:
            sys.exit(1)
        return

    print(f"\n审计最近 {n} 笔提交")
    print(f"  合规                {okn}")
    print(f"  legacy（规则之前）    {len(legacy)}")
    print(f"  owner 级（人工授权）  {len(owners)}")
    print(f"  旁路提交（未经 kb）   {len(bypass)}")
    print(f"  主人追认            {len(attested)}")
    print(f"  归属不明/越界        {len(bad)}")

    if owners:
        print("\nowner 级（不受白名单约束，需人工确认范围合理）")
        for sha, agent, sub, paths in owners:
            print(f"  {sha}  {agent}  {len(paths)} 个文件  {sub[:36]}")

    if bypass:
        print("\n旁路提交（没走 kb commit，护栏与格式闸门未生效；只报告，需人工确认）")
        for sha, ag, sub, cnt in bypass:
            print(f"  {sha}  agent={ag}  {cnt} 个文件  {sub[:44]}")
    if legacy:
        print("\nlegacy（规则生效之前，只报告，不作失败）")
        for sha, sub, cnt in legacy:
            print(f"  {sha}  {cnt:3d} 个文件  {sub[:46]}")
    if bad:
        print("\n归属不明或越界（应失败）")
        for sha, sub, agent, paths in bad:
            print(f"  {sha}  agent={agent}  {sub[:40]}")
            for p_ in paths[:5]:
                print(f"       - {p_}")
    print()
    if bad or bypass:
        sys.exit(1)


# ---------------------------------------------------------------- 身份命令

def slot_problems():
    """槽位与身份的交叉校验：孤儿槽位、多个 active 重复认领"""
    errs, warns = [], []
    claims = {}
    # 认领来源有两处：引擎身份（_identities.slots）与生命体（_personas.write_slots）。
    # 只看前者会把「生命体已授权、身份未登记」误报成孤儿，并逼人绕开 kb 去改身份文件。
    persona_slots = set()
    for _pr in _persona.list_personas(VAULT):
        for _ws in (_pr.meta.get("write_slots") or []):
            persona_slots.add(str(_ws).split(":")[-1])
    for iid, rec in load_identities().items():
        status = str(rec["meta"].get("status") or "active")
        for slot in identity_slots(rec):
            claims.setdefault(slot, []).append((iid, status))
    for pr in all_projects():
        if pr.is_chat():
            continue
        for slot in pr.slots():
            got = claims.get(slot, [])
            act = [i for i, st in got if st == "active"]
            if not got and slot not in persona_slots:
                warns.append(f"{pr.short}: 槽位 {slot} 没有任何身份或生命体认领（孤儿槽位）")
            elif len(act) > 1:
                errs.append(f"槽位 {slot} 被多个 active 身份同时认领：{', '.join(act)}")
    return errs, warns


def cmd_identity_list(args):
    reg = load_identities()
    if not reg:
        info("_identities/ 为空或不存在")
        return
    rows = []
    for iid, rec in sorted(reg.items()):
        m = rec["meta"]
        legacy = m.get("legacy_names") or []
        if isinstance(legacy, str):
            legacy = [legacy]
        rows.append([
            iid,
            str(m.get("kind") or "ai"),
            str(m.get("status") or "active"),
            "、".join(identity_slots(rec)) or "-",
            "、".join(str(x) for x in legacy) or "-",
        ])
    print(table(["id", "kind", "status", "slots", "legacy_names"], rows))
    print(f"\n共 {len(rows)} 份；目录 {IDENTITIES.relative_to(VAULT).as_posix()}/")


def cmd_identity_show(args):
    rec = resolve_identity(args.name)
    if not rec:
        die(f"未注册：{args.name}")
    m = rec["meta"]
    print(rec["path"].relative_to(VAULT).as_posix())
    print("-" * 40)
    for k in ["id", "kind", "harness", "model", "model_display", "display",
              "owner", "version", "status", "created", "slots",
              "legacy_names", "reserved_speakers", "supersedes"]:
        if k in m:
            print(f"{k:20} {fmt_value(m[k])}")
    print("-" * 40)
    print(rec["body"].strip())


def cmd_identity_template(args):
    """只打印骨架，不落盘——身份证必须由主人写"""
    iid = expected_id(args.harness, args.model)
    slots = args.slots or []
    legacy = args.legacy or []
    meta = {
        "type": "identity", "kind": "ai", "id": iid,
        "harness": args.harness, "model": args.model,
        "model_display": args.display or args.model,
        "display": f"{args.display or args.model} @ {args.harness}",
        "owner": "主人", "version": 1, "status": "active",
        "created": now_iso(), "slots": slots,
        "legacy_names": legacy, "supersedes": [],
    }
    print(f"# 保存到 _identities/{iid}.md")
    print(compose(meta, f"""
# {meta['display']}

> 本文件不提供身份认证，仅用于去重与可追溯。工具能验证的只有「这个名字登记过」，
> 验不了「你是不是它」。冒充无法被拦截，这一层写在边界里，不当成机制。

## 人格预设

（主人写）

## 说话风格

（主人写）

## 边界

（主人写）
"""))


def cmd_identity_verify(args):
    errs, warns = identity_problems()
    e2, w2 = slot_problems()
    errs += e2
    warns += w2
    for e in errs:
        print(f"  x {e}")
    for w in warns:
        print(f"  ! {w}")
    if not errs:
        ok(f"注册表校验通过（{len(warns)} 条提示）")
    else:
        sys.exit(1)


def cmd_identity_lineage(args):
    reg = load_identities()
    if not reg:
        info("没有注册表")
        return
    if args.name:
        rec = resolve_identity(args.name)
        if not rec:
            die(f"未注册：{args.name}")
        chain, cur = [], rec
        while cur:
            chain.append(str(cur["meta"].get("id")))
            sup = cur["meta"].get("supersedes") or []
            if isinstance(sup, str):
                sup = [sup]
            cur = resolve_identity(sup[0]) if sup else None
        print(" → ".join(chain))
        return
    rows = []
    for iid, rec in sorted(reg.items()):
        sup = rec["meta"].get("supersedes") or []
        if isinstance(sup, str):
            sup = [sup]
        if sup:
            rows.append([iid, "、".join(str(x) for x in sup)])
    print(table(["新身份", "supersedes（旧）"], rows) if rows else "（没有交接记录）")


def cmd_identity_scan(args):
    """全库署名扫描：找出所有以短名出现的归属位置"""
    reg = load_identities()
    alias = identity_aliases(reg)
    buckets = {}

    def note(where, name):
        name = str(name or "").strip()
        if not name:
            return
        key = "已注册" if name in alias else "未注册"
        buckets.setdefault((where, key), set()).add(name)

    for pr in all_projects():
        if pr.is_chat():
            for e in chat_entries(pr, sort=False):
                note(f"对话发言 {pr.short}", e["speaker"])
            d = pr.root / CHAT_DIR
            if d.exists():
                for f in d.glob("*.md"):
                    if f.stem != Path(CHAT_DIALOG).stem:
                        note(f"talk 文件名 {pr.short}", f.stem)
        else:
            for f in pr.fragments():
                note(f"分片 agent {pr.short}", f.meta.get("agent"))
            for o in pr.outputs():
                c = o["meta"].get("contributors") or []
                if isinstance(c, str):
                    c = [c]
                for x in c:
                    note(f"里程碑 contributors {pr.short}", x)

    if CLAIMS.exists():
        for c in CLAIMS.glob("*.json"):
            try:
                note("租约 agent", json.loads(read_text(c)).get("agent"))
            except Exception:
                pass

    if not buckets:
        info("没有找到任何署名")
        return
    for (where, key), names in sorted(buckets.items()):
        print(f"\n{where} [{key}]")
        for n in sorted(names):
            print(f"  - {n}")
    total = sum(len(v) for v in buckets.values())
    print(f"\n合计 {total} 处署名")


# ---------------------------------------------------------------- 入口



# ---------------------------------------------------------------- v4 命令

def emit_json(data, ok=True, error=None):
    """magiOS 消费的统一信封：{schema_ver, ok, data, error}。"""
    import json as _json
    print(_json.dumps({"schema_ver": JSON_CONTRACT_VERSION, "ok": bool(ok),
                       "data": data, "error": error}, ensure_ascii=False))


def cmd_info(args):
    """能力探针：版本、schema、库根、生命体与身份数。"""
    ids = [f.stem for f in IDENTITIES.glob("*.md")] if IDENTITIES.exists() else []
    ps = _persona.list_personas(VAULT) if ((VAULT / PERSONAS_DIR).exists() or (VAULT / SUBJECTS_DIR).exists()) else []
    data = {
        "capabilities": {
            "schemas_supported": [VAULT_SCHEMA_VERSION, "4.1"],
            "json_contract": JSON_CONTRACT_VERSION,
            "features": ["prototype", "persona", "ip-layer", "scoped-chat",
                         "json-envelope", "error-kind", "atomic-switch", "diff-gate",
                         "scoped-chat-lock", "structured-turn-meta",
                         "chat-pagination", "scoped-context", "identity-set-body", "write-domain-inherit", "wbs-tree", "wbs-move", "wbs-progress", "wbs-edges", "session-backup-readonly", "wbs-doc-section-lock", "flat-sessions-write", "session-refs-cli", "session-cli-complete", "unique-names", "mail", "advisor"],
        },
        "kb_version": KB_VERSION,
        "vault_schema_version": VAULT_SCHEMA_VERSION,
        "vault_root": str(VAULT),
        "personas_count": len(ps),
        "identities_count": len(ids),
        "turn_types": list(VALID_TURN_TYPES),
    }
    if getattr(args, "json", False):
        emit_json(data)
        return
    rows = [[k, str(v)] for k, v in data.items()]
    print(table(["项", "值"], rows))


def cmd_persona_create(args):
    require_owner(args, "建人格")
    ident = require_identity(args.agent, "创建生命体")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    projects, slots = [], []
    if args.project:
        proj = resolve_project(args.project)
        rec = read_project_id(proj.root) or {}
        if not rec.get("id"):
            die(f"{proj.rel} 缺 _id.json，先 kb id {proj.slug} --create")
        projects.append(rec["id"])
        slot = args.slot or args.slug
        slots.append(f"{proj.slug}:{slot}")
    try:
        rec = _persona.create_persona(
            VAULT, slug=args.slug, name=args.name or args.slug, engine=args.engine or me,
            world_role=args.role or "staff", allowed_projects=projects,
            write_slots=slots, creator=me)
    except (ValueError, FileExistsError) as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"slug": rec.slug, "name": rec.name, "life_id": rec.life_id,
                   "engine": rec.engine, "path": rec.path.relative_to(VAULT).as_posix()})
        return
    ok(f"已建生命体 {rec.slug}（life_id {rec.life_id[:8]}，engine {rec.engine}）")
    print(f"     {rec.path.relative_to(VAULT).as_posix()}")


def _stamp_entity_digest(rec, meta: dict) -> None:
    if SUBJECTS_DIR in rec.path.parts:
        meta.pop("persona_digest", None)
        meta["subject_digest"] = _persona.compute_subject_digest(meta)
    else:
        meta["persona_digest"] = _persona.compute_persona_digest(meta)


def cmd_persona_grant(args):
    """主人扩权：给生命体加 IP / 项目 / 槽位 / 换引擎，version+1。"""
    ident = require_identity(args.agent, "扩权")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    if not me.startswith(OWNER_PREFIXES):
        die("扩权只能由 owner.* 执行")
    try:
        rec = _persona.load_persona(VAULT, args.slug)
    except FileNotFoundError:
        die(f"找不到生命体 {args.slug}")
    meta = dict(rec.meta)
    if SUBJECTS_DIR in rec.path.parts and getattr(args, "engine", None):
        die("v8 主体身份不再绑定思维模型；请删除 --engine，改用会话 thinking_model")
    changed = []
    if args.ip:
        ip_root = VAULT / "ip-projects" / args.ip
        if not (ip_root / PROJECT_CONF).exists():
            die(f"没有这个 IP 主项：{args.ip}")
        iid = (read_project_id(ip_root) or {}).get("id")
        if not iid:
            die(f"ip-projects/{args.ip} 缺 _id.json")
        ips = [str(x) for x in (meta.get("allowed_ips") or [])]
        if iid not in ips:
            ips.append(iid)
            meta["allowed_ips"] = ips
            changed.append(f"+ip:{args.ip}")
    if args.project:
        proj_root = PROJECTS / args.project
        if not (proj_root / PROJECT_CONF).exists():
            die(f"没有这个项目：{args.project}")
        pid = (read_project_id(proj_root) or {}).get("id")
        if not pid:
            die(f"projects/{args.project} 缺 _id.json")
        projs = [str(x) for x in (meta.get("allowed_projects") or [])]
        if pid not in projs:
            projs.append(pid)
            meta["allowed_projects"] = projs
            changed.append(f"+project:{args.project}")
    if args.slot:
        slots = [str(x) for x in (meta.get("write_slots") or [])]
        if args.slot not in slots:
            slots.append(args.slot)
            meta["write_slots"] = slots
            changed.append(f"+slot:{args.slot}")
    if not changed:
        info("没有新增权限（都已经有了）")
        return
    meta["updated"] = _session.now_ts()
    meta["version"] = int(meta.get("version") or 0) + 1
    # 扩权改的是不可变字段（write_slots / allowed_* / current_engine），
    # 必须重算 digest，否则下一次 doctor 立刻报 persona_digest 不匹配
    _stamp_entity_digest(rec, meta)
    _fs.write_text(rec.path, _fm.dump(meta, rec.body))
    if getattr(args, "json", False):
        emit_json({"slug": rec.slug, "granted": changed, "version": meta["version"]})
        return
    ok(f"{rec.slug} 已扩权：{', '.join(changed)}（version {meta['version']}）")


def cmd_persona_mail(args):
    """主人设置邮件权：默认 enabled；--disable/--enable 必须 owner 执行。"""
    require_owner(args, "设置邮件权")
    ident = require_identity(args.agent, "设置邮件权")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    try:
        rec = _persona.load_persona(VAULT, args.slug)
    except FileNotFoundError:
        die(f"找不到生命体 {args.slug}")
    target = "enabled" if args.enable else "disabled"
    meta = dict(rec.meta)
    if str(meta.get("mail") or "enabled") == target:
        info(f"{rec.slug} 邮件权已是 {target}，无需修改")
        return
    meta["mail"] = target
    meta["updated"] = now_iso()
    meta["version"] = int(meta.get("version") or 0) + 1
    _stamp_entity_digest(rec, meta)
    _fs.write_text(rec.path, _fm.dump(meta, rec.body))
    rel = rec.path.relative_to(VAULT).as_posix()
    if getattr(args, "json", False):
        emit_json({"slug": rec.slug, "mail": target,
                   "version": meta["version"], "path": rel})
        return
    ok(f"{rec.slug} 邮件权已设为 {target}（version {meta['version']}）")
    info(f"下一步：kb commit -m \"设置邮件权 {rec.slug}={target}\" --agent {me} --path {rel}")


def cmd_persona_list(args):
    recs = _persona.list_personas(VAULT) if ((VAULT / PERSONAS_DIR).exists() or (VAULT / SUBJECTS_DIR).exists()) else []
    if args.status:
        recs = [r for r in recs if r.status == args.status]
    data = [{"life_id": r.life_id, "slug": r.slug, "name": r.name,
             "world_role": str(r.meta.get("world_role")), "current_engine": r.engine,
             "status": r.status} for r in recs]
    if getattr(args, "json", False):
        emit_json(data)
        return
    if not data:
        info("还没有生命体档案（kb persona create <slug>）")
        return
    print(table(["slug", "名字", "角色", "引擎", "状态", "life_id"],
                [[d["slug"], d["name"], d["world_role"], d["current_engine"],
                  d["status"], d["life_id"][:8]] for d in data]))


def cmd_persona_show(args):
    try:
        rec = _persona.load_persona(VAULT, args.slug)
    except FileNotFoundError as e:
        die(str(e))
    sections = [ln[3:].strip() for ln in rec.body.split("\n") if ln.startswith("## ")]
    if getattr(args, "json", False):
        emit_json({"frontmatter": rec.meta, "persona_body_sections": sections,
                   "body": rec.body})
        return
    print(compose(rec.meta, rec.body))


def cmd_persona_bind_engine(args):
    require_owner(args, "绑引擎")
    ident = require_identity(args.agent, "更换引擎")
    me = str(ident["meta"].get("id")) if ident else str(args.agent).strip()
    try:
        rec = _persona.load_persona(VAULT, args.slug)
    except FileNotFoundError as e:
        die(str(e))
    if SUBJECTS_DIR in rec.path.parts:
        die("v8 主体身份不再绑定思维模型；请为会话选择 thinking_model，而不是改 SI")
    engine_ref = str(args.engine)
    if engine_ref != "_unbound":
        # v5：允许传旧写法（example-agent.glm-5-3），解析成现行 id 再落库
        hit = resolve_identity(engine_ref)
        if hit is None:
            die(f"引擎身份 {engine_ref} 不在 _identities/")
        engine_ref = str(hit["meta"].get("id") or engine_ref)
    args.engine = engine_ref
    if args.engine != "_unbound" and not (IDENTITIES / f"{args.engine}.md").exists():
        die(f"引擎身份 {args.engine} 不在 _identities/")
    rec = _persona.update_engine(rec, args.engine, me)
    if getattr(args, "json", False):
        emit_json({"slug": rec.slug, "engine": rec.engine,
                   "version": rec.meta.get("version")})
        return
    ok(f"{rec.slug} 的引擎改为 {args.engine}（version {rec.meta.get('version')}）")


def cmd_s_ref(args):
    """维护 projects/<p>/_project.yaml 的 session_refs（项目 → 会话 的反向指针）。

    写入必须走 frontmatter：追加到闭合 `---` 之后会变成正文，解析不到（2026-11-23 实测）。
    """
    proj = resolve_project(args.project)
    if proj.is_chat() or proj.kind == "ip":
        die("session_refs 只挂项目，不挂 IP 或话题")
    target = None
    for cand in (VAULT / "sessions" / args.session,):
        if (cand / PROJECT_CONF).exists():
            target = cand
            break
    if target is None:
        die(f"找不到会话 {args.session}（应在 sessions/<slug>）")

    # 写权：项目级 session_refs 由项目写权持有者维护（008 §8 向下继承），
    # 带 --persona 时必须能证明对该项目有写权。
    _ps = getattr(args, "persona", None)
    if _ps:
        try:
            _prec = load_persona_checked(_ps, getattr(args, "agent", ""))
        except FileNotFoundError:
            die(f"找不到生命体 {_ps!r}")
        _pid = (read_project_id(proj.root) or {}).get("id")
        _okp, _why = _persona.check_persona_permission(
            _prec, project_id=_pid,
            rel_path=f"projects/{proj.slug}/_project.yaml", mode="write", ip_id=None)
        if not _okp:
            die(f"不能改 {proj.slug} 的 session_refs：{_why}")

    conf = proj.root / PROJECT_CONF
    meta, body, styles, extra = _fm.parse(_fs.read_text(conf))
    refs = list(meta.get("session_refs") or [])
    if getattr(args, "unlink", False):
        refs = [x for x in refs if x != target.name]
    else:
        if target.name not in refs:
            refs.append(target.name)
    refs = sorted(set(refs))
    if refs:
        meta["session_refs"] = refs
    else:
        meta.pop("session_refs", None)
    _fs.write_text(conf, _fm.dump(meta, body, styles, extra))
    if getattr(args, "json", False):
        emit_json({"project": proj.slug, "session": target.name,
                   "action": "unlink" if getattr(args, "unlink", False) else "link",
                   "session_refs": refs})
        return
    ok(f"{proj.slug} → {target.name}（现共 {len(refs)} 条 session_refs）")


def cmd_m_sync_summary(args):
    if getattr(args, "persona", None):
        load_persona_checked(args.persona, getattr(args, "agent", ""), "写入")
    """把 dialogue.jsonl 的确定性事实写进 digest.md 的锚点与受保护区块。"""
    p = resolve_project(args.project)
    if p.kind not in ("mission", "session", "specialist"):
        die(f"{args.project} 不是工作项")
    require_session_write(p, getattr(args, "persona", None), getattr(args, "agent", ""))
    jl = p.root / DIALOGUE_JSONL
    if not jl.exists():
        die(f"{p.short} 还没有 dialogue.jsonl（v4 会话在首轮发言时创建）")
    digest = _fs.resolve_read(p.root / M_DIGEST)
    if not digest.exists():
        die(f"{p.short} 缺 digest.md")
    try:
        facts = _session.sync_summary_anchors(
            digest, jl, args.upto_seq, derived_from=jl.relative_to(VAULT).as_posix())
    except ValueError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"session": p.rel, **facts})
        return
    ok(f"{p.short} 摘要已同步到第 {facts['latest_seq']} 轮"
       f"（参与 {len(facts['participants'])}，未决点名 {len(facts['unresolved_needs'])}）")
    index_project(p)


# ---------------------------------------------------------------- v4.1：IP 主项

def cmd_ip_init(args):
    require_owner(args, "建 IP")
    ident = require_identity(args.agent or "owner.migration", "建 IP 主项")
    me = str(ident["meta"].get("id")) if ident else str(args.agent or "owner.migration")
    from . import ip_project as _ip
    try:
        root = _ip.init_ip_project(VAULT, args.slug, title=args.title or args.slug, creator=me)
    except FileExistsError as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json({"slug": args.slug, "path": root.relative_to(VAULT).as_posix()})
        return
    ok(f"已建 IP 主项 {args.slug}")
    print(f"     {root.relative_to(VAULT).as_posix()}")


def cmd_ip_bind(args):
    require_owner(args, "绑 IP")
    from . import ip_project as _ip
    try:
        r = _ip.bind_project_to_ip(VAULT, args.project, args.ip)
    except (FileNotFoundError, ValueError) as e:
        die(str(e))
    if getattr(args, "json", False):
        emit_json(r)
        return
    ok(f"{args.project} ↔ {args.ip} 已双向绑定")


def cmd_ip_list(args):
    from . import ip_project as _ip
    ips = _ip.list_ip_projects(VAULT)
    if getattr(args, "json", False):
        emit_json(ips)
        return
    if not ips:
        info("还没有 IP 主项（kb ip init <slug>）")
        return
    print(table(["slug", "标题", "项目数", "ip_id"],
                [[i["slug"], i["title"], len(i["projects"]), i["ip_id"][:8]] for i in ips]))


def _ip_project_trees(ip_slug: str):
    """返回 (ip_root, [(project, tree)])；只读各项目 _tree.json。"""
    from . import wbs as _wbs
    ip_root = VAULT / "ip-projects" / ip_slug
    if not (ip_root / PROJECT_CONF).exists():
        die(f"找不到 IP 主项：{ip_slug}")
    meta, _, _, _ = _fm.parse(read_text(ip_root / PROJECT_CONF))
    out = []
    for pid in [str(x) for x in (meta.get("projects") or [])]:
        pr = project_by_id(pid)
        if not pr:
            continue
        try:
            tree = _wbs.recompute(_wbs.load(pr.root, pr.slug))
        except _wbs.WbsError:
            tree = None
        out.append((pr, tree))
    return ip_root, out


def cmd_ip_wbs(args):
    from . import wbs as _wbs
    ip_root, trees = _ip_project_trees(args.ip)
    nodes = []
    edges = []
    for pr, tree in trees:
        if not tree:
            continue
        for n in tree["nodes"].values():
            nodes.append({"project": pr.slug, **n})
        for e in tree.get("edges", []):
            edges.append({"project": pr.slug, **e})
    data = {"ip": args.ip, "projects": [
        {"slug": pr.slug, "title": str(pr.conf.get("title") or pr.slug),
         "nodes": len(tree["nodes"]) if tree else 0,
         "roots": len([n for n in tree["nodes"].values() if n.get("level") == 1]) if tree else 0,
         "has_tree": bool(tree)} for pr, tree in trees],
        "nodes": nodes, "edges": edges,
        "counts": {"projects": len(trees), "with_tree": sum(1 for _, t in trees if t),
                   "nodes": len(nodes), "edges": len(edges)}}
    if getattr(args, "json", False):
        emit_json(data)
        return
    print(f"\n{args.ip} · {data['counts']['projects']} 个项目，"
          f"{data['counts']['nodes']} 个节点，{data['counts']['edges']} 条边")
    for p in data["projects"]:
        print(f"  {p['slug']:<28} {'✓' if p['has_tree'] else '-'} {p['nodes']:>4} 节点")


def _render_ip_wbs(ip_slug: str, data: dict) -> str:
    lines = [f"# WBS 归属视图 · {ip_slug}", "",
             "> 生成物，由 `kb ip sync` 重建；请勿手改。", "",
             "## 项目树", "", "| 项目 | 节点 | 根 |", "|---|---:|---:|"]
    for p in data["projects"]:
        lines.append(f"| `{p['slug']}` | {p['nodes']} | {p['roots']} |")
    lines += ["", "## 节点", "",
              "| 项目 | WBS | 标题 | 状态 | 进度 | 负责人 |",
              "|---|---|---|---|---:|---|"]
    for n in data["nodes"]:
        lines.append(f"| `{n['project']}` | `{n.get('wbs_code')}` | {n.get('title')} | "
                     f"{n.get('status')} | {n.get('progress')}% | {n.get('owner_persona') or '-'} |")
    lines += ["", "## 跨项目边", ""]
    if data["edges"]:
        lines += ["| 源项目 | 边 | 目标 |", "|---|---|---|"]
        for e in data["edges"]:
            tgt = (f"{e.get('to_project')}:" if e.get("to_project") else "") + str(e.get("to"))
            lines.append(f"| `{e['project']}` | `{e.get('id')}` {e.get('type')} | `{tgt}` |")
    else:
        lines.append("（无）")
    lines += ["", f"共 {data['counts']['nodes']} 个节点；{data['counts']['edges']} 条边。", ""]
    return "\n".join(lines)


@_generated_locked
def cmd_ip_sync(args):
    ip_root, trees = _ip_project_trees(args.ip)
    nodes, edges, projects = [], [], []
    for pr, tree in trees:
        projects.append({"slug": pr.slug, "title": str(pr.conf.get("title") or pr.slug),
                         "nodes": len(tree["nodes"]) if tree else 0,
                         "roots": len([n for n in tree["nodes"].values() if n.get("level") == 1]) if tree else 0,
                         "has_tree": bool(tree)})
        if tree:
            nodes += [{"project": pr.slug, **n} for n in tree["nodes"].values()]
            edges += [{"project": pr.slug, **e} for e in tree.get("edges", [])]
    data = {"ip": args.ip, "projects": projects, "nodes": nodes, "edges": edges,
            "counts": {"projects": len(projects), "with_tree": sum(1 for p in projects if p["has_tree"]),
                       "nodes": len(nodes), "edges": len(edges)}}
    text = _render_ip_wbs(args.ip, data)
    write_text(ip_root / "04-wbs-structure.md", text)
    if getattr(args, "json", False):
        emit_json({"ip": args.ip, **data["counts"],
                   "path": _fs.resolve_write(ip_root / "04-wbs-structure.md").relative_to(VAULT).as_posix()})
        return
    ok(f"已重建 {args.ip} 的 04-wbs-structure（{len(nodes)} 节点 / {len(edges)} 边）")


def _directive_paths(p: "Project"):
    d = p.root / "01-design" / "directives"
    return d, VAULT / "_state" / "approvals"


def _find_directive(p: "Project", ref: str) -> Path:
    d, _ = _directive_paths(p)
    hits = sorted(d.glob(f"*{ref}*.md")) if d.exists() else []
    if len(hits) != 1:
        die(f"指令书 {ref!r} 命中 {len(hits)} 份")
    return hits[0]


def cmd_directive_new(args):
    p = _wbs_project(args.project)
    require_wbs_write(p, args, "建指令书")
    d, _ = _directive_paths(p)
    d.mkdir(parents=True, exist_ok=True)
    ts = now_stamp()
    did = f"{ts}-{re.sub(r'[^a-z0-9]+', '-', str(args.title).lower()).strip('-')[:40] or 'directive'}"
    path = d / f"{did}.md"
    meta = {"type": "directive", "directive_id": did, "project": p.slug,
            "title": str(args.title), "scope": str(args.scope or ""),
            "status": "proposed", "created": now_iso(), "created_by": str(args.agent)}
    write_text(path, compose(meta, f"# {args.title}\n\n## 范围\n\n{args.scope or '（待补）'}\n"))
    actual = _fs.resolve_write(path)
    if getattr(args, "json", False):
        emit_json({"directive": did, "status": "proposed",
                   "path": actual.relative_to(VAULT).as_posix()})
        return
    ok(f"指令书 {did} 已建（proposed）")


def cmd_directive_submit(args):
    p = _wbs_project(args.project)
    require_wbs_write(p, args, "提交指令书")
    path = _find_directive(p, args.directive)
    meta, body, styles, extra = _fm.parse(read_text(path))
    meta["status"] = "pending"
    meta["submitted_at"] = now_iso()
    write_text(path, _fm.dump(meta, body, styles, extra))
    _, adir = _directive_paths(p)
    adir.mkdir(parents=True, exist_ok=True)
    (adir / f"{meta.get('directive_id')}.json").write_text(json.dumps({
        "schema": 1, "project": p.slug, "directive": meta.get("directive_id"),
        "status": "pending", "scope": meta.get("scope"),
        "submitted_at": meta["submitted_at"]}, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8", newline="\n")
    ok(f"指令书 {meta.get('directive_id')} 已提交（pending）")


def cmd_directive_decide(args, status: str):
    require_owner(args, f"{status} 指令书")
    p = _wbs_project(args.project)
    path = _find_directive(p, args.directive)
    meta, body, styles, extra = _fm.parse(read_text(path))
    meta["status"] = status
    meta[f"{status}_at"] = now_iso()
    meta[f"{status}_by"] = str(args.agent)
    write_text(path, _fm.dump(meta, body, styles, extra))
    _, adir = _directive_paths(p)
    af = adir / f"{meta.get('directive_id')}.json"
    cur = json.loads(af.read_text(encoding="utf-8")) if af.exists() else {}
    cur.update({"status": status, f"{status}_at": meta[f"{status}_at"],
                f"{status}_by": str(args.agent)})
    adir.mkdir(parents=True, exist_ok=True)
    af.write_text(json.dumps(cur, ensure_ascii=False, indent=1) + "\n",
                  encoding="utf-8", newline="\n")
    ok(f"指令书 {meta.get('directive_id')} → {status}")


def cmd_directive_approve(args):
    cmd_directive_decide(args, "approved")


def cmd_directive_reject(args):
    cmd_directive_decide(args, "rejected")


def cmd_pm_grant(args):
    require_owner(args, "授予 PM")
    p = _wbs_project(args.project)
    if not (VAULT / PERSONAS_DIR / f"{args.persona}.md").exists():
        die(f"人格不存在：{args.persona}")
    d = p.root / "wbs"
    d.mkdir(parents=True, exist_ok=True)
    f = _fs.resolve_read(d / "permissions.md")
    if not f.exists():
        text = ("# WBS 权限\n\n| persona | scope | granted_by | at |\n"
                "|---|---|---|---|\n")
        f = d / "permissions.md"
    else:
        text = read_text(f)
    row = f"| {args.persona} | {args.node or 'all'} | {args.agent} | {now_iso()} |\n"
    if row not in text:
        text = text.rstrip("\n") + "\n" + row
    write_text(f, text)
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "persona": args.persona,
                   "scope": args.node or "all"})
        return
    ok(f"{args.persona} 获得 {p.slug} WBS 权限（{args.node or 'all'}）")


def cmd_pm_audit(args):
    p = _wbs_project(args.project)
    f = _fs.resolve_read(p.root / "wbs" / "permissions.md")
    rows = []
    if f.exists():
        for line in read_text(f).splitlines():
            if not line.startswith("|") or "---" in line or "persona" in line:
                continue
            cells = [c.strip() for c in line.strip("|").split("|")]
            if len(cells) >= 3 and cells[0]:
                rows.append({"persona": cells[0], "scope": cells[1],
                             "exists": (VAULT / PERSONAS_DIR / f"{cells[0]}.md").exists()})
    bad = [r for r in rows if not r["exists"]]
    if getattr(args, "json", False):
        emit_json({"project": p.slug, "rows": rows, "problems": bad})
        if bad:
            sys.exit(1)
        return
    for r in rows:
        print(f"  {'ok' if r['exists'] else 'x '}  {r['persona']:<20} {r['scope']}")
    if bad:
        sys.exit(1)
    ok(f"{len(rows)} 条 PM 权限记录")


def _require_directive_approved(project: str, directive: str):
    adir = VAULT / "_state" / "approvals"
    af = adir / f"{directive}.json"
    if not af.exists():
        die(f"指令书 {directive} 未提交或不存在")
    rec = json.loads(af.read_text(encoding="utf-8"))
    if rec.get("status") != "approved":
        die(f"指令书 {directive} 状态为 {rec.get('status')}，未批准")
    return rec


@_generated_locked
def cmd_m_sync_v41(args):
    """重建 03-specialists.md，并刷新 IP 索引。"""
    from .config import SPECIALISTS_INDEX_FILE
    for proj in all_projects():
        write_sessions_index(proj)
    for ip in discovery.projects_ips():
        index_project(Project(ip.slug, ip.path))
    ok("已重建专员索引")


# ---------------------------------------------------------------- v4.2：分层 chat 读侧

def _scope_locked(fn):
    """给作用域 chat 的写命令套上跨进程锁（ack / conclude）。

    这两个命令都是「读 _watermarks / summary → 改 → 写」，与 say 并发时会互相覆盖，
    之前只有 say 拿了锁（2026-11-26 审计 P1-5）。
    """
    def wrapper(args):
        scope = getattr(args, "scope", None)
        if not scope:
            return fn(args)
        actor = str(getattr(args, "persona", None) or getattr(args, "agent", DEFAULT_AGENT))
        with _lock.scoped_chat_lock(scope, actor, timeout_sec=8.0, ttl_minutes=1,
                                    force=bool(getattr(args, "force", False))):
            return fn(args)
    return wrapper


def _scope_chat_files(args):
    from . import ip_project as _ip
    d = _ip.ensure_chat_dir(VAULT, args.scope)
    return d, d / "_dialog.jsonl", d / "_watermarks.json"


def _scope_marks(path: Path) -> dict:
    try:
        return json.loads(_fs.read_text(path)) if path.exists() else {}
    except json.JSONDecodeError:
        die(f"{path.name} 不是合法 JSON")


def _scope_actor(marks: dict, key: str) -> dict:
    return marks.setdefault("actors", {}).setdefault(
        key, {"ack_upto_seq": 0, "ack_upto_fp": "", "ack_upto_ts": "", "pending_needs": []})


def cmd_chat_read_scoped(args):
    """按 scope 读，支持 --after-seq / --before-seq / --limit 分页（v5.4）。"""
    d, jl, mp = _scope_chat_files(args)
    recs, errs = _fs.read_jsonl(jl)
    if errs:
        die(f"{jl.name} 有坏行：{errs[:2]}")
    marks = _scope_marks(mp)
    me = getattr(args, "persona", None) or canonical_speaker(args.agent)
    ack = int(_scope_actor(marks, me).get("ack_upto_seq") or 0)
    after_seq = max(0, int(getattr(args, "after_seq", 0) or 0))
    before_seq = max(0, int(getattr(args, "before_seq", 0) or 0))
    limit = max(0, int(getattr(args, "limit", 0) or 0))

    unread = [r for r in recs if int(r.get("seq", 0)) > ack
              and ((r.get("speaker") or {}).get("persona") or
                   (r.get("speaker") or {}).get("engine")) != me]
    # _viewer 或带游标时看全量；否则只看未读
    pool = list(recs) if (me == "_viewer" or after_seq or before_seq) else list(unread)
    if after_seq:
        pool = [r for r in pool if int(r.get("seq", 0)) > after_seq]
    if before_seq:
        pool = [r for r in pool if int(r.get("seq", 0)) < before_seq]

    # 取窗：向上翻页或 _viewer 首屏取尾部；增量拉取取头部（防跳号漏读）
    tail_window = bool(before_seq) or (me == "_viewer" and after_seq == 0)
    if limit and len(pool) > limit:
        shown = pool[-limit:] if tail_window else pool[:limit]
        has_more = True
    else:
        shown = pool
        has_more = False

    if getattr(args, "json", False):
        emit_json({"scope": args.scope,
                   "unread": len(unread) if not (after_seq or before_seq) else len(pool),
                   "ack_upto_seq": ack, "total_turns": len(recs),
                   "has_more": has_more,
                   "oldest_seq": int(shown[0].get("seq", 0)) if shown else 0,
                   "newest_seq": int(shown[-1].get("seq", 0)) if shown else 0,
                   "records": shown})
        return
    if not shown:
        info(f"[{args.scope}] 没有未读（已读到第 {ack} 轮）")
        return
    for r in shown:
        sp = r.get("speaker") or {}
        who = sp.get("persona") or sp.get("engine")
        body = str(r.get("content") or "")
        print(f"  {r.get('seq'):>3}  {r.get('ts')}  {who}  [{r.get('fp')}]")
        print("       " + (body if getattr(args, "full", False) else body.split("\n")[0][:80]))
    print(f"\n  本次 {len(shown)} 条（总 {len(recs)} 轮，已读到第 {ack} 轮）")
    if has_more:
        print("  （还有更多：--limit / --before-seq / --after-seq 分页）")


@_scope_locked
def cmd_chat_ack_scoped(args):
    d, jl, mp = _scope_chat_files(args)
    recs, _errs = _fs.read_jsonl(jl)
    target = args.to or ""
    if not target:
        die("必须给 --to <指纹>")
    hit = next((r for r in recs if str(r.get("fp")) == target), None)
    if hit is None:
        cand = [r for r in recs if str(r.get("fp", "")).startswith(target)]
        if len(cand) != 1:
            die(f"指纹 {target!r} 匹配到 {len(cand)} 条")
        hit = cand[0]
    marks = _scope_marks(mp)
    me = getattr(args, "persona", None) or canonical_speaker(args.agent)
    act = _scope_actor(marks, me)
    act["ack_upto_seq"] = int(hit.get("seq"))
    act["ack_upto_fp"] = str(hit.get("fp"))
    act["ack_upto_ts"] = str(hit.get("ts"))
    _fs.write_text(mp, json.dumps(marks, ensure_ascii=False, indent=1) + "\n")
    if getattr(args, "json", False):
        emit_json({"scope": args.scope, "ack_upto_seq": act["ack_upto_seq"],
                   "ack_upto_fp": act["ack_upto_fp"]})
        return
    ok(f"[{args.scope}] {me} 水位推进到第 {act['ack_upto_seq']} 轮（{act['ack_upto_fp']}）")


def cmd_chat_status_scoped(args):
    d, jl, mp = _scope_chat_files(args)
    recs, _errs = _fs.read_jsonl(jl)
    marks = _scope_marks(mp)
    rows = []
    for key, act in sorted((marks.get("actors") or {}).items()):
        ack = int(act.get("ack_upto_seq") or 0)
        rows.append([key, str(ack), str(max(0, len(recs) - ack))])
    data = {"scope": args.scope, "status": marks.get("status") or "active",
            "turn_count": len(recs), "max_turns": int(marks.get("max_turns") or 20),
            "actors": rows}
    if getattr(args, "json", False):
        emit_json(data)
        return
    print(f"\n{args.scope}  {data['status']}  {len(recs)}/{data['max_turns']} 轮")
    print(table(["参与者", "已读到", "未读"], rows) if rows else "  （还没有人确认过）")


@_scope_locked
def cmd_chat_conclude(args):
    """收口讨论：写 summary.md（含锚点），并把 status 置 concluded。"""
    _deny_advisor_write(getattr(args, "persona", None),
                        getattr(args, "agent", ""), "收口讨论")
    d, jl, mp = _scope_chat_files(args) if getattr(args, "scope", None) else (None, None, None)
    if d is None:
        p = resolve_project(args.project)
        if not p.is_chat():
            die(f"{args.project} 不是对话话题")
        d = p.root / CHAT_DIR
        jl = d / "_dialog.jsonl"
        mp = d / "_watermarks.json"
    recs, errs = _fs.read_jsonl(jl)
    if errs:
        die(f"{jl.name} 有坏行：{errs[:2]}")
    facts = _session.extract_auto_facts(recs)
    marks = _scope_marks(mp)

    title = getattr(args, "summary", None) or f"讨论收口 · {len(recs)} 轮"
    body = ["# " + title, "", "## 参与成员", "",
            "、".join(facts["participants"]) or "（无）", "", "## 未决点名", ""]
    body += [f"- {x}" for x in facts["unresolved_needs"]] or ["（无）"]
    body += ["", "## 结论", "", "（待补：由收口人补一段话）", ""]
    meta = {"type": "chat-summary", "scope": marks.get("scope") or getattr(args, "scope", ""),
            "status": "concluded", "updated": now_iso(),
            "synced_upto_seq": facts["latest_seq"], "synced_upto_fp": facts["latest_fp"],
            "source_sha1": facts["source_sha1"],
            "participants": facts["participants"],
            "unresolved_needs": facts["unresolved_needs"],
            "has_open_errors": facts["has_open_errors"], "generated": True}
    summ_path = _fs.resolve_write(d / "summary.md")
    _fs.write_text(summ_path, compose(meta, "\n".join(body)))
    _session.sync_summary_anchors(summ_path, jl,
                                  derived_from=jl.relative_to(VAULT).as_posix())
    marks["status"] = "concluded"
    marks["turn_count"] = len(recs)
    _fs.write_text(mp, json.dumps(marks, ensure_ascii=False, indent=1) + "\n")
    if getattr(args, "json", False):
        emit_json({"scope": marks.get("scope"), "turn_count": len(recs),
                   "summary": summ_path.relative_to(VAULT).as_posix(),
                   "unresolved_needs": facts["unresolved_needs"]})
        return
    ok(f"已收口（{len(recs)} 轮）；{summ_path.name} 已写，状态置 concluded")
