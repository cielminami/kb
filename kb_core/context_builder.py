"""kb context：把接手一个项目需要的上下文按优先级拼成一份文档。

输出顺序固定，越靠前越该先读：
1. index.md（总览）
2. 00-prompts/*.md（世界观与代码红线）
3. 02-status/handoff-now.md、pitfalls.md（进度与坑）
4. 最近 N 次会话的 digest.md（决策与变更蒸馏）
5. 01-design/ 的文档清单（要细节再按需回溯）
"""
from __future__ import annotations

from pathlib import Path

from . import discovery, fs, frontmatter


def strip_frontmatter(text: str) -> str:
    """内嵌文档时去掉 frontmatter，避免一份文件里出现两个 YAML 头。"""
    if text.startswith("---\n"):
        i = text.find("\n---\n", 3)
        if i > 0:
            return text[i + 5:].strip()
    return text.strip()


def _read(path: Path) -> str:
    return fs.read_text(path) if fs.exists(path) else ""


def collect_sessions(project_slug: str, limit: int = 2) -> list[Path]:
    """按目录名倒序（即日期倒序）取最近的会话目录。"""
    f = frontmatter  # 保持模块内依赖显式
    roots = [s.path for s in discovery.sessions()
             if s.project == project_slug and fs.exists(s.path / "digest.md")]
    roots.sort(key=lambda p: p.name, reverse=True)
    return roots[:max(0, limit)]


def build(project_root: Path, title: str, slug: str, now: str,
          sessions: int = 2) -> str:
    parts = [f"# 上下文包 · {title}",
             f"> 由 `kb context` 于 {now} 生成。按阅读顺序排列，可直接喂给新接手的 AI。"]

    idx = project_root / "index.md"
    if fs.exists(idx):
        parts += ["", "## 一、项目总览（index.md）", "", strip_frontmatter(_read(idx))]

    prompts_dir = project_root / "00-prompts"
    prompts = sorted(prompts_dir.glob("*.md")) if prompts_dir.exists() else []
    if prompts:
        parts += ["", "## 二、系统指令与红线（00-prompts/）"]
        for f in prompts:
            parts += ["", f"### {f.stem}", "", strip_frontmatter(_read(f))]

    status_dir = project_root / "02-status"
    if status_dir.exists():
        blocks = []
        for name in ("handoff-now.md", "pitfalls.md"):
            f = status_dir / name
            if fs.exists(f):
                blocks += ["", f"### {name}", "", strip_frontmatter(_read(f))]
        if blocks:
            parts += ["", "## 三、当前进度与避坑（02-status/）"] + blocks

    picked = collect_sessions(slug, sessions)
    if picked:
        parts += ["", f"## 四、最近 {len(picked)} 次会话的蒸馏（digest.md）"]
        for d in picked:
            parts += ["", f"### {d.name}", "", strip_frontmatter(_read(d / "digest.md"))]

    design = project_root / "01-design"
    if design.exists():
        files = sorted(design.rglob("*.md"))
        parts += ["", "## 五、设计文档清单（01-design/）"]
        parts += [f"- [{f.relative_to(project_root).as_posix()}]"
                  f"({f.relative_to(project_root).as_posix()})" for f in files] or ["_（空）_"]

    return "\n".join(parts) + "\n"
