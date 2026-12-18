"""Cursor renderer: writes ``.cursor/rules/<id>.mdc`` activation wrappers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from kedro_skills.installer import FileRecord, PlannedFile, write_planned
from kedro_skills.renderers._pointer import pointer_body

if TYPE_CHECKING:
    from pathlib import Path

    from kedro_skills.registry import SkillMetadata


def render(skill: SkillMetadata, project_root: Path) -> list[FileRecord]:
    """Write a ``.cursor/rules/<id>.mdc`` file for *skill*.

    File-scoped skills use ``globs:``. Skills without paths omit globs and use
    their description for agent-selected activation, with ``alwaysApply: false``.
    Both point to the canonical ``SKILL.md``.

    Returns a single-element list with a :class:`FileRecord` using
    ``kind="activation_wrapper"``.
    """
    return [write_planned(planned, project_root) for planned in plan(skill)]


def plan(skill: SkillMetadata) -> list[PlannedFile]:
    """Return the file :func:`render` would write, without writing it."""
    scope = (
        f"globs: {', '.join(skill.paths)}\n" if skill.paths else "alwaysApply: false\n"
    )

    content = (
        f"---\n"
        f"description: {' '.join(skill.description.split())}\n"
        f"{scope}"
        f"---\n"
        f"\n"
        f"{pointer_body(skill.id, skill.paths)}"
    )

    return [
        PlannedFile(
            path=f".cursor/rules/{skill.id}.mdc",
            content=content.encode("utf-8"),
            kind="activation_wrapper",
        )
    ]
