# frontmatter 字段定义

> 适用版本：`kb` v8.1.0（SI—MF—TM、唯一命名、双库分离、邮件人格权）。
> v8 起主体档案在 `_subjects/sub-<code12>-<slug>.md`，正文仍保留 `_personas` 历史说明作为迁移参考。

所有 `.md` 文件以 YAML frontmatter 开头。本工具只支持这个子集：
`key: value`、`key: [a, b]`、块数组、`true/false`、整数、`null`。
不支持嵌套对象和多行字符串。

## _id.json（项目唯一标识）

位于 `projects/<项目>/_id.json`，**创建后永久只读**。

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | 字符串 | UUIDv4，122 位随机。项目的真正身份，改名不变 |
| `scheme` | 字符串 | 生成方案，当前固定 `uuid4`，为将来迁移预留 |
| `created` | ISO 时间 | 标识生成时间（补录时取项目创建时间） |
| `creator` | 字符串 | 生成该标识的 agent。只有创建者能写，且只写一次 |
| `backfilled_at` | ISO 时间 | 仅补录项目有，表示标识晚于项目创建才生成 |

**不写 `slug`。** slug 会随项目改名变化，写进去就意味着文件必须跟着变，
与「永久只读」直接矛盾。项目与标识的绑定靠「文件位于项目目录内」维持。

改名时整个目录一起移动，`_id.json` 随文件走，标识不变。
`kb find <id 前缀>` 可定位项目，`kb find --list` 列出全部映射。

## 唯一命名（v8.1.0）

实体内 Markdown 的落盘名固定为：

```
<kind><code12>-<原名>.md
```

| 实体 | 前缀 | 示例 |
|---|---|---|
| `ip-projects` | `ip-` | `ip-aaaaaaaaaaaa-00-universal.md` |
| `projects` | `p-` | `p-bbbbbbbbbbbb-index.md` |
| `sessions` | `s-` | `s-e5591a827023-digest.md` |
| `ai-chat` | `t-` | `t-4e77b2887346-summary.md` |

- `code12` 是 `_id.json` UUID 去掉连字符后的前 12 位；注册表在 `_meta/unique-codes.json`。
- `_meta/naming.json` 的 `mode: unique` 表示启用；读侧兼容旧名，写侧只写新名。
- 实体内同构多份文档继续消歧：`_workspace/<slot>/<name>.md` → `<slot>-<name>.md`；`wbs/boxes/<node_id>/doc.md` → `<node_id>-doc.md`。
- `kb doctor` 校验每条实体 Markdown 的前缀、短码冲突与注册表一致性。

## identity（身份证）

位于 `_identities/<id>.md`，文件名等于 `id`，由主人创建和修改。

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | 字符串 | 固定 `identity` |
| `kind` | 枚举 | `ai` / `human` |
| `id` | 字符串 | `<harness>.<model>`，恰好一个点，段内 `[a-z0-9-]`，总长 ≤ 40 |
| `harness` | 字符串 | 宿主，如 `example-agent`、`dsh` |
| `model` | 字符串 | 模型原始名，可含点，如 `deepseek-4.1-flash` |
| `model_display` | 字符串 | 模型的人类可读名 |
| `display` | 字符串 | 完整显示名，如 `DeepSeek 4.1 Flash @ WorkBuddy` |
| `owner` | 字符串 | 固定 `主人` |
| `version` | 整数 | 人格正文每次修改必须递增 |
| `status` | 枚举 | `active` / `retired` |
| `created` | ISO 时间 | 建档时间 |
| `slots` | 列表 | 该身份可写入的项目槽位名 |
| `legacy_names` | 列表 | 历史上用过的短名，用于查表解析 |
| `reserved_speakers` | 列表 | 仅 `_human.md` 用，人类保留名 |
| `supersedes` | 列表 | 本身份取代了哪些旧身份 |

**三层校验**，缺一层都会漏：

1. 正则管形状：`^[a-z0-9]+(?:-[a-z0-9]+)*\.[a-z0-9]+(?:-[a-z0-9]+)*$`
2. 字段互证管语义：`id` 必须等于 `harness + "." + normalize(model)`，
   其中 normalize 把点等非字母数字统统换成连字符
3. 注册表管存在：没登记过就不能发言、不能认领槽位

只做第 1 层会放过 `glm5.3` 这种「形状合法、语义荒谬」（harness 解析成 glm5）的串。

