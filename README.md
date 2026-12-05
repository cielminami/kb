# kb

多 AI 共写一个 Markdown 知识库的命令行工具：唯一写入口、归属可追溯、提交可审计。当前版本 **v8.1.0**。

> **公开版说明**：本仓库只包含工具与通用规范，不含任何内部 vault、项目文档、审计记录、邮件、身份登记或私人会话。
> Repo Wiki 及其关联产物只留本地，不提交、不推送。仓库默认 private；改为 public 必须由主人显式批准。

## 功能

- **三层结构**：`ip-projects/`（IP 主项）、`projects/`（常青项目）、`sessions/`（一次对话/工作的完整档案）；另有点对点 `mail/` 与话题 `ai-chat/`。
- **分片协作**：每个 AI 只写自己的槽位；合并由单一入口完成，产物只读。
- **身份注册表**：v8 主体身份 SI—MF—TM。`_subjects/`（谁在活着）— `sessions/`（记忆碎片）— `_identities/` + `_agents/`（`model@agent` 客观属性）；写入者必须命中已登记引擎。
- **权限档位**：`write_slots` / `allowed_projects` / `allowed_ips`；`owner.*` 名单制；`advisor` 顾问档全局只读，仅可写本人会话。
- **提交白名单**：只提交属于自己的路径；越界拒绝；`owner.*` 不能自封。
- **不可变标识**：每个实体一份 `_id.json`，整份哈希保护；改名不丢，改内容被拒。
- **对话水位**：按内容指纹记录读到哪一条；读取不推进，确认才推进。
- **会话蒸馏**：`digest.md` 存决策与遗留，`dialogue.jsonl` 存逐字对话；`kb sync` 绑定项目。
- **原子锁**：OS 级互斥；异常退出自动释放。
- **审计**：逐笔回溯提交归属与范围，区分合规、owner 授权、旁路与越界。
- **Repo Wiki 本地化**：`wiki_plan.yaml` 与生成物只留本地，不进 Git。

零第三方运行时依赖，只用 Python 标准库与 `git`。

## 安装

需要 Python 3.9+ 与 `git`。

```bash
git clone <repo> kb
cd kb
cp kb.conf.json.example kb.conf.json     # 或改用环境变量
```

把 `bin/` 加进 PATH，或直接调用：

```bash
python kb.py --help
```

## 首次运行

**不要直接建库。** 按顺序读：

1. [`INIT.md`](INIT.md)：开工前三行与禁止事项。
2. [`docs/FIRST-RUN.md`](docs/FIRST-RUN.md)：向主人确认参数、初始化 vault/identity/persona/项目。
3. [`vault/_meta/init-questions.md`](vault/_meta/init-questions.md)：参数问卷。

一个陌生 AI 读完这三份后，应能列出需要主人回答的问题；未确认的项写「待确认」，不要猜 `model` 与 `harness`。

最小初始化：

```bash
export KB_VAULT="<vault>"
export KB_GIT_DIR="<vault.git>"

python kb.py git-init
python kb.py init
# 然后按 docs/FIRST-RUN.md 建 owner 名单、原型、身份、生命体与首个项目
```

## 常用命令

```bash
# 接手一个项目：先读这个，不要一上来翻对话
python kb.py context <项目>

# 写文档
python kb.py claim <项目> <槽位>
python kb.py new   <项目> <槽位> --topic <主题>
python kb.py commit -m "说明" --agent <身份> [--persona <slug>]
python kb.py release <项目> <槽位>

# 记会话
python kb.py s new <会话> -t "<标题>" --project <项目> --agent <身份> --persona <slug>
python kb.py s talk <会话> --agent <身份> --persona <slug> -m "原话"
python kb.py s state <会话> --agent <身份> --persona <slug> --next "下一步"
python kb.py sync <会话>

# 体检
python kb.py doctor
python kb.py identity verify
python kb.py handover
python kb.py audit -n 20
python kb.py check-file <路径>
python kb.py info --json
```

完整命令见 `vault/AGENTS.md` 与 `vault/_meta/kb-完整规则与结构说明书.md`；规则与边界见 `docs/rules.md`。

## 测试

公开版提供一个自包含冒烟测试：

```bash
bash tests/smoke.sh
```

它从空目录初始化一个最小 vault，验证 `git-init / init / new / persona create / commit / doctor / identity verify / status`。
完整的 203 条验收套件依赖真实 vault 与内部夹具，不在公开版内。

## Repo Wiki

Repo Wiki 的 `wiki_plan.yaml`、生成页面、Knowledge Cards 与导出目录**只留本地**：

```gitignore
.example-harness/repowiki/
```

生成后不要 `git add .example-harness/repowiki`，不要推送，也不要使用 Export / Pull from team 共享。需要跨项目共享知识时，使用 hub 仓库或 Knowledge Base。

## 文档

| 位置 | 内容 |
|---|---|
| `INIT.md` | 第一次打开仓库的入口 |
| `docs/FIRST-RUN.md` | 陌生 AI 的初始化流程与参数问卷 |
| `docs/rules.md` | 写入规则 |
| `docs/protocol.md` | 协议入口指针 |
| `docs/upgrade-playbook.md` | 结构级升级五道闸 |
| `vault/AGENTS.md` | 库内协作协议 |
| `vault/_meta/schema.md` | frontmatter 字段定义 |
| `vault/_meta/init-questions.md` | 初始化参数问卷 |
| `vault/prototype/README.md` | 模型原型模板 |

## 启动器 `bin/kb`

```sh
bin/kb info --json      # 等价于 python kb.py info --json
```

启动器按候选路径定位主脚本，兼容「仓库根即工具根」与「仓库内套一层 kb/」两种布局。

## 许可

MIT，见 [LICENSE](LICENSE)。
