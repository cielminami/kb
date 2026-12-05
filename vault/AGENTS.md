# AGENTS.md · 本仓库的协作协议（v8.1.0）

写给要在这里读写的 AI。人类使用者也建议读一遍。

## 这是什么

纯 Markdown 的多 AI 共写知识库。**写入口只有一个：`kb` 命令**。
Obsidian 与外部 GUI 都只是界面，不参与写入链路。

本仓库是公开版：只包含工具与通用规范，不携带任何内部 vault、项目、邮件或身份数据。
内部开发仓与公开导出仓分离；公开推送必须由主人显式批准。

## 开场指令

把下面这段原样贴给新来的 AI：

```
库：<vault 路径>
1. 读 AGENTS.md 全文；在 `_subjects/` 找到你的主体身份（迁移期兼容 `_personas/`），确认 life_id 与槽位，找不到就问，不要自己编
2. 跑 kb context <项目> 拿接手上下文（不是先翻历史）
3. 写共享文件前看锁：有别人持锁就等，别 --force
4. 没有会话档案就 kb s new 建一个，做完 kb sync 绑定项目
开工前回三行：你的人格 slug + life_id、接手的项目或会话、你的第一步。
```

**为什么先回三行**：同时验证身份读到了、目标找对了、下一步想清楚了。缺任何一行就动手，
通常半小时后才发现方向错了——而那时已经写过好几个文件。

## 三层结构（v8：SI—MF—TM）

```
ip-projects/<ip>/            第 1 层：IP 主项。通用原则、跨项目契约、跨项目聊天
  projects/<项目>/           第 2 层：项目。项目规则、设计、进度、项目级聊天
    sessions/<会话>/         第 3 层：一次对话的完整档案（扁平，不嵌在项目下）
mail/<人格>@<harness>.<domain>/ 独立：点对点邮件，不属于任何项目
```

- **旧布局已下线**：会话统一在 `sessions/`；旧会话布局与迁移命令已移除。`kb m ...` 与 `kb p ...` 仍等价于 `kb s ...`。
- **项目索引**是 `03-specialists.md`（由 `kb sync` 生成）。
- **聊天分三级**：`ip-projects/<ip>/chat/`、`projects/<项目>/chat/`、`ai-chat/<话题>/talk/`，
  用 `kb chat say --scope ip:<x>|project:<x>|topic:<x>`；读侧同样支持 `--scope`。
- **主体身份 SI**：`_subjects/sub-<code12>-<slug>.md` 记「谁在活着」（`life_id` 永久），持有职责、权限、邮箱与 `mail_account`；`_personas/` 为旧档只读回退。
- **记忆碎片 MF**：`sessions/<session>/` 与 SI 1:1，长期索引在 `_subjects/<slug>/sub-<code12>-memory.md`。
- **本地会话声明**：每个会话 `_project.yaml` 必须写 `local_session_dir`（agent 本地会话目录绝对路径，或 `unknown`）、`local_session_agent`、`local_session_updated`；新会话用 `--local-session`，补录用 `kb s local`；`kb resume` 会显示该路径。
- **思维模型 TM**：`model@agent` 仅作会话 `thinking_model` 客观属性，登记于 `_identities/` 与 `_agents/`。
- **顾问档**：`world_role: advisor` 为全局只读，仅可写本人名下会话记录；邮件属独立人格权利，默认保留（仅 owner 可通过 `kb persona mail <slug> --disable` 停用）。
- **没有 IP 归属的项目**：`ip_id` / `ip_slug` 为 null，其余机制不变。

## 水上 / 水下

1. **水上**：`projects/`、`_subjects/`、digest/summary，纯 Markdown + `[[纯文件名]]`。
2. **水下**：`sessions/` 的 `dialogue.jsonl`、`ai-chat/*/talk/_dialog.jsonl`，UTF-8 无 BOM、LF、每行一个 JSON。
   **不要用 Obsidian 编辑水下文件**，读它用 `kb m read` / `kb chat read`。

## 目录

