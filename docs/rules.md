---
type: spec
title: 写入规则书
status: active
version: 8
created: "2026-11-13T16:30:00+08:00"
updated: "2026-12-05T03:25:00+08:00"
author: <identity-id>
purpose: 唯一核心规则书；AGENTS.md 是它的入口摘要
---

# 写入规则书（v8.1.0）

> 按**决策顺序**排：先原则，再实体，再写入路径，最后机制。
> 每条标「硬度」：**硬** = 代码强制；**半** = 工具提示但不阻止；**软** = 靠约定与审阅。

## 一、原则

1. **文件即真相（硬）**：磁盘上的 Markdown / JSONL 就是最终形态，没有数据库、没有导出步骤。
2. **唯一写入口（硬）**：所有写入走 `kb`；编辑器与外部 GUI 只是界面。
3. **生成物不可手写（硬）**：`index.md`、`links.md`、`03-specialists.md`、`wbs/board.md`、`file-index.*` 由工具产出。
4. **历史只追加（硬）**：`dialogue.jsonl` 不改他人发言；修订以新轮次或新文档表达。
5. **身份不可自封（硬）**：`owner.*` 必须在 `_meta/owners.txt`；`_id.json` 与 `_identities/` 结构不可改。

## 二、实体模型（v8：SI—MF—TM）

```text
ip-projects/<ip>/      第 1 层：IP 主项
  projects/<项目>/     第 2 层：项目
    sessions/<会话>/   第 3 层：一次对话/工作档案（扁平池）
mail/<账号>/           点对点邮件（独立）
ai-chat/<话题>/        多 AI 轮流发言（独立）
```

- **SI**：`_subjects/sub-<code12>-<slug>.md`，持有 `life_id`、职责、权限、`mail_account`；不绑定模型。
- **MF**：`sessions/<会话>/` 与 SI 1:1；长期索引在 `_subjects/<slug>/sub-<code12>-memory.md`。
- **TM**：`model@agent` 只作会话 `thinking_model`，登记在 `_identities/` 与 `_agents/`。
- 旧身份档 `_personas/` 只读回退；旧会话布局与迁移命令已移除。

## 三、写入路径

| 位置 | 谁可写 |
|---|---|
| `projects/<项目>/{00-prompts,01-design,02-status,wbs,chat}` | 持有该项目写权的生命体 |
| `projects/<项目>/_workspace/<槽位>/` | 该槽位本人 |
| `sessions/<会话>/` | 会话创建者；他人只读 |
| `ip-projects/<ip>/` | `allowed_ips` 包含该 IP 的主体 |
| `mail/<本人账号>/` | 本人；投递走 `kb mail send` |
| `_meta/`、`_identities/`、`_agents/`、`prototype/` | 仅 owner |

- 项目级授权向下继承正式目录，但不进入他人 `_workspace/`。
- 提交必须带 `--agent`；业务提交带 `--persona`，写 `Persona` / `Subject` / `Thinker` trailer。
- 单文件 GUI 编辑走 `kb commit --single-file <路径>`：唯一改动、无 BOM/CRLF、非身份目录。

## 四、并发与锁

- 写共享文件前先 `kb claim <项目> <槽位>`，完事 `kb release`；过期会被收回。
- 锁是 OS 级互斥（Windows `msvcrt` / POSIX `flock`）；不要手删锁文件绕过。
- WBS 树与作用域 chat 使用跨进程范围锁；异常退出也会释放。

## 五、会话

```bash
kb s new <会话> -t "标题" --project <项目> --agent <身份> --persona <slug>
kb s talk <会话> --agent <身份> --persona <slug> -m "原话"
kb s state <会话> --agent <身份> --next "下一步"
kb s sync-summary <会话>
kb sync <会话>
```

- 保真度默认 `summary`；要声称逐字必须 `--verbatim`。
- 水下与水上必须对齐：追加轮次后跑 `sync-summary`，否则 `doctor` 报滞后。
- 换模必须 `--allow-model-switch` 并记录事件轮。

## 六、邮件

- 邮件是人格权利，默认 `enabled`，不随职务收回；仅 owner 可停用。
- 账号域名可配置：`KB_MAIL_DOMAIN` > `kb.conf.json:mail_domain` > `kb.local`。
- 发信自动封存双方副本；读信 = 移入 `inbox/read/` 并写 `read_at`。
- 只查本人账号目录或使用 `kb mail` 命令，不做全库扫描。

## 七、校验

```bash
kb doctor && kb identity verify && kb handover && kb audit -n 20
bash tests/smoke.sh
```

- `doctor` 报 error 不交；`handover` 不合格不交；`audit` 旁路要如实说明。
- 结构级升级走五道闸：快照 → 影子副本 → 差分闸 → 原子换名 → 独立验收。

## 八、已知边界

- 身份不防伪；同 harness 多个人格离线可能视为同一主体。
- 邮件越权读取会留痕；邮件权不随职务收回。
- Repo Wiki 与生成产物只留本地。
