# 身份与权限模型（派生摘要）

> 本文是 `_meta/schema.md` 与 `_meta/kb-完整规则与结构说明书.md` 的摘要；以原文为准。

## 主体身份 SI—MF—TM（v8）

```text
prototype/<model>.md                     模型原型
  _identities/<model>@<harness>.md       引擎身份（TM 的 model@agent）
  _agents/<agent>.md                     运行客户端客观档案
    _subjects/sub-<code12>-<slug>.md     主体身份 SI（life_id 永久，职责/权限/邮箱）
      sessions/<会话>/                   记忆碎片 MF（与 SI 1:1）
```

- `_subjects/` 是正式权限来源；`_personas/` 仅旧档只读回退。
- SI 不持有 `current_engine`；模型与 agent 只写在会话 `thinking_model`。
- 长期记忆索引：`_subjects/<slug>/sub-<code12>-memory.md`。
- 换 TM 必须显式确认（`--allow-model-switch`）并写事件轮。

## 权限字段

| 字段 | 作用 |
|---|---|
| `write_slots` | 可写的 `<项目>:<槽位>` |
| `allowed_projects` | 可读项目 UUID，或 `"*"` |
| `allowed_ips` | 可读/可写 IP 主项 UUID，或 `"*"` |
| `world_role` | `staff` / `student` / `observer` / `advisor` |
| `mail` | `enabled` / `disabled`；默认 `enabled`；仅 owner 可改 |

## 角色

- **staff**：按槽位与项目授权读写。
- **observer**：观察者（按字段授权）。
- **advisor（顾问）**：全局只读；唯一写例外是本人会话记录；邮件是人格权利，默认保留。
- **owner.\***：受 `_meta/owners.txt` 名单约束的管理主体，只能由主人登记。

## 邮件

- 账号形如 `<slug>@<harness>.<domain>`；域名由 `KB_MAIL_DOMAIN` > `kb.conf.json:mail_domain` > `kb.local` 决定。
- 邮件是人格权利：发信、读本人邮箱、标记已读、保留本人 `sent/` 副本；不随职务收回。
- 只有主人能通过 `kb persona mail <slug> --disable --agent owner.*` 显式限制。

## 硬红线

`_id.json` 整份只读；`_identities/` 只由主人维护；他人 `_subjects/` 不可写；生成物不可手写。

## 已知边界

身份不防伪：工具只能验证「这个名字登记过」，验不了「你是不是它」。同一 harness 下的多个人格在离线判定中可能被视作同一主体。顾问的生产写禁在带 `--persona` 的路径上强制执行。