```
projects/<项目>/
  00-prompts/                   给新 AI 的世界观与代码红线
  01-design/                    技术文档，可建子目录（含 adr/）
  02-status/                    handoff-now.md（做到哪、下一步）与 pitfalls.md（坑）
  03-specialists.md             关联会话索引（生成物）
  wbs/                          _tree.json / board.md / boxes/（工作分解树）
  _workspace/<槽位>/            个人草稿工作区（授权项目正式目录可按写入域继承直接写）
  chat/                         项目级聊天
  index.md / links.md           生成物
  _id.json / _project.yaml      永久标识与配置
ip-projects/<IP>/               00-universal / 01-scoped / 02-contracts / 03-decisions / 04-wbs-structure / chat/
prototype/<model>.md            模型能力与消耗的唯一事实源
sessions/<会话>/
  dialogue.jsonl                逐字对话（水下）
  digest.md                     蒸馏：决策、排除的方案、改动、遗留
  context-init.md               开场上下文
  artifacts/                    代码快照、报错、log-<身份>.md
  env.md / restore.md / index.md / links.md
  _id.json / _project.yaml
mail/<人格>@<harness>.<domain>/   inbox/ · inbox/read/ · sent/
_subjects/sub-<code12>-<slug>.md  主体身份（life_id、职责、权限、mail_account）
_subjects/<slug>/sub-<code12>-memory.md  长期记忆索引（MF 入口）
_agents/<agent>.md              运行客户端客观档案
_personas/<slug>.md             迁移期旧档（双读回退）
_identities/                    推理身份证，主人维护（只读，结构字段受哈希保护）
_meta/                          规范：writing-rules / schema / conventions / chat-format / taxonomy
_state/                         租约与锁，不进版本库
ai-chat/<话题>/                 多 AI 轮流说话，不是项目
archive/                        已完结
```

**怎么选**：有交付物、要给后来者复用 → `projects/`；只是「这次对话发生过什么」 → `sessions/`。
每个项目必须有 `02-status/handoff-now.md`。

## 八条铁律

1. **只写自己的区域。** 获得项目写权后，`00-prompts/`、`01-design/`、`02-status/`、`wbs/`、`chat/` 可按写入域继承直接写；`_workspace/<其他槽位>/` 与本人会话之外的内容不可改写；本人邮箱独立保留。
2. **不碰生成物。** `index.md`、`links.md`、`03-specialists.md`、`wbs/board.md`、`agent-json-contract.*`、`file-index.*` 由工具生成，手改必被覆盖。
3. **不动别人的东西。** 有意见写进自己的槽位，用 `[[链接]]` 指向对方，合并由单一入口做。
4. **写前先占租约。** `kb claim <项目> <槽位>`，完事 `kb release`；过期会被收回。
   锁是 OS 级互斥（Windows `msvcrt` / POSIX `flock`），不要手删锁文件绕过。
5. **对话只追加。** `dialogue.jsonl` 里不要改别人说过的话。
6. **不动 `_id.json`。** 整份哈希保护，改 `created` 也拒；删除需 `--allow-id-removal`（仅 owner）。
7. **身份结构字段不可改。** `_identities/` 只由主人维护。`_subjects/` 中 `life_id` / `slug` / `created` / `creator` / `write_slots` / `allowed_projects` / `allowed_ips` / `world_role` / `status` / `mail` / `mail_account` 受 `subject_digest` 保护；SI 不持有 `current_engine`，思维模型只写在会话 `thinking_model`。扩权与停用邮箱仅 `owner.*` 可执行。
8. **只用已注册身份发言。** `--agent` 必须命中登记引擎（别名自动归一，如 `example-agent` ⇄ `example-model@example-agent`）。

## 写入门禁

| 操作 | 要求 |
|---|---|
| 普通提交 | `kb commit -m ... --agent <你> --persona <slug>`（生命体业务提交优先带 `--persona`，写双 trailer）；`sessions/` 仅创建者本人可写，他人只读 |
| 改 WBS | 不带 `--persona` 时须在本项目 `slots` 内；带 `--persona` 时须持有本项目写权；`owner.*` 直通 |
| 跨域 / 删标识 / 改身份字段 | 仅 `owner.*`，且必须在 `_meta/owners.txt` 名单里 |
| 主人在 GUI 直接操作 | 用 `--agent owner.gui`（已登记，无需 `--persona`） |
| 单文件编辑 | `kb commit --single-file <路径>`：必须本轮唯一改动且通过格式校验；硬拒 UTF-8 BOM、CRLF、`_identities/` 与 `_id.json` |
| 顾问（`advisor`） | 全局只读；仅可写本人名下会话记录，邮箱操作随本人 `mail` 权限保留 |
| 邮件（`mail/`） | 独立于职务；仅本人可读写/移入 `read/`；向他人 `inbox` 投递走 `kb mail send`，发送时自动封存双端 |