**两层不可变：**

| 层 | 字段 | 机制 |
|---|---|---|
| 结构不可变 | `id` `harness` `model` `owner` `created` `legacy_names` `reserved_speakers` | 结构哈希，改即拒（`kb commit`） |
| 可改但留痕 | 正文、`display` `model_display` `status` | 允许改，`version` 必须递增，`kb doctor` 查漂移 |

`legacy_names` 进不可变层，因为它决定历史发言归谁——改它就能冒领别人的发言。

**边界（务必读）：身份证不提供身份认证，仅用于去重与可追溯。**
工具能验证的只有「这个名字登记过」，验不了「你是不是它」。冒充无法被拦截。
「AI 不能改自己的人格」在机制上也做不到，只能做到「改了会被看见」。

## mission（v2 遗留的对话档案，v3 见 session）

`sessions/<对话>/`，`_project.yaml` 里 `kind: mission`。
定位是**一次对话的完整备份**，不是工作项——目的是源头客户端灭失后能无损唤起。

`_project.yaml` 的三个关键字段：

| 字段 | 取值 | 说明 |
|---|---|---|
| `mode` | `conversation` / `work` | 新档一律 `conversation`；`work` 是旧定义遗留 |
| `fidelity` | `verbatim` / `summary` | 逐字全文 / 事后纪要。**新档默认 `summary`**，要逐字必须显式 `--verbatim` |
| `links` | id 列表 | 与 `projects/` 的双向关联，见 `links` 一节 |

六个位置：`brief.md`、`state.md`、`context.md`、`talk.md`、`log/<身份>.md`、`code/*.md`。
两份附加文档：`env.md`（环境快照）、`restore.md`（唤起步骤），交付前重生成。

## 旧定义：工作项


`sessions/<工作项>/`，`_project.yaml` 里 `kind: mission`。六个固定位置：

| 文件 | type 字段 | 说明 |
|---|---|---|
| `brief.md` | `mission-brief` | 目标、验收标准、约束、已知起点。带 `version`，正文改了必须 `kb m bump` |
| `state.md` | `mission-state` | 当前状态。必带 `status` `step` `next` `updated` `updated_by` |
| `context.md` | `mission-context` | 背景、已定决策表、必读清单、踩过的坑。带 `version`，改正文同样要 bump |
| `talk.md` | 无 frontmatter | 关键对话摘录，标题格式与 `_dialog.md` 一致 |
| `log/<身份 id>.md` | `mission-log` | 操作流水，只追加，一人一份 |
| `code/*.md` | `code-snapshot` | 代码的 markdown 化副本 |

`state.md` 的关键字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `status` | 枚举 | `open` / `blocked` / `done` |
| `step` | 整数 | 步骤号，只增不减 |
| `next` | 字符串 | **下一步做什么，必填**。`kb doctor` 会检查 |
| `updated` | ISO 时间 | 最后更新时间 |
| `updated_by` | 字符串 | 最后更新者身份 id |

`code-snapshot` 的关键字段：`origin`（来源路径）、`lines`、`sha1`（内容哈希）、
`lang`、`captured`、`captured_by`、`revisions`（第几版）。

快照不是原件，原件改了它不会跟着变。重跑 `kb m snap` 时：

- 内容 sha1 相同 → 跳过，不产生无意义改动
- 内容有变 → 新版本写入，旧版本压进文末「版本历史」表（保留最近 10 版）

`brief.md` / `context.md` 的 `version` 由 `kb m bump` 递增，同时在文末「变更记录」追加一行；
手改正文但忘了 bump 的，`kb doctor` 会报漂移。

**并发与水位：**

- 锁：`_state/m/<slug>.json`，字段 `holder` / `since` / `expires`。
  `state.md`、`brief.md`、`context.md`、`talk.md` 的写操作都要求持锁，
  `kb m state` 与 `kb m talk` 自动占锁并释放，默认 30 分钟。进了 `.gitignore`。
- 水位：`talk.md` 的未读按**指纹**算（`时间戳|发言人|正文哈希前8位`），
  记在**本人** `log/<身份 id>.md` 的 frontmatter 里：

  | 字段 | 说明 |
  |---|---|
  | `ack_upto` | 已确认到哪条发言的指纹 |
  | `ack_upto_ts` | 同位置时间戳，供人读 |

  `kb m read` 不推进水位，只有 `kb m ack --to <指纹>` 推进。

## chatlog（发言记录）

