"""文件写入：统一走字节写，避免 Windows 文本模式把 LF 变成 CRLF。

`Path.write_text()` 在 Windows 上默认做换行翻译，本库规定 LF，
所以任何落盘都必须经过这里（或 kb.py 里同款的原子写）。
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from . import names as _names


def _vault_root() -> Path | None:
    try:
        from . import config
        return config.ctx().vault
    except Exception:
        return None


def naming_mode(vault: Path | None = None) -> str:
    """`_meta/naming.json` 的 mode；缺省 legacy，保证迁移前行为完全不变。"""
    root = vault or _vault_root()
    if root is None:
        return "legacy"
    marker = root / "_meta" / "naming.json"
    if not marker.exists():
        return "legacy"
    try:
        rec = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "legacy"
    return str(rec.get("mode") or "legacy")


def naming_enabled(vault: Path | None = None) -> bool:
    return naming_mode(vault) == "unique"


def resolve_read(path: Path, vault: Path | None = None) -> Path:
    if not naming_enabled(vault):
        return path
    root = vault or _vault_root()
    if root is None:
        return path
    return _names.resolve_read(path, root)


def resolve_write(path: Path, vault: Path | None = None) -> Path:
    if not naming_enabled(vault):
        return path
    root = vault or _vault_root()
    if root is None:
        return path
    return _names.resolve_write(path, root)


def exists(path: Path, vault: Path | None = None) -> bool:
    return resolve_read(path, vault).exists()


def _replace_retry(tmp: Path, path: Path, tries: int = 6) -> None:
    """Windows 上杀软/索引服务会短暂占用刚建的临时文件，os.replace 抛 WinError 5。

    这不是致命错误，重试即可；真失败才清理临时文件并抛出。
    """
    import time as _time
    last: Exception | None = None
    for i in range(tries):
        try:
            os.replace(tmp, path)
            return
        except PermissionError as e:
            last = e
            _time.sleep(0.05 * (i + 1))
    try:
        data = tmp.read_bytes()
    except OSError:
        data = b""
    try:
        os.unlink(tmp)
    except OSError:
        pass
    # 兜底：重命名长期被占（杀软/索引/沙箱守卫）时，直接原地写。
    # 原子性丢了，但比整条命令失败好；锁与审计仍能保证内容一致。
    if data:
        try:
            path.write_bytes(data)
            return
        except OSError:
            pass
    raise last  # type: ignore[misc]


def write_text(path: Path, text: str) -> None:
    """归一化换行后原子落盘：先写临时文件，再替换。"""
    path = resolve_write(path)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.endswith("\n"):
        text += "\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    import uuid as _uuid
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{_uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(text.encode("utf-8"))
    _replace_retry(tmp, path)


def read_text(path: Path) -> str:
    path = resolve_read(path)
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    raw = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as e:
        # 静默 replace 会让实体内容悄悄变形（外部审计 P1-3），宁可报错
        raise ValueError(f"{path} 不是 UTF-8（{e.reason} @ byte {e.start}）") from e


# ---------------------------------------------------------------- v4：JSONL

def canonical_json(obj) -> str:
    """v4 契约里的规范化序列化：key 排序、紧凑分隔符、不转义非 ASCII。"""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_sha1(obj) -> str:
    return hashlib.sha1(canonical_json(obj).encode("utf-8")).hexdigest()


def read_jsonl(path: Path) -> tuple[list[dict], list[tuple[int, str]]]:
    """逐行读 JSONL。坏行不吞：返回 (records, errors)，errors 为 (行号, 原因)。"""
    records: list[dict] = []
    errors: list[tuple[int, str]] = []
    if not path.exists():
        return records, errors
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    text = raw.replace(b"\r\n", b"\n").replace(b"\r", b"\n").decode("utf-8", errors="replace")
    for i, line in enumerate(text.split("\n"), 1):
        if not line.strip():
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError as e:
            errors.append((i, f"JSON 解析失败：{e.msg}"))
            continue
        if not isinstance(obj, dict):
            errors.append((i, "不是 JSON 对象"))
            continue
        records.append(obj)
    return records, errors


def append_jsonl(path: Path, record: dict) -> None:
    """追加一行紧凑 JSON。seq 连续性由调用方保证（append 前读末行）。"""
    line = canonical_json(record)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        if raw and not raw.endswith(b"\n"):
            raw += b"\n"
        data = raw + line.encode("utf-8") + b"\n"
    else:
        data = line.encode("utf-8") + b"\n"
    import uuid as _uuid
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{_uuid.uuid4().hex[:6]}.tmp")
    tmp.write_bytes(data)
    _replace_retry(tmp, path)
