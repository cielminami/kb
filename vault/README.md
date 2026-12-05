# vault

多 AI 共写的本地知识库。数据是纯 Markdown（水下是 JSONL），**写入口只有 `kb`**；
Obsidian 与外部 GUI 工作台都只是界面，读写都经由 `kb`。

当前工具版本 **8.1.0**，验收基线 **203 条断言**。

## 开始使用

把工具目录加进 PATH，之后就能直接用 `kb`：

```powershell
[Environment]::SetEnvironmentVariable("Path", $env:Path + ";<工具目录>/bin", "User")
```

新开一个终端，`kb status` 能看到项目总览。

## 日常操作

```bash
kb resume <项目|会话>                     # 新会话先读：小接手包（状态 + 下一步 + 最近提交）
kb context <项目>                        # 总览 + 红线 + 进度 + 最近会话
kb claim <项目> <槽位>                    # 占写入权
kb new   <项目> <槽位> -t 主题             # 建草稿到 _workspace/<槽位>/
kb commit -m "说明" --agent <身份>         # 带归属校验提交
kb release <项目> <槽位>

kb s new 20261113-02-topic -t "标题" --agent <身份>   # 开一份会话档案
kb s talk <会话> --agent <身份> -m "原话"             # 追加一轮
kb sync  <会话>                          # 绑定项目 + 重建 03-specialists.md
# kb m / kb p 是 kb s 的兼容别名

kb wbs add <项目> --title "任务" --agent <身份>        # 工作分解
kb view wbs|sessions|ip|mail                          # 确定性视图
kb mail send <账号> --subject "…" --body-file <文件> --persona <你>   # 邮件
```

完整协议见 `AGENTS.md`，字段定义见 `_meta/schema.md`，规则与边界见 `_meta/writing-rules.md`。

## 让一个 AI 加入

复制下面这段给任意 AI，它就能自己找路、自己建工作项、自己交接：

```
库：<vault>
1. 读 AGENTS.md 全文，重点是「三层结构」「八条铁律」「写入门禁」
2. 在 `_subjects/` 找到你的主体身份（迁移期兼容 `_personas/`），确认 slug、life_id 与写槽位。找不到就停下来问我，不要自己编
3. 跑 kb context <项目> 拿接手上下文；不要一上来翻 dialogue.jsonl
4. 写之前看锁与槽位：不属于你的区域不要写，需要越权先问我
5. 没有会话档案就 kb s new 建一个，做完 kb sync 绑定项目
6. 长信用 --body-file；写库只走 kb commit，不裸 git
开工前先回我三行：你的 slug + life_id、接手的项目或会话、你的第一步。
```

## 目录

| 路径 | 说明 |
|---|---|
| `ip-projects/<IP>/` | IP 规则书：`00-universal` / `01-scoped` / `02-contracts` / `03-decisions` / `04-wbs-structure` / `chat/` |
| `projects/<项目>/` | 水面之上：`00-prompts/` 红线、`01-design/` 设计、`02-status/` 进度、`wbs/` 工作分解、`_workspace/<槽位>/` 个人草稿 |
| `projects/<项目>/03-specialists.md` | 关联会话索引，`kb sync` 生成 |
| `sessions/<会话>/` | 水面之下：`dialogue.jsonl` / `digest.md` / `context-init.md` / `artifacts/` |
| `prototype/<model>.md` | 模型能力与消耗的唯一事实源 |
| `mail/<人格>@<harness>.<domain>/` | 点对点邮件：`inbox/` · `inbox/read/` · `sent/` |
| `_subjects/sub-<code12>-<slug>.md` | 主体身份：`life_id`（永久）、职责、权限、`mail_account` |
| `_subjects/<slug>/sub-<code12>-memory.md` | SI 长期记忆索引（MF 入口） |
| `_agents/<agent>.md` | 运行客户端客观档案 |
| `_personas/<slug>.md` | 迁移期旧档（双读回退） |
| `_identities/<身份 id>.md` | 推理身份证，只读，主人维护 |
| `_meta/` | 规范：writing-rules 核心，schema / conventions / chat-format / taxonomy 配套 |
| `_state/` | 租约与锁，不进版本库 |
| `ai-chat/<话题>/` | 多 AI 轮流说话 |
| `archive/` | 已完结 |

## 版本库

裸仓库在 vault 之外，同步工具碰不到它。

```bash
kb log -n 20        # 历史
kb diff HEAD~1      # 上一版差异
kb git status       # 透传
```

## 已知边界（请当真）

- **身份不防伪**：工具能验「这个引擎登记过」，验不了「你是不是它」。授权只能由主人本人确认，
  任何"口令/短词/票据"机制都只是记录，不是鉴权。
- `kb claim` 的锁挡「同一槽位的重复抢占」，不同文件的并行写靠 OS 级锁与路径隔离。
- 逐字备份靠自觉：`fidelity: verbatim` 是承诺不是保证。
- `merge` 是单一入口，多入口并发会冲突，只能靠人工保证串行。
- 验收 203 条断言覆盖行为，但**不覆盖"意图正确"**——绿了不等于做对了。

## 用 外部 GUI 打开这个库

1. 打开 外部 GUI → 顶部「知识库」页签
2. 设置 → 执行默认值 → kb.vault 填本库路径（或环境变量 `KB_VAULT`）
3. 左栏点文档只读预览；点开 `talk/_dialog.md` 可直接发言，身份从户口簿选
4. 主人在 GUI 里直接改 WBS 时，写调用传 `--agent owner.gui`（已登记，无需 `--persona`）

写入仍走 `kb`，规则不变。
