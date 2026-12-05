# 结构级升级指引（五道闸）

> 适用于跨目录搬移、格式重写、批量脱敏等结构级变更。日常代码补丁不走本流程。
> 目标：任何一步失败都能秒级回退，任何改动都能归入预设白名单。

## 前置

- 目标库 `<vault>` 与外部裸仓库 `<vault.git>` 分离；升级期间只操作影子副本。
- 准备 `<staging>`（与 `<vault>` 同一磁盘卷，便于原子换名）。
- 明确变更白名单：新增 / 删除 / 搬移 / 元数据改写 / 生成物重算，各自可追溯。

## 闸 1：快照

```bash
git --git-dir="<vault.git>" --work-tree="<vault>" status --porcelain   # 必须干净
git --git-dir="<vault.git>" bundle create "<backup>/<vault>-<ver>.bundle" --all
git --git-dir="<vault.git>" bundle verify "<backup>/<vault>-<ver>.bundle"
```

同时记录文件清单与哈希，作为后续差分基线。

## 闸 2：影子副本迁移

1. 复制 `<vault>` → `<staging>`。
2. 在 `<staging>` 上执行迁移脚本；脚本必须显式接收 `--vault <staging>`，禁止默认指向真库。
3. 迁移脚本本身要幂等，失败时自行撤销本次写入。

## 闸 3：差分闸

逐文件比较「迁移前基线」与 `<staging>`：

- 任何不在白名单内的新增、删除、改写 → 立即中止。
- 生成物差异必须能由重算解释。
- 元数据类改动（如 `_project.yaml` 指定键）只允许白名单字段变化。

可用 `tools/diff_gate.py` 执行确定性比对。

## 闸 4：原子换名

1. 确认 `<staging>` 与 `<vault>` 在同一卷。
2. 将 `<vault>` 换名为 `<vault>.old-<ver>`，再把 `<staging>` 换名为 `<vault>`。
3. 写入 `SWITCHED` 标记；**暂不删除** `<vault>.old-<ver>`。

Windows 下先关闭 Obsidian 等占用句柄的编辑器，避免 `EBUSY` / `EACCES`。

## 闸 5：独立验收

```bash
kb doctor && kb identity verify && kb handover && kb audit -n 20
bash tests/smoke.sh
```

- 文档链接：0 断链 / 0 歧义。
- 抽样核对关键实体与不可变标识。
- 观察一个使用周期确认无误后，再清理 `<vault>.old-<ver>` 与 `<staging>`。

## 回退

任一闸失败：保持 `<vault>` 不动；若已换名，立即把 `<vault>.old-<ver>` 换回。回退是换名，不是重新迁移。
