#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""kb — 薄入口。

真正的实现分两处：
  kb_core/cli.py     参数解析与分发
  kb_core/engine.py  各子命令的实现
  kb_core/*.py       可独立复用的部件（上下文、frontmatter、锁、会话解析、提交边界）

这一层只做一件事：把参数交给 cli.main()。
"""
import sys
from pathlib import Path

# Windows 上 print 默认写 \r\n，被 shell 的 $(...) 捕获后 \r 会留在字符串里，
# 再拿去拼路径（邮件账号、目录名）就多一个回车，导致"发到 A、读的却是 B"。
# 统一成 LF，让所有命令的输出可安全用于 shell 变量。
try:
    sys.stdout.reconfigure(newline="\n")
    sys.stderr.reconfigure(newline="\n")
except (AttributeError, ValueError):
    pass

sys.path.insert(0, str(Path(__file__).resolve().parent))

from kb_core.cli import main  # noqa: E402

if __name__ == "__main__":
    main()
