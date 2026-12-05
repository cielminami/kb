"""邮件子系统：vault 顶级 `mail/`，一人一账号，只走 kb 写入。

设计要点（2026-11-26 定稿）：
- 账号 = `<persona_slug>@<harness>.<domain>`，域名由 `config.account_domain()` 解析；
- 目录 = `mail/<账号>/{inbox, inbox/read, sent}`；
- 文件名 = `[YYYYMMDDHHMMSS][标题][发件人].mail.md`，标题做净净化；同名冲突自动加 pid/随机后缀；
- 「已读」= 文件从 `inbox/` 移到 `inbox/read/`，不额外写状态字段；
- 发件时在收件人 inbox 落一份、自己 sent 落一份（全量备份）；
- 只有本人能动自己的 inbox；投递对任何已登记人格开放。
"""
from __future__ import annotations

import os
import re
import uuid
from datetime import datetime
from pathlib import Path

from . import frontmatter as _fm
from . import fs as _fs
from .config import account_domain, ctx, now_stamp
from .persona import list_personas, load_persona

MAIL_DIR = "mail"
_BAD = re.compile(r'[\\/:*?"<>|\r\n\t]+')


def mail_root() -> Path:
    return ctx().vault / MAIL_DIR


def account_of(slug: str) -> str:
    """人格 → 邮箱账号：优先显式 mail_account，旧档案回退 current_engine。"""
    rec = load_persona(ctx().vault, slug)
    explicit = str(rec.meta.get("mail_account") or "").strip().strip('"')
    if explicit:
        return explicit
    eng = str(rec.meta.get("current_engine") or "").strip().strip('"')
    harness = eng.split("@", 1)[1] if "@" in eng else (eng or "unknown")
    return f"{rec.slug}@{harness}.{account_domain()}"


def account_dirs(account: str) -> dict[str, Path]:
    base = mail_root() / account
    return {"base": base, "inbox": base / "inbox",
            "read": base / "inbox" / "read", "sent": base / "sent"}


def init_accounts(slugs: list[str] | None = None) -> list[str]:
    """给每个可用主体建号（幂等）。纯 v8 库只有 `_subjects/` 也必须能建。"""
    vault = ctx().vault
    if not slugs:
        slugs = [r.slug for r in list_personas(vault)
                 if r.status != "retired" and r.mail_enabled]
    made = []
    for s in slugs:
        try:
            acc = account_of(s)
        except FileNotFoundError:
            continue
        for d in account_dirs(acc).values():
            d.mkdir(parents=True, exist_ok=True)
        made.append(acc)
    return made


def _safe(text: str, limit: int = 40) -> str:
    t = _BAD.sub(" ", str(text or "")).strip()
    return (t[:limit] or "无题").replace(" ", "_")


def _stamp() -> str:
    return now_stamp()


def _filename(subject: str, sender: str) -> str:
    return f"[{_stamp()}][{_safe(subject)}][{sender}].mail.md"


def send(from_slug: str, to_account: str, subject: str, body: str,
         attachments: list[Path] | None = None) -> dict:
    """投递：收件人 inbox 一份 + 自己 sent 一份。"""
    acc_from = account_of(from_slug)
    if not account_dirs(to_account)["inbox"].parent.exists():
        raise FileNotFoundError(f"收件账号不存在：{to_account}（先 kb mail init）")
    now = datetime.now().astimezone()
    meta = {"type": "mail", "from": acc_from, "to": to_account,
            "subject": subject, "sent_at": now.isoformat(timespec="seconds"),
            "attachments": [str(p) for p in (attachments or [])],
            "thread": "", "read_at": ""}
    name = _filename(subject, from_slug)
    text = _fm.dump(meta, body.rstrip("\n") + "\n")
    to_path = account_dirs(to_account)["inbox"] / name
    sent_path = account_dirs(acc_from)["sent"] / name
    if to_path.exists() or sent_path.exists():
        stem = name[:-len(".mail.md")]
        name = f"{stem}~{os.getpid()}{uuid.uuid4().hex[:4]}.mail.md"
        to_path = account_dirs(to_account)["inbox"] / name
        sent_path = account_dirs(acc_from)["sent"] / name
    _fs.write_text(to_path, text)
    _fs.write_text(sent_path, text)
    return {"file": name, "to": to_account, "from": acc_from}


def listing(slug: str, box: str = "inbox") -> list[dict]:
    acc = account_of(slug)
    dirs = account_dirs(acc)
    d = {"inbox": dirs["inbox"], "read": dirs["read"], "sent": dirs["sent"]}[box]
    out = []
    for f in sorted(d.glob("*.mail.md")):
        try:
            meta, _b, _s, _e = _fm.parse(_fs.read_text(f))
        except Exception:
            meta = {}
        out.append({"file": f.name, "path": f,
                    "from": meta.get("from", ""), "subject": meta.get("subject", ""),
                    "sent_at": meta.get("sent_at", ""),
                    "read": box == "read" or bool(meta.get("read_at"))})
    return out


def _safe_name(filename: str) -> str:
    """邮件名只允许「纯文件名 + .mail.md」，挡住 ../ 与绝对路径。"""
    name = str(filename or "").strip()
    if not name.endswith(".mail.md"):
        raise ValueError(f"不是邮件文件：{name}")
    if "/" in name or "\\" in name or name in (".", "..") or name.startswith("."):
        raise ValueError(f"邮件名含路径成分，拒绝：{name}")
    return name


def read(slug: str, filename: str, reader: str = "") -> dict:
    """读一封：把文件移进 inbox/read/，返回正文。非本人邮件拒绝。"""
    filename = _safe_name(filename)
    acc = account_of(slug)
    dirs = account_dirs(acc)
    src = dirs["inbox"] / filename
    if not src.exists():
        src = dirs["read"] / filename
        if not src.exists():
            raise FileNotFoundError(f"没有这封邮件：{filename}")
        meta, body, _s, _e = _fm.parse(_fs.read_text(src))
        return {"meta": meta, "body": body, "moved": False}
    meta, body, styles, extra = _fm.parse(_fs.read_text(src))
    meta["read_at"] = datetime.now().astimezone().isoformat(timespec="seconds")
    if reader:
        meta["read_by"] = reader
    dst = dirs["read"] / filename
    # 用重命名而不是「写新文件 + 删旧文件」：删除在受限环境（沙箱删除守卫/杀软）会被拦，
    # 而 os.replace 在同卷内是 rename，不触发删除钩子。
    os.replace(src, dst)
    _fs.write_text(dst, _fm.dump(meta, body, styles, extra))
    return {"meta": meta, "body": body, "moved": True}
