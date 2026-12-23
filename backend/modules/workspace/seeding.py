"""工作空间内置资源播种。"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Dict, List

from loguru import logger

from backend.utils.paths import APPLICATION_ROOT

def seed_bundled_workspace_resources(
    workspace: Path
) -> Dict[str, List[str] | int]:
    """保留旧工作区的快速参考文件，不再分发技能目录。"""
    workspace = workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)

    bundled_workspace = APPLICATION_ROOT / "workspace"
    seeded_items: List[str] = []
    copied_entries = 0

    bundled_quick_reference = bundled_workspace / "AI_QUICK_REFERENCE.md"
    if bundled_quick_reference.is_dir():
        bundled_quick_reference = bundled_quick_reference / "AI_QUICK_REFERENCE.md"

    quick_reference_marker = workspace / ".ai_quick_reference_seeded"
    quick_reference_target = workspace / "AI_QUICK_REFERENCE.md"
    if bundled_quick_reference.is_file() and not quick_reference_marker.exists():
        if not quick_reference_target.exists():
            shutil.copy2(bundled_quick_reference, quick_reference_target)
            copied_entries += 1
        quick_reference_marker.write_text("seeded\n", encoding="utf-8")
        seeded_items.append("AI_QUICK_REFERENCE.md")
        logger.info(
            "Seeded bundled AI quick reference into workspace: {}",
            quick_reference_target,
        )

    return {
        "workspace": str(workspace),
        "seeded_items": seeded_items,
        "copied_entries": copied_entries,
    }
