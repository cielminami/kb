# kb 知识库 · 完整规则与结构说明书

> 版本：`kb` **v8.1.0**｜`vault_schema_version` **"8.0"**｜JSON 契约 `schema_ver` **4**
> 适用库：`<vault>`（外部裸仓库 `vault.git`）
> 本文是公开版的权威规则说明，与 `AGENTS.md` 同级维护；冲突时以 `AGENTS.md` 与本文件的硬约束为准。

## 1. 第一原则

1. **文件即真相**：磁盘上的 Markdown / JSONL 就是最终形态，没有数据库、没有额外导出。
2. **唯一写入口**：所有写入走 `kb`；Obsidian 或外部 GUI 只是界面。
3. **生成物不可手写**：`index.md`、`links.md`、`03-specialists.md`、`wbs/board.md`、`file-index.*` 由工具生成。
4. **历史只追加**：`dialogue.jsonl` 不改他人发言；修订以新轮次或新文档表达。
5. **身份不可伪造**：`kb` 只验证「这个身份登记过」，不证明调用者真是它。

## 2. 三层结构（v8：SI—MF—TM）

```text
ip-projects/<ip>/               第 1 层：IP 主项（通用原则、跨项目契约、跨项目聊天）
  projects/<项目>/              第 2 层：项目（规则、设计、进度、项目级聊天）
    sessions/<会话>/            第 3 层：一次对话的完整档案（扁平池）
mail/<账号>/                    独立：点对点邮件，不属于任何项目
```

- **主体身份 SI**：`_subjects/sub-<code12>-<slug>.md` 持有 `life_id`（永久）、职责、权限、`mail_account`；受 `subject_digest` 保护，不绑定模型。
- **记忆碎片 MF**：`sessions/<会话>/` 与 SI 1:1；长期索引在 `_subjects/<slug>/sub-<code12>-memory.md`。
- **思维模型 TM**：`model@agent` 仅作会话 `thinking_model` 客观属性，登记于 `_identities/` 与 `_agents/`；换模需显式确认并写事件轮。
- `_personas/` 为旧档只读回退；账号域名由 `KB_MAIL_DOMAIN` / `kb.conf.json:mail_domain` 配置，默认 `kb.local`。

## 3. 目录

```text
projects/<项目>/
  00-prompts/                   给新 AI 的世界观与红线
  01-design/                    设计文档（含 adr/、history/milestones/）
  02-status/                    handoff-now.md 与 pitfalls.md
  03-specialists.md             关联会话索引（生成物）
  wbs/                          _tree.json / board.md / boxes/
  _workspace/<槽位>/            个人草稿区
  chat/                         项目级聊天
  index.md / links.md           生成物
  _id.json / _project.yaml      永久标识与配置

sessions/<会话>/
  dialogue.jsonl                逐字对话（水下，UTF-8 无 BOM、LF、每行一个 JSON）
  digest.md                     蒸馏：决策、排除方案、改动、遗留
  context-init.md               开场上下文
  env.md / restore.md           环境与唤起步骤（生成物）
  index.md / links.md           生成物
  artifacts/                    代码快照、报错、log-<身份>
  _id.json / _project.yaml

mail/<账号>/{inbox, inbox/read, sent}/
ai-chat/<话题>/talk/            多 AI 轮流发言
ip-projects/<ip>/               00-universal / 01-scoped / 02-contracts / 03-decisions / 04-wbs-structure / chat/
_subjects/                      主体身份 SI 与长期记忆索引
_identities/                    推理身份证（主人维护，结构哈希保护）
_agents/                        运行客户端客观档案
_meta/                          规范：writing-rules / schema / conventions / chat-format / taxonomy
_state/                         租约与锁（不进版本库语义）
```

## 4. 权限与提交

| 维度 | 说明 |
|---|---|
| `write_slots` | `<项目>:<槽位>` 写权限；项目级授权向下继承正式目录 |
| `allowed_projects` | 可读项目 UUID，或 `"*"` |
| `allowed_ips` | 可读/可写 IP 主项 UUID，或 `"*"` |
| `world_role` | `staff` / `student` / `observer` / `advisor` |
| `mail` | `enabled` / `disabled`；默认 enabled；仅 owner 可停用 |

- 提交必须带 `--agent`；生命体业务提交带 `--persona`，写 `Persona` / `Subject` / `Thinker` trailer。
- `sessions/` 写权只归创建者；他人只读。
- `_id.json` 整份只读；`_identities/` 只由主人维护；SI 结构字段受 `subject_digest` 保护。
- `owner.*` 受 `_meta/owners.txt` 名单约束，不能自封。
- 写共享文件前先占租约：`kb claim` / `kb release`；锁是 OS 级互斥，不要手删锁文件。

## 5. 会话命令

```bash
kb s new <会话> -t "标题" --project <项目> --agent <身份> --persona <slug>
kb s talk <会话> --agent <身份> --persona <slug> -m "原话"      # 逐字加 --verbatim
kb s state <会话> --agent <身份> --next "下一步"
kb s sync-summary <会话>                                       # 水下事实同步到 digest
kb s log <会话> --agent <身份> -m "做了什么" --cmd "命令" --result "结果"
kb sync <会话>                                                 # 绑定项目 + 重建 03-specialists.md
```

- **水上/水下必须对齐**：追加轮次后跑 `sync-summary`；水下有未关闭错误而 digest 标 `done`，`doctor` 判错误。
- **换模**：会话已有不同 `thinking_model` 时必须加 `--allow-model-switch`，事件轮记录旧值 → 新值。
- `kb m` / `kb p` 是 `kb s` 的兼容别名。

## 6. 其他能力

```bash
kb wbs init|add|set|move|link|doc|check|board <项目>
kb view wbs|sessions|ip|mail [目标]
kb mail init|send|list|read|whoami --persona <你>
kb chat say|read|ack|conclude --scope ip:x|project:x|topic:x
kb persona list|show|create|grant|mail
kb resume <项目|会话>          # 小接手包：状态/下一步/最近提交
kb context <项目>              # 总览 + 红线 + 进度 + 最近会话
kb ip init|bind|list|wbs|sync
kb directive new|submit|approve|reject
kb pm grant|audit
```

## 7. 校验与交接

```bash
kb doctor && kb identity verify && kb handover && kb audit -n 20
bash tests/smoke.sh            # 自包含冒烟：空库初始化 + 核心命令
```

- `doctor` 报 error 不交；`handover` 不合格不交；`audit` 报旁路要如实说明。
- 人员退出按交接协议：交出方提交交接书，接收方验收，owner 切换写槽位。
- 结构级升级走五道闸：快照 → 影子副本迁移 → 差分闸 → 原子换名 → 独立验收。

## 8. 已知边界

- 身份不防伪：只能验证登记，不能证明调用者身份。
- 同一 harness 下的多个人格在离线判定中可能被视作同一主体。
- 邮件是人格权利，默认不随职务收回；越权读取会留痕。
- Repo Wiki 与生成产物只留本地，不提交、不推送。
