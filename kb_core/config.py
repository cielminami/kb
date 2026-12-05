"""运行上下文：把 vault / git 路径从模块级全局搬进对象，消除 import 期副作用。

旧实现 `VAULT, GIT_DIR = load_conf()` 在 import 时就定死路径，
导致同进程只能指向一个库，也让测试与 GUI 只能靠子进程隔离。
现在路径由 `KBContext` 承载，`main()` 里建成一次，其余模块通过 `ctx()` 取。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import re  # noqa: E402  （v4 常量需要）

DEFAULT_CONF = "kb.conf.json"
DEFAULT_VAULT = "../vault"
DEFAULT_GIT_DIR = "../vault.git"
DEFAULT_AGENT = ""                 # 不再默认冒充 example-agent；未配置时由命令显式报错
DEFAULT_ACCOUNT_DOMAIN = "kb.local"


@dataclass
class KBContext:
    """一次运行的全部路径与环境开关。"""

    tool_dir: Path
    vault: Path
    git_dir: Path
    identity_enforce: str = "soft"
    agent: str = ""
    extra: dict = field(default_factory=dict)

    # ---- 常用子路径，集中在一处，避免各模块自己拼 ----
    @property
    def projects(self) -> Path:
        return self.vault / "projects"

    @property
    def sessions_root(self) -> Path:
        """会话统一落在 sessions/ 扁平池。"""
        return self.vault / SESSIONS_DIR

    @property
    def ip_root(self) -> Path:
        return self.vault / IP_PROJECTS_DIR

    @property
    def chat_root(self) -> Path:
        return self.vault / "ai-chat"

    @property
    def personas(self) -> Path:
        return self.vault / "_personas"

    @property
    def identities(self) -> Path:
        return self.vault / "_identities"

    @property
    def meta(self) -> Path:
        return self.vault / "_meta"

    @property
    def state(self) -> Path:
        return self.vault / "_state"

    @property
    def claims(self) -> Path:
        return self.state / "claims"

    @property
    def chat_locks(self) -> Path:
        """作用域讨论写锁目录（_state/locks/）。"""
        return self.state / "locks"

    @property
    def locks(self) -> Path:
        return self.state / "m"

    def exists(self) -> bool:
        return self.vault.exists()

    def has_git(self) -> bool:
        return self.git_dir.exists()


_current: KBContext | None = None


def configure(ctx: KBContext) -> KBContext:
    """由 cli.main() 调用一次；重复调用会替换当前上下文（供同进程多库切换）。"""
    global _current
    _current = ctx
    return ctx


def ctx() -> KBContext:
    if _current is None:
        raise RuntimeError("KBContext 尚未初始化：请先调用 configure(ctx)")
    return _current


def build(tool_dir: Path | None = None, conf_name: str = DEFAULT_CONF) -> KBContext:
    """按「配置文件 → 环境变量覆盖」的顺序构造上下文。"""
    tool_dir = Path(tool_dir) if tool_dir else Path(__file__).resolve().parent.parent
    conf = {}
    conf_path = tool_dir / conf_name
    if conf_path.exists():
        try:
            conf = json.loads(conf_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            conf = {}

    vault = os.environ.get("KB_VAULT") or conf.get("vault") or DEFAULT_VAULT
    git_dir = os.environ.get("KB_GIT_DIR") or conf.get("git_dir") or DEFAULT_GIT_DIR

    # 防呆：只换了 KB_VAULT 而没换 KB_GIT_DIR，会把测试库的内容提交进真库历史
    # （2026-11-26 实际发生过一次：临时库的提交落进了 vault.git）
    env_vault = os.environ.get("KB_VAULT")
    if env_vault and not os.environ.get("KB_GIT_DIR"):
        default_vault = (tool_dir / (conf.get("vault") or DEFAULT_VAULT)).resolve()
        if Path(env_vault).resolve() != default_vault:
            raise SystemExit(
                "KB_VAULT 指向了非默认库，但 KB_GIT_DIR 没设。\n"
                "     继续跑会把测试库的内容提交进默认裸库的历史里。\n"
                "     请显式设置 KB_GIT_DIR，例如：\n"
                '       export KB_GIT_DIR="<测试库>.git"')

    v = Path(vault)
    if not v.is_absolute():
        v = (tool_dir / v).resolve()
    g = Path(git_dir)
    if not g.is_absolute():
        g = (tool_dir / g).resolve()

    return KBContext(
        tool_dir=tool_dir,
        vault=v,
        git_dir=g,
        identity_enforce=os.environ.get("KB_IDENTITY_ENFORCE", "soft"),
        agent=os.environ.get("KB_AGENT", ""),
        extra={"conf": conf},
    )

# ---------------------------------------------------------------- v4 schema

KB_VERSION = "8.1.0"
VAULT_SCHEMA_VERSION = "8.0"
JSON_CONTRACT_VERSION = 4
MAX_META_JSON_BYTES = 16384      # --meta-json 字节上限

PERSONAS_DIR = "_personas"
SUBJECTS_DIR = "_subjects"
AGENTS_DIR = "_agents"
IDENTITIES_DIR = "_identities"
META_DIR = "_meta"
ID_FILE = "_id.json"
PROJECT_CONF = "_project.yaml"
DIALOGUE_JSONL = "dialogue.jsonl"
IP_PROJECTS_DIR = "ip-projects"
SESSIONS_DIR = "sessions"
SPECIALISTS_INDEX_FILE = "03-specialists.md"
SCOPED_CHAT_DIR = "chat"                  # 项目/IP 级讨论目录
TOPIC_TALK_DIR = "talk"                   # ai-chat 话题内的发言目录
SESSION_SCHEMA_VER = 4
PERSONA_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,47}$")
UUID4_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
OWNER_PREFIX = "owner."
OWNER_PREFIXES = (OWNER_PREFIX, "system.")
# 权限字段也必须不可变：否则任何生命体改自己的档案即可自封全库写权（2026-11-26 审计 P0-1）
PERSONA_IMMUTABLE_FIELDS = ("life_id", "slug", "created", "creator",
                            "write_slots", "allowed_projects", "allowed_ips",
                            "current_engine", "world_role", "status", "mail",
                            "mail_account")

SUBJECT_IMMUTABLE_FIELDS = ("life_id", "slug", "created", "creator",
                            "write_slots", "allowed_projects", "allowed_ips",
                            "world_role", "status", "mail", "mail_account")

VALID_TURN_TYPES = ("say", "thought", "tool_call", "tool_result", "state", "system")
VALID_WORLD_ROLES = ("staff", "student", "observer", "advisor")
VALID_PERSONA_STATUS = ("active", "dormant", "retired")

# 里程碑统一落这里，01-design/ 只留当前有效设计
MILESTONE_REL_DIR = "01-design/history/milestones"

AUTO_FACTS_START = "<!-- kb:auto-facts:start -->"
AUTO_FACTS_END = "<!-- kb:auto-facts:end -->"


def is_owner_agent(name: str) -> bool:
    return str(name or "").startswith(OWNER_PREFIXES)


def now_local() -> datetime:
    return datetime.now().astimezone()


def now_iso() -> str:
    return now_local().isoformat(timespec="seconds")


def now_stamp() -> str:
    return now_local().strftime("%Y%m%d%H%M%S")


def account_domain() -> str:
    """邮箱域名：KB_MAIL_DOMAIN > kb.conf.json 的 mail_domain > 默认 kb.local。"""
    conf = (_current.extra.get("conf") if _current else None) or {}
    return str(os.environ.get("KB_MAIL_DOMAIN")
               or conf.get("mail_domain")
               or DEFAULT_ACCOUNT_DOMAIN)
