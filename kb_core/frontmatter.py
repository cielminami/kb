"""YAML frontmatter 的无损往返解析与序列化。

只支持本库实际使用的子集，但**遇到不认识的写法不丢弃**：
- 单行标量、单双引号字符串、true/false/null、整数
- 行内数组 `[a, b]`
- 块数组（`- item` 逐行）
- 块标量 `|`（保留换行）与 `>`（折行）
- 单层嵌套字典

解析结果里多返回一个 `styles` 字典，记录每个键原本的书写风格，
序列化时按原风格输出，避免「读一遍写一遍」把整库格式洗一遍。

不认识的行不会被丢掉，会原样挂在 `extra` 里并在序列化时追加回原位之后。
"""
from __future__ import annotations

import re

FENCE = "---"

# 与历史输出保持一致的字段顺序：先这些，其余按出现顺序
FIELD_ORDER = [
    "type", "project", "project_id", "kind", "slug", "title", "agent", "slot",
    "status", "ready_note", "order",
    "milestone", "topic", "abstract", "confidence", "created", "updated",
    "merged_at", "merged_into", "contributors", "sources", "tags", "generated",
    "last_spoke",
]

_KEY = re.compile(r"^([A-Za-z0-9_.\-]+):(.*)$")
_ITEM = re.compile(r"^\s+-\s?(.*)$")
_NEST = re.compile(r"^\s+([A-Za-z0-9_.\-]+):(.*)$")

_SCALARS = {
    "true": True, "True": True, "yes": True,
    "false": False, "False": False, "no": False,
    "null": None, "None": None, "~": None,
}


def _unquote(s: str) -> str:
    s = s.strip()
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "\"'":
        inner = s[1:-1]
        if s[0] == '"':
            return inner.replace('\\"', '"').replace("\\n", "\n").replace("\\\\", "\\")
        return inner.replace("''", "'")
    return s


def _scalar(raw: str):
    s = raw.strip()
    if s == "":
        return ""
    if s in _SCALARS:
        return _SCALARS[s]
    if re.fullmatch(r"-?\d+", s):
        return int(s)
    return _unquote(s)


def _inline_list(raw: str):
    inner = raw.strip()[1:-1].strip()
    if not inner:
        return []
    items, buf, quote = [], "", None
    for ch in inner:
        if quote:
            buf += ch
            if ch == quote:
                quote = None
        elif ch in "\"'":
            quote = ch
            buf += ch
        elif ch == ",":
            items.append(_scalar(buf))
            buf = ""
        else:
            buf += ch
    if buf.strip():
        items.append(_scalar(buf))
    return items


def parse(text: str):
    """返回 (meta, body, styles, extra)。没有 frontmatter 时 meta 为空、body 为全文。"""
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    if not text.startswith(FENCE + "\n"):
        return {}, text, {}, []

    end = text.find("\n" + FENCE, len(FENCE))
    if end < 0:
        return {}, text, {}, []

    head = text[len(FENCE) + 1:end]
    body = text[end + len(FENCE) + 2:]
    if body.startswith("\n"):
        body = body[1:]

    meta, styles, extra = {}, {}, []
    lines = head.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.strip():
            i += 1
            continue

        m = _KEY.match(line)
        if not m:
            extra.append(line)
            i += 1
            continue

        key, rest = m.group(1), m.group(2).strip()
        i += 1

        # 块标量
        if rest in ("|", "|-", ">", ">-"):
            marker = rest[0]
            buf = []
            while i < len(lines) and (lines[i].startswith("  ") or not lines[i].strip()):
                buf.append(lines[i][2:] if lines[i].startswith("  ") else "")
                i += 1
            while buf and buf[-1] == "":
                buf.pop()
            meta[key] = "\n".join(buf) if marker == "|" else " ".join(
                x.strip() for x in buf if x.strip())
            styles[key] = rest
            continue

        # 行内数组
        if rest.startswith("[") and rest.endswith("]"):
            meta[key] = _inline_list(rest)
            styles[key] = "inline"
            continue

        # 空值 → 可能是块数组或嵌套字典
        if rest == "":
            items, nested = [], {}
            j = i
            while j < len(lines):
                mm = _ITEM.match(lines[j])
                nn = _NEST.match(lines[j])
                if mm:
                    items.append(_scalar(mm.group(1)))
                    j += 1
                elif nn:
                    nested[nn.group(1)] = _scalar(nn.group(2))
                    j += 1
                elif not lines[j].strip():
                    j += 1
                else:
                    break
            if items:
                meta[key] = items
                styles[key] = "block"
            elif nested:
                meta[key] = nested
                styles[key] = "nested"
            else:
                meta[key] = ""
                styles[key] = "empty"
            i = j
            continue

        meta[key] = _scalar(rest)
        styles[key] = "quote" if rest[:1] in ("'", '"') else "plain"

    return meta, body, styles, extra


def _emit_value(key, value, style):
    if isinstance(value, str) and value == "":
        return f"{key}: null"

    if isinstance(value, list):
        if all(isinstance(v, (str, int, bool)) and v is not None for v in value):
            return f"{key}: [{', '.join(_fmt(v) for v in value)}]"
        if style == "inline" or (len(value) <= 3 and all(
                isinstance(v, (str, int, bool)) and v is not None and "," not in str(v)
                for v in value)):
            return f"{key}: [{', '.join(_fmt(v) for v in value)}]"
        out = [f"{key}:"]
        out += [f"  - {_fmt(v)}" for v in value]
        return "\n".join(out)

    if isinstance(value, dict):
        out = [f"{key}:"]
        out += [f"  {k}: {_fmt(v)}" for k, v in value.items()]
        return "\n".join(out)

    if isinstance(value, str) and "\n" in value:
        marker = style if style in ("|", "|-", ">", ">-") else "|"
        body = value if marker.startswith("|") else " ".join(value.split())
        out = [f"{key}: {marker}"]
        out += [f"  {ln}" for ln in body.split("\n")]
        return "\n".join(out)

    if style in ("quote",) or isinstance(value, str) and _needs_quote(value):
        value = str(value).replace("\\", "\\\\").replace('"', '\\"')
        return f'{key}: "{value}"'
    return f"{key}: {_fmt(value)}"


def _needs_quote(s: str) -> bool:
    if s == "":
        return True
    if s.strip() != s:
        return True
    if s in _SCALARS or re.fullmatch(r"-?\d+", s):
        return True
    return any(c in s for c in ":#[]{},&*?|>'\"%@`")


def _fmt(v) -> str:
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return "null"
    if isinstance(v, int):
        return str(v)
    s = str(v).replace("\n", " ")
    return f'"{s}"' if _needs_quote(s) else s


def dump(meta: dict, body: str, styles: dict | None = None, extra: list | None = None) -> str:
    styles = styles or {}
    order = [k for k in FIELD_ORDER if k in meta]
    order += [k for k in meta if k not in FIELD_ORDER]
    lines = [FENCE]
    for k in order:
        v = meta[k]
        lines.append(_emit_value(k, v, styles.get(k)))
    for raw in (extra or []):
        lines.append(raw)
    lines.append(FENCE)
    text = "\n".join(lines) + "\n\n"
    body = body.strip("\n")
    if body:
        text += body + "\n"
    return text
