# INIT · 第一次打开这个仓库

> 给第一次接触 `kb` 的 AI：**先不要执行写操作**。按顺序读 `README.md`、`vault/AGENTS.md`、`docs/FIRST-RUN.md`，然后向主人确认参数。

## 开工前回三行

```text
我是谁：<harness> / <model>；主人：<owner 显示名>
目标库：<vault 绝对路径>；裸仓库：<vault.git 绝对路径>
第一步：<读哪个项目/建哪个项目>，不做什么
```

缺任何一行都不要动手。尤其不要猜 `model` 与 `harness`——宿主不等于模型。

## 不做

- 不把仓库改成 public；公开必须由主人显式批准。
- 不提交 `.example-harness/repowiki/`；Repo Wiki 及关联产物只留本地。
- 不把邮件、身份登记、私人会话、密钥写进公开仓库。
- 不在没有 `_meta/owners.txt` 的情况下自封 `owner.*`。

## 下一步

读 [`docs/FIRST-RUN.md`](docs/FIRST-RUN.md)，填 [`vault/_meta/init-questions.md`](vault/_meta/init-questions.md)，把问题清单交给主人，得到回答后再初始化。
