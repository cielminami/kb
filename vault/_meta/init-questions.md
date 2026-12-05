# 初始化参数问卷

> 交给主人填写。没有回答的项写「待确认」，不要自行编造。

```yaml
owner:
  display: <主人显示名>
  subject: owner.bootstrap       # owner.* 名单中的 bootstrap 主体

vault:
  root: <vault 绝对路径>
  git_dir: <vault.git 绝对路径>
  timezone: Asia/Shanghai
  language: 中文

identity:
  harness: <harness>             # 宿主/运行环境，如 example-harness / example-agent / dsh
  model: <model>                 # 模型原始名，必须由主人确认
  model_display: <模型显示名>
  persona_slug: <persona>        # ^[a-z0-9][a-z0-9-]{1,47}$
  persona_name: <名字>

first_project:
  slug: <project>                # ^[a-z0-9-]+$
  title: <项目标题>
  slot: <persona>

mail:
  enabled: false
  domain: <domain>               # 启用后账号形如 <persona>@<harness>.<domain>

publication:
  visibility: private            # private | internal | public；公开需主人显式批准
  repo_wiki: local-only          # Repo Wiki 及产物只留本地
```

## 需要追问的情况

- `model` 与 `harness` 不确定：停下来问，不要用宿主唯一登记的引擎代替。
- vault 与裸仓库路径不确定：让主人给绝对路径，或让主人指定一个空目录。
- 是否启用邮件、IP 主项、多项目结构：先做最小单项目，再按需扩展。
- 是否公开：默认 private；没有主人明确批准，不要改可见性。