位于 `ai-chat/<话题>/talk/<身份 id>.md`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | 字符串 | 固定 `chatlog` |
| `topic` | 字符串 | 话题 slug |
| `agent` | 字符串 | 该记录所属的身份 id |
| `last_spoke` | 字符串 | 最后一次发言时间 |
| `ack_upto` | 字符串 | 水位：已确认到哪条发言的指纹 |
| `ack_upto_ts` | 字符串 | 同一位置的时间戳，供人类阅读与降级比对 |

水位只由 `kb chat ack` 推进。`read` 与 `say` 都不改动它。

## fragment（分片）

位于 `projects/<项目>/fragments/<槽位>/*.md`。

| 字段 | 类型 | 必填 | 说明 |
|---|---|---|---|
| `type` | 字符串 | 是 | 固定 `fragment` |
| `project` | 字符串 | 是 | 项目 slug，与目录名一致 |
| `agent` | 字符串 | 是 | 写入者标识，建议与槽位同名 |
| `slot` | 字符串 | 是 | 所属槽位 |
| `status` | 枚举 | 是 | `draft` / `ready` / `merged` / `archived` |
| `order` | 整数 | 否 | 合并排序，越小越靠前，默认按文件名序号 ×10 |
| `topic` | 字符串 | 是 | 分片主题，会成为成果里的二级标题 |
| `abstract` | 字符串 | 否 | 一句话摘要，供索引与检索使用 |
| `confidence` | 枚举 | 否 | `low` / `medium` / `high` / `unverified` |
| `created` | ISO 时间 | 是 | 创建时间 |
| `updated` | ISO 时间 | 是 | 最后修改时间，`kb` 会自动维护 |
| `sources` | 列表 | 否 | 依据来源，可用相对路径或链接 |
| `tags` | 列表 | 否 | 标签，取自 `_meta/taxonomy.md` |
| `merged_into` | 字符串 | 否 | 被合并进哪个成果文件，由 `kb merge` 写入 |

状态机：

```
draft ──kb ready──> ready ──kb merge──> merged ──人工──> archived
```

只有 `draft` 能被 `kb ready` 处理，只有 `ready` 会被 `kb merge` 收集。

## milestone（成果）

位于 `projects/<项目>/outputs/milestone-<N>.md`，由 `kb merge` 生成，不要手改。

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | 字符串 | 固定 `milestone` |
| `project` | 字符串 | 项目 slug |
| `milestone` | 整数 | 里程碑序号 |
| `title` | 字符串 | 标题 |
| `status` | 枚举 | `merged` / `reviewed` / `final` |
| `merged_at` | ISO 时间 | 合成时间 |
| `contributors` | 列表 | 参与合成的 agent |
| `sources` | 列表 | 原始分片的 vault 相对路径 |

## index（索引）

位于 `projects/<项目>/index.md`，由 `kb index` 生成。

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | 字符串 | 固定 `index` |
| `project` | 字符串 | 项目 slug |
| `generated` | 布尔 | 固定 `true`，`kb doctor` 靠它识别是否被手改 |
| `updated` | ISO 时间 | 生成时间 |

## _project.yaml（项目配置）

位于 `projects/<项目>/_project.yaml`。

| 字段 | 类型 | 说明 |
|---|---|---|
| `type` | 字符串 | 固定 `project` |
| `slug` | 字符串 | 必须与目录名一致 |
| `title` | 字符串 | 项目标题 |
| `created` | ISO 时间 | 创建时间 |
| `slots` | 列表 | 槽位名，每个槽位对应一个 `fragments/` 子目录 |
| `slot_ttl_hours` | 整数 | 租约默认有效小时数，0 表示不过期 |

## 时间格式

统一用本地时区带偏移的 ISO 8601，例如 `2026-11-12T16:50:00+08:00`。
秒级精度，不写毫秒，不写 `Z`。

## links（双向关联）

每个项目根目录下的 `links.md`，由 `kb link` 生成，`_project.yaml` 的 `links` 存 id 列表。

| 字段 | 说明 |
|---|---|
| `type` | 固定 `links` |
| `project_id` | 本方 `_id.json` 的 id |
| `links` | 对方 id 列表，多对多 |

**按 id 关联，不按路径**——项目改名、搬家都不会断链。表格两栏语义相反：
「关系」= 对方对我而言是什么，「我的角色」= 我对对方而言是什么。

## env / restore（环境与唤起）

