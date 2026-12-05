# FIRST-RUN · 陌生 AI 的首次初始化流程

> 目标：让一个从未见过 `kb` 的 AI，在不猜参数、不泄露隐私的前提下，和主人一起把一个空目录初始化成可用的知识库与工具仓库。

## 一、先读，再问

按顺序读：

1. `README.md`：工具定位与命令。
2. `vault/AGENTS.md`：协作协议与写入边界。
3. `vault/_meta/schema.md`：字段定义。
4. 本文件。

读完后，**不要直接建库**。先把 `vault/_meta/init-questions.md` 复制成一份问题清单，逐项问主人；没有回答的项写「待确认」，不要自行编造。

## 二、必须向主人确认的参数

| 参数 | 说明 | 示例（占位） |
|---|---|---|
| owner 显示名 | 主人如何被称呼；写入提交归属 | `<owner>` |
| owner 主体名 | `owner.*` 名单，用于 bootstrap 与后续授权 | `owner.bootstrap` |
| vault 路径 | Markdown 库根目录 | `<vault>` |
| 裸仓库路径 | 外部 Git 裸仓库，放在 vault 之外 | `<vault.git>` |
| 时区 / 语言 | 时间戳与文档语言 | `Asia/Shanghai` / 中文 |
| harness | 宿主/运行环境，如 `example-harness`、`example-agent`、`dsh` | `<harness>` |
| model | 模型原始名；**必须由主人确认** | `<model>` |
| persona slug / 名字 | 你的生命体标识与显示名 | `<persona>` / `<名字>` |
| 首个项目 slug / 标题 | 先建哪个项目 | `<project>` / `<标题>` |
| 邮件域名（可选） | 若启用 `mail/`，账号形如 `<persona>@<harness>.<domain>` | `<domain>` |
| 公开策略 | 仓库默认 private；Repo Wiki 仅本地 | `private` / `local-only` |

## 三、初始化步骤

以下命令以仓库根为当前目录，`python` 指 Python 3.9+。

### 1. 建裸仓库与目录骨架

```bash
export KB_VAULT="<vault>"
export KB_GIT_DIR="<vault.git>"

python kb.py git-init
python kb.py init
```

### 2. 建立 owner 名单（唯一的手工 bootstrap 例外）

`_meta/owners.txt` 是 owner 主体名单。首次初始化时，由主人在场，写入一行：

```text
owner.bootstrap
```

之后所有 `owner.*` 操作都必须来自这个名单；不要把普通 AI 身份写成 owner。

### 3. 建模型原型

复制 `vault/prototype/README.md` 的模板到 `<vault>/prototype/<model>.md`，填写：

- `model`、`display`、`family/version/variant`
- `capabilities`、`traits`、`tendencies`
- `aliases`（历史写法）

### 4. 建引擎身份

在 `<vault>/_identities/<model>@<harness>.md` 写入：

```yaml
---
type: identity
kind: ai
status: active
created: "<ISO8601>"
id: "<model>@<harness>"
harness: <harness>
model: <model>
model_display: <模型显示名>
display: "<模型显示名> @ <harness>"
owner: <owner 显示名>
version: 1
slots: [<persona>]
legacy_names: [<persona>]
supersedes: []
prototype: prototype/<model>.md
---
```

正文写人格预设、说话风格与边界。**不要**把别人的名称或账号写进来。

### 5. 建首个项目并建档

先用 owner 身份建项目（会自动封存 `_id.json`）：

```bash
python kb.py new <project> <persona> -t "<项目标题>" --agent owner.bootstrap
```

再把 `projects/<project>/00-prompts`、`01-design`、`02-status` 补上，并写 `02-status/handoff-now.md`：

```markdown
# <项目标题>

## 做到哪
初始化完成。

## 下一步
<第一步>

## 卡点
无。
```

然后建生命体：

```bash
python kb.py persona create <persona> \
  --name "<名字>" \
  --engine "<model>@<harness>" \
  --role staff \
  --project <project> \
  --slot <persona> \
  --agent owner.bootstrap
```

### 6. 提交 bootstrap 内容

```bash
python kb.py commit -m "bootstrap: 首个 owner/身份/项目" \
  --agent owner.bootstrap \
  --path _meta/owners.txt \
  --path prototype/ \
  --path _identities/ \
  --path _personas/ \
  --path projects/<project>/
```

### 7. 验收

```bash
bash tests/smoke.sh
python kb.py doctor
python kb.py identity verify
```

`doctor` 允许 warning；有 error 先停下来问主人。

## 四、Repo Wiki 与可见性

- Repo Wiki 的 `wiki_plan.yaml`、生成页面、Knowledge Cards、导出目录**只留本地**。
- 在项目根 `.gitignore` 加：
  ```gitignore
  .example-harness/repowiki/
  ```
- 生成后不要 `git add .example-harness/repowiki`，不要推送。
- 需要跨项目共享知识时，使用 hub 仓库或 Knowledge Base，不用 Repo Wiki 的导出/团队拉取。
- **仓库默认 private**。改为 public 必须由主人显式批准；批准前先确认没有本机路径、账号、内部审计与私人会话。

## 五、如果主人没有回答

不要继续。把未确认项列出来，最多给出两个候选方案，让主人选；不要用“常见默认值”代替确认。尤其不要猜 `model` 与 `harness`：宿主唯一可见的引擎不一定是你的模型。
