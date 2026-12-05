# tests

- `smoke.sh`：自包含冒烟测试。从空目录初始化一个最小 vault，验证
  `git-init / init / new / persona create / commit / doctor / identity verify / status`。
- 运行：
  ```bash
  bash tests/smoke.sh
  ```
- 完整的 153 条验收套件与内部夹具不包含在公开版；它依赖真实 vault、内部项目与人格，属于开发仓库内部资产。