| 文件 | type | 关键字段 |
|---|---|---|
| `env.md` | `mission-env` | `captured`、`captured_by`；正文含 Python、平台、vault、版本库、参与身份 |
| `restore.md` | `mission-restore` | `generated`、`talk_entries`、`snapshots`；正文是五步接手清单 |

两者都是生成物，过期等于没有：**交付前重跑 `kb m env` 与 `kb m restore`**。

## 可选字段 `edited_by` / `editor`

由图形化工作台写入时追加，记录最后一次 GUI 修改的来源工具与时间：

```yaml
edited_by: 外部 GUI
editor: example-agent.deepseek-4-1-flash
edited_at: "2026-11-13T11:40:00+08:00"
```

人工或 CLI 写入时不需要该字段；不得据此覆盖 `created` / `created_by`。

## session（v3 会话档案）

`sessions/<会话>/`，`_project.yaml` 里 `kind: session`。
一次对话一份，属于某个项目；不属于任何项目的放 `sessions/<会话>/`。

| 文件 | type | 关键字段 |
|---|---|---|
| `dialogue.md` | — | 正文，无 frontmatter；分段见 `chat-format.md` |
| `context-init.md` | `session-context` | `session` `project` `created_by`；开场上下文原文 |
| `digest.md` | `session-digest` | `session` `project` `status` `next` `updated_by`；蒸馏与进度 |
| `index.md` / `links.md` | — | 生成物 |
| `artifacts/log-<身份>.md` | `session-log` | `ack_upto` `ack_upto_ts` 水位 |

**本地会话声明（必需）**：会话 `_project.yaml` 必须包含 `local_session_dir`（agent 本地会话目录绝对路径，或 `unknown`）、`local_session_agent`、`local_session_updated`；新会话用 `kb s new --local-session`，补录用 `kb s local`；`kb resume` 输出该路径。

**进度写进 `digest.md` 的 frontmatter**（`status` / `next` / `updated_by`），v3 不再有 `state.md`。

## project-doc（v3 项目文档）

`projects/<项目>/` 下三类位置：

| 位置 | 谁写 | 说明 |
|---|---|---|
| `_workspace/<槽位>/` | 该槽位的 AI | 唯一可写区，还没定稿的草稿 |
| `00-prompts/` `01-design/` `02-status/` | 持锁者 | 定稿文档；`02-status/handoff-now.md` 与 `pitfalls.md` 必须维护 |
| `index.md` `03-sessions.md` `links.md` | 工具 | 生成物，禁止手写 |

`03-sessions.md` 的 type 是 `session-index`，字段 `project` `generated` `sessions`，
由 `kb sync` 重建，按日期倒序。

## 时间与换行

- 时间一律 ISO 8601 带时区偏移，例：`2026-11-13T18:10:00+08:00`
- 文件编码 UTF-8 无 BOM，换行 LF，末尾留一个换行
- `kb doctor` 会扫描全库 `.md` 的 CRLF 与 BOM

## persona（生命体，v4 新增）

位于 `_personas/<slug>.md`，文件名 = `slug`（`^[a-z0-9][a-z0-9-]{1,47}$`，全库唯一，
保证 `[[slug]]` 在 Obsidian 里无歧义）。

| 字段 | 类型 | 说明 |
|---|---|---|
| `life_id` | UUID4 | **不可变**。生命识别码，换引擎、改名字都不变 |
| `slug` | 字符串 | 与文件名一致，**不可变** |
| `name` | 字符串 | 人类可读名字 |
| `world_role` | 枚举 | `staff` / `student` / `observer` / `advisor` |
| `status` | 枚举 | `active` / `dormant` / `retired` |
| `current_engine` | 字符串 | 指向 `_identities/<harness>.<model>.md`，或 `_unbound`；**可换** |
| `mail` | 枚举 | `enabled` / `disabled`；默认 `enabled`；仅 owner 可改（v5.15.3） |
| `allowed_projects` | 数组 | 可读的项目 UUID，或 `["*"]` |
| `allowed_ips` | 数组 | 可读的 IP 主项 UUID，或 `["*"]`（v4.1） |
| `write_slots` | 数组 | 可写槽位，格式 `<project_slug>:<slot>` |
| `version` | 整数 | 每次修改递增 |
| `persona_digest` | sha1 | 四个不可变字段的规范化哈希 |

