"""提交边界：谁能提交哪些路径。

这一份是唯一实现——engine 的 commit_allowed 已改为调用这里。
不可变校验（_id.json / 身份证哈希）仍在 engine，因为它们依赖 engine 的
frontmatter 与身份加载，重复实现反而更容易漂移。

v3 契约：
    projects/<项目>/(00-prompts|01-design|02-status)/**    文档区
    projects/<项目>/_workspace/<槽位>/**                    槽位缓冲区（只写自己）
    projects/<项目>/(index|links).md                        生成物
    sessions/<会话>/(index|digest|context-init|dialogue|links|env|restore).md
    sessions/<会话>/log/<身份>.jsonl                        每人一份流水
    ai-chat/<话题>/talk/_dialog.md、talk/<身份>.md、index.md
"""
from __future__ import annotations

import re
import subprocess

from . import names as _names
from .config import ctx, OWNER_PREFIXES

OWNER_SCOPE = ("_identities/", "_personas/", "_subjects/", "_agents/", "_meta/", "prototype/", ".obsidian/",
               "sessions/",
               "ip-projects/", "ai-chat/",
               "projects/", "archive/", "AGENTS.md", "README.md", "欢迎.md", ".gitignore",
               ".gitattributes")

CODE = rf"(?:(?:ip|p|s|t)-[0-9a-f]{{{_names.CODE_LEN}}}-)?"
PROJECT_DOC = r"^projects/(?:[^/]+/)?[^/]+/(00-prompts|01-design|02-status)/"
PROJECT_GEN = rf"^projects/(?:[^/]+/)?[^/]+/{CODE}(index|links)\.md$"
# v4.1 新增：IP 主项文档与两级 chat、专员索引
# 注意 01-shared-contracts 是目录：原来的 `01-shared-contracts/|...$` 只匹配目录本身，
# 目录里的 001-xxx.md 全部被判越界——契约文件根本提交不了。
IP_DOC = (rf"^ip-projects/[^/]+/({CODE}00-universal\.md|{CODE}00-principles\.md|{CODE}02-roadmap\.md"
          rf"|{CODE}index\.md|{CODE}links\.md|{CODE}04-wbs-structure\.md"
          r"|01-shared-contracts(/.*)?|01-scoped(/.*)?|02-contracts(/.*)?|03-decisions(/.*)?)$")
IP_CHAT = rf"^ip-projects/[^/]+/chat/({CODE}summary\.md|_dialog\.jsonl|_watermarks\.json|_turn\.json)$"
PROJECT_CHAT = rf"^projects/[^/]+/chat/({CODE}summary\.md|_dialog\.jsonl|_watermarks\.json|_turn\.json)$"
PROJECT_SPECIALISTS_GEN = rf"^projects/[^/]+/{CODE}03-specialists\.md$"
CHAT_DIALOG = rf"^ai-chat/[^/]+/talk/{CODE}_dialog\.md$"
CHAT_GEN = rf"^ai-chat/[^/]+/{CODE}index\.md$"

# v5.12：扁平会话池 sessions/<slug>/（v6.0 目标形态）。与 3 段旧路径并存，互不替代。
SESSIONS_SPEC_PREFIX = r"^sessions/[^/]+/"
SESSIONS_FILES = (rf"^sessions/[^/]+/"
                  rf"{CODE}(index|digest|context-init|dialogue|links|env|restore)\.md$")
SESSIONS_V41 = r"^sessions/[^/]+/(dialogue\.jsonl|log/[^/]+\.(md|jsonl))$"
SESSIONS_CONF = r"^sessions/[^/]+/_project\.yaml$"
SESSIONS_ARTIFACTS = r"^sessions/[^/]+/artifacts/"
WBS_TREE = rf"^projects/[^/]+/wbs/(_tree\.json|{CODE}board\.md|{CODE}permissions\.md|boxes/[^/]+/{CODE}(?:[^/]+-)?doc\.md)$"
# 邮件：收件箱 / 已读 / 发件备份，三处都是本人域
MAIL_BOX = r"^mail/[^/]+/(inbox|inbox/read|sent)/[^/]+\.mail\.md$"
TOPIC_CHAT = rf"^ai-chat/[^/]+/talk/({CODE}summary\.md|_dialog\.jsonl|_watermarks\.json|_turn\.json)$"

SHARED = [PROJECT_DOC, PROJECT_GEN,
          SESSIONS_FILES, SESSIONS_V41, SESSIONS_CONF,
          SESSIONS_ARTIFACTS,
          IP_DOC, IP_CHAT, PROJECT_CHAT, PROJECT_SPECIALISTS_GEN,
          CHAT_DIALOG, CHAT_GEN, TOPIC_CHAT, WBS_TREE, MAIL_BOX]

FOREIGN = (r"^projects/(?:[^/]+/)?[^/]+/_workspace/",
           r"^ai-chat/[^/]+/talk/(?!_dialog\.md)")


def git(*args, check=False):
    c = ctx()
    cmd = ["git", "--git-dir=" + str(c.git_dir), "--work-tree=" + str(c.vault),
           "-c", "core.quotepath=false", *args]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=str(c.vault))
    if check and r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or r.stdout.strip())
    return r


def is_foreign(path: str) -> bool:
    return any(re.match(pat, path) for pat in FOREIGN)


def owner_violations(paths, allow_foreign: bool = False) -> list[str]:
    bad = []
    for p in paths:
        if not any(p == s or p.startswith(s) for s in OWNER_SCOPE):
            bad.append(f"{p}（不在 owner 允许域内）")
        elif is_foreign(p) and not allow_foreign:
            bad.append(f"{p}（属于他人槽位/记录，需 --allow-foreign）")
    return bad


def base_allowed(path: str, me: str, slots: list[str]) -> bool:
    """不看 --path 的默认白名单。"""
    if any(re.match(pat, path) for pat in SHARED):
        return True
    # kb m log 实际写在 log/ 下（不是 artifacts/）
    if re.match(rf"^sessions/[^/]+/log/{re.escape(me)}\.(?:md|jsonl)$", path):
        return True
    if re.match(rf"^ai-chat/[^/]+/talk/{CODE}{re.escape(me)}\.md$", path):
        return True
    for slot in slots:
        if re.match(rf"^projects/(?:[^/]+/)?[^/]+/_workspace/{re.escape(slot)}/", path):
            return True
    return False


def allowed(path: str, me: str, slots: list[str],
            extra: list[str] | None = None, is_owner: bool = False) -> bool:
    """--path 只能收窄范围；owner 主体可越过默认白名单。"""
    if extra:
        in_extra = any(path == e or path.startswith(e.rstrip("/") + "/") for e in extra)
        if not in_extra:
            return False
        return True if is_owner else base_allowed(path, me, slots)
    return base_allowed(path, me, slots)
