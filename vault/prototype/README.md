# 模型原型模板

复制本文件的 frontmatter 到 `<vault>/prototype/<model>.md`，填写主人确认过的参数。

```yaml
---
type: prototype
status: active
model: <model>
display: <模型显示名>
family: <家族>
version: <版本>
variant: <变体>
capabilities: [<能力>]
traits: [<特征>]
tendencies: [<倾向>]
cost:
  input_per_mtok: 0
  output_per_mtok: 0
  currency: CNY
  note: 待补
aliases: [<历史写法>]
---

# <模型显示名>

## 能力范围

- <能力>

## 特征

- <特征>

## 倾向

- <倾向>

## 消耗

（待补：单价、计费单位、缓存折扣）

## 被谁使用

（由 `_identities/` 引用后自动列出）
```

规则：

- `model` 与文件名一致；只允许 `[a-z0-9._-]`。
- 能力、特征、倾向是参考信息，不要写成安全承诺。
- 消耗字段没有确认就写 0 与「待补」，不要编价格。