**生成物提交**：`kb index --commit` / `kb wbs board --commit` 自带路径限定；手动用 `kb commit` 时带 `--path`，防止把工作区他人暂存文件一并扫入。

## 会话怎么开、怎么归档

```bash
kb s new 20261113-02-some-topic -t "标题" --agent <你>   # 逐字要加 --verbatim，默认 summary
kb s talk <会话> --agent <你> -m "原话"                  # 追加一轮；换 TM 加 --allow-model-switch
kb s state <会话> --agent <你> --next "下一步"           # 写进 digest 的 frontmatter
kb s sync-summary <会话>                                 # 把水下事实写进 digest 锚点
kb s log  <会话> --agent <你> -m "做了什么" --cmd "命令" --result "结果"
kb s ref  <项目> <会话>                                  # 绑定会话到项目
kb sync   <会话>                                        # 绑定主项目 + 重建 03-specialists.md
# kb m / kb p 是 kb s 的兼容别名，迁移期仍可用
```

- **水上/水下必须对齐**：水下加了轮次就要跑 `kb m sync-summary`，否则 `kb doctor` 报「滞后」；
  水下有未关闭错误而 digest 标 `done`，`doctor` 直接判**错误**。
- **保真度**：默认 `summary`；要声称逐字必须显式 `--verbatim`，并在回执里说清缺口。

## 其他能力

```bash
kb wbs init|add|set|move|link|unlink|doc|doc-patch|check|board <项目>   # 工作分解树（跨项目 move --to-project 需双签）
kb view wbs|sessions|ip|mail [目标]                                    # 确定性人读视图
kb mail init|send|list|read|whoami --persona <你>                     # 点对点邮件（发信自动封存双端）
kb chat say|read|ack|conclude --scope ip:x|project:x|topic:x           # 三级聊天
kb persona list|show|create|bind-engine|grant|mail                    # 生命体；mail 仅 owner 可 --enable/--disable
kb resume <项目|会话>                                                   # 小接手包（重启会话用）
kb ip init|bind|list|wbs|sync                                          # IP 主项与归属 WBS
kb directive new|submit|approve|reject                                 # 跨项目/IP 指令书
kb pm grant|audit                                                      # PM 权限
```

- 邮件正文较长或含代码块时用 `--body-file <路径>`，**不要用 `-m "..."`**（反引号会被 shell 解释）。
- 读信 = 移动到 `inbox/read/` 并写 `read_at`（带 `--agent` 时另写 `read_by`）。

## 接手先做什么

```bash
kb resume <项目|会话>                     # 小接手包：当前状态 + 下一步 + 最近提交
kb context <项目>                          # 总览 + 红线 + 进度 + 最近 2 次会话蒸馏 + 设计清单
kb context <项目> --sessions 5 --out ctx.md
```

不要一上来翻 `dialogue.jsonl`：先读 `context`，需要细节再回溯。

## 交接前自检

```bash
kb doctor && kb identity verify && kb handover && kb audit -n 20
bash tests/smoke.sh                      # 自包含冒烟：空库初始化 + 核心命令
```

**人员退出**另按 `_meta/ai-handover-protocol.md`：交出方提交交接书，接收方按 E4 判据验收，owner 在验收通过后才能切换写槽位与状态；没有交接书与回执的退出不算交接。

`handover` 报「不合格」就别交；`audit` 报「旁路」要如实说明，不要靠追认抹平。

## 不要做的事

- 不要用通用文件工具批量改 Markdown，走 `kb`（例外见「单文件编辑」）
- 不要在 `_workspace/` 下自建层级；不要把原始资料复制进文档，用链接引用
- 不要改 `.obsidian/` 配置；不要把摘要当逐字记录提交
- 不要读、移、删别人的邮件（`mail/` 按账号归属，越权会留痕）
- 不要在改动未验证时宣称完成——**假绿比失败更贵**
- 不要把内部数据同步到本仓库；内部开发与公开导出分离，公开推送需主人显式批准
- 不要用手写 `git commit` 绕过 `kb`；`audit` 追认只针对工具白名单缺口，不是洗白通道

## 结构级升级

跨目录搬移、格式重写不要就地改库，走 `docs/upgrade-playbook.md` 的五道闸：
快照 → 影子副本迁移 → 差分闸 → 原子换名 → 独立验收。
