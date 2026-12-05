#!/usr/bin/env bash
# 自包含冒烟测试：从空目录初始化一个最小 vault，验证 kb 的核心命令。
# 不依赖任何内部 vault、人格或历史数据。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TOOL="$ROOT/kb.py"
T="$(mktemp -d)"
G="${T}.git"
cleanup() { rm -rf "$T" "$G"; }
trap cleanup EXIT

export KB_VAULT="$T" KB_GIT_DIR="$G"

python "$TOOL" git-init >/dev/null
python "$TOOL" init >/dev/null

mkdir -p "$T/_meta" "$T/prototype" "$T/_identities" \
         "$T/projects/demo/00-prompts" "$T/projects/demo/01-design" "$T/projects/demo/02-status"
printf 'owner.bootstrap\n' > "$T/_meta/owners.txt"

cat > "$T/prototype/example.md" <<'EOF'
---
type: prototype
status: active
model: example
display: Example Model
family: example
version: "1"
variant: ""
capabilities: [text]
traits: [demo]
tendencies: [demo]
cost:
  input_per_mtok: 0
  output_per_mtok: 0
  currency: CNY
  note: demo
aliases: [example]
---

# Example Model

## 能力范围
- demo

## 特征
- demo

## 倾向
- demo

## 消耗
（demo）

## 被谁使用
（demo）
EOF

sed -e 's/^model: example$/model: example2/' \
    -e 's/^display: Example Model$/display: Example Model 2/' \
    -e 's/^aliases: \[example\]$/aliases: [example2]/' \
    "$T/prototype/example.md" > "$T/prototype/example2.md"

mkdir -p "$T/_agents"
cat > "$T/_agents/example.md" <<'EOF'
---
type: agent
kind: host
status: active
created: "2026-01-01T00:00:00+08:00"
id: example
display: example
creator: owner.bootstrap
---

# example

运行客户端/宿主客观档案。
EOF

cat > "$T/_identities/example@example.md" <<'EOF'
---
type: identity
kind: ai
status: active
created: "2026-01-01T00:00:00+08:00"
id: "example@example"
harness: example
model: example
model_display: Example Model
display: "Example Model @ Example"
owner: Owner
version: 1
slots: [demo]
legacy_names: [demo]
supersedes: []
prototype: prototype/example.md
---

# Example Model @ Example

> 示例身份，仅用于 smoke test。

## 人格预设
示例。

## 说话风格
示例。

## 边界
示例。
EOF

cat > "$T/_identities/example2@example.md" <<'EOF'
---
type: identity
kind: ai
status: active
created: "2026-01-01T00:00:00+08:00"
id: "example2@example"
harness: example
model: example2
model_display: Example Model 2
display: "Example Model 2 @ Example"
owner: Owner
version: 1
slots: [demo2]
legacy_names: [demo2]
supersedes: []
prototype: prototype/example.md
---

# Example Model 2 @ Example

> 示例身份，仅用于 smoke test 的换模验证。
EOF

python "$TOOL" new demo demo -t "Demo Project" --agent demo >/dev/null
python "$TOOL" persona create demo --name "Demo" --engine "example@example" \
  --role staff --project demo --slot demo --agent owner.bootstrap >/dev/null

cat > "$T/projects/demo/02-status/handoff-now.md" <<'EOF'
---
type: handoff
project: demo
title: Demo Project
updated: "2026-01-01T00:00:00+08:00"
updated_by: example@example
---

# Demo Project

## 做到哪
初始化完成。

## 下一步
继续。

## 卡点
无。
EOF

python "$TOOL" commit -m "bootstrap: owner/identity/persona" --agent owner.bootstrap \
  --path _meta/owners.txt \
  --path prototype/ \
  --path _identities/ \
  --path _agents/ \
  --path _personas/ >/dev/null

python "$TOOL" commit -m "bootstrap: demo project" --agent example@example --persona demo \
  --path projects/demo/ >/dev/null

# ---- v8：SI 记忆索引、--json 刷新、换模留痕、纯 SI 建邮 ----
fail() { echo "smoke FAIL: $*"; exit 1; }
S="20260101-01-smoke"
python "$TOOL" s new "$S" -t "Smoke Session" --project demo \
  --agent example@example --persona demo >/dev/null || fail "s new"
sleep 1
JSON=$(python "$TOOL" s talk "sessions/$S" --agent example@example --persona demo \
  --json -m "hello" | tail -1)
printf '%s' "$JSON" | python -c '
import json, sys
d = json.load(sys.stdin)
assert d["ok"] and d["data"]["seq"] == 1
' 2>/dev/null || fail "s talk --json"

MEM=$(ls "$T"/_subjects/demo/sub-*-memory.md 2>/dev/null | head -1)
[ -n "$MEM" ] || fail "SI memory index missing"
grep -q "$S" "$MEM" || fail "SI memory index not refreshed"
python "$TOOL" commit -m "smoke: SI memory index" --agent example@example --persona demo \
  --path "_subjects/demo/$(basename "$MEM")" >/dev/null || fail "memory index commit"

python "$TOOL" s state "sessions/$S" --agent example2@example --persona demo \
  --allow-model-switch --next "switch" >/dev/null || fail "model switch"
python - "$T/sessions/$S/dialogue.jsonl" <<'PY' || fail "switch trail missing persona"
import json, sys
ok = False
for line in open(sys.argv[1], encoding="utf-8"):
    if not line.strip():
        continue
    rec = json.loads(line)
    if rec.get("title") == "thinking-model-switch":
        ok = (rec.get("speaker") or {}).get("persona") == "demo"
assert ok
PY

python "$TOOL" mail init --agent owner.bootstrap >/dev/null || fail "mail init"
ACC=$(python "$TOOL" mail whoami --persona demo)
[ -n "$ACC" ] || fail "mail whoami empty"
[ -d "$T/mail/$ACC/inbox" ] || fail "mail account dir missing"
python "$TOOL" mail send "$ACC" --subject "smoke" -m "hello" \
  --persona demo --agent example@example >/dev/null || fail "mail send"
[ -n "$(ls "$T/mail/$ACC/sent" 2>/dev/null)" ] || fail "sent copy missing"

python "$TOOL" s sync-summary "sessions/$S" >/dev/null || fail "sync-summary"
python "$TOOL" doctor
python "$TOOL" identity verify
python "$TOOL" status
echo "smoke ok"