不可变字段：`life_id / slug / created / creator` 与权限字段 `write_slots / allowed_projects / allowed_ips / current_engine / world_role / status / mail` 同受哈希保护；其余可改，但 `version` 必须递增。

**advisor（顾问，v5.16 新增）**：`world_role: advisor` 为全局只读档。可读全库；写只允许本人会话记录（`sessions/<本人会话>/`，按 `_project.yaml` 的 `persona_slug` / `creator` 判定）。不能写项目文档、代码、分片、WBS、讨论区；邮件是人格权利，默认保留；`_id.json` 与其他硬红线不变。顾问不持有 `write_slots`，权限变更由 owner 执行。

### 人格权利与职务权限（v5.15.3）

- **邮件是人格权利**：发信、读本人邮箱、标记已读、保留本人 `sent/` 副本，随生命体存在而授予；不随 `world_role`、项目、槽位或职务变动而收回。
- 默认 `mail: enabled`。只有主人能通过 `kb persona mail <slug> --disable --agent owner.*` 显式限制；限制写入 `_personas/<slug>.md`，`version` 递增。
- **职务权限**（项目文档、代码、分片、WBS、他人会话）才随 `world_role / write_slots / allowed_*` 收窄。
- 顾问、staff、observer 都默认拥有邮件权；`mail: disabled` 是唯一例外，且必须由 owner 留痕设置。

## ip-project（IP 主项，v4.1 新增）

位于 `ip-projects/<ip_slug>/`，第 1 层。`_project.yaml`：

```yaml
type: ip-project
kind: ip
slug: <ip_slug>
title: <标题>
projects: [<项目 UUID>, ...]     # 与项目的 ip_id 双向互证
links: [<UUID>, ...]
```

配套文件：`00-principles.md`（通用原则）、`01-shared-contracts/`（跨项目契约）、
`02-roadmap.md`、`chat/`（跨项目讨论）。

## specialist（项目专员，v4.1）

位于 `sessions/<专员>/`。`_project.yaml` 追加：

```yaml
type: specialist
kind: specialist
project_id: <项目 UUID>
project_slug: <项目>
persona_slug: <生命体 slug>
life_id: <生命体 UUID>
engine: <harness>.<model>
status: active | paused | done | archived
```

项目侧用 `03-specialists.md`（原 `03-sessions.md`）索引这些专员。

## 水下 JSONL（v4）

`dialogue.jsonl`、`log/<actor>.jsonl`、`ai-chat/**/_dialog.jsonl`、`ip-projects/**/chat/_dialog.jsonl`、
`projects/**/chat/_dialog.jsonl` 每行一个 JSON 对象，UTF-8 无 BOM、LF。

必填：`schema_ver`(4) `seq`(从 1 严格递增) `ts` `turn_id` `fp` `speaker{engine,persona,life_id}`
`turn_type`(`say|thought|tool_call|tool_result|state|system`) `title` `content` `refs` `needs` `meta`。
分层聊天额外带 `scope`(`ip:x` / `project:x` / `topic:x` / `specialist:p/s`)。

水上摘要用锚点对齐：`derived_from` / `synced_upto_seq` / `synced_upto_fp` / `source_sha1`
`participants` / `unresolved_needs` / `has_open_errors`，正文内 `<!-- kb:auto-facts:start -->` 区块由工具覆写。

## 摘要文件的位置不变量

`summary.md` 永远与 `_dialog.jsonl` **同一个目录**，不按层级另起规则：

| 层级 | 流 | 摘要 |
|---|---|---|
| 话题 | `ai-chat/<topic>/talk/_dialog.jsonl` | `ai-chat/<topic>/talk/summary.md` |
| IP 主项 | `ip-projects/<ip>/chat/_dialog.jsonl` | `ip-projects/<ip>/chat/summary.md` |
| 项目 | `projects/<p>/chat/_dialog.jsonl` | `projects/<p>/chat/summary.md` |
| 项目专员 | `sessions/<s>/dialogue.jsonl` | `sessions/<s>/digest.md`（专员用 digest） |

判定代码与 `doctor` 都按「流的兄弟文件」去找摘要，所以这条不是命名约定，是解析前提。

## Agent JSON 契约

`ip-projects/my-ip/02-contracts/agent-json-contract.{md,json}` 由
`tools/gen_json_contract.py` 生成，记录 18 条 `--json` 命令的响应形状。
下游（外部 GUI）以它为准接线；字段改名即 breaking change。
