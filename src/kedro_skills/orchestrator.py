"""Orchestrator: high-level install/update/uninstall logic."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from kedro_skills import __version__
from kedro_skills.installer import (
    FileRecord,
    compute_sha256,
    plan_canonical,
    write_canonical,
)
from kedro_skills.registry import RENAMED_SKILL_IDS, get_skill
from kedro_skills.renderers import agents_md, claude, copilot, cursor
from kedro_skills.state import DriftedFile, SkillState

if TYPE_CHECKING:
    from collections.abc import Callable
    from pathlib import Path

    from kedro_skills.installer import PlannedFile
    from kedro_skills.registry import SkillMetadata
    from kedro_skills.state import InstalledState

    _RendererFn = Callable[[SkillMetadata, Path], list[FileRecord]]
    _PlannerFn = Callable[[SkillMetadata, bytes], list[PlannedFile]]

_IDE_RENDERERS: dict[str, _RendererFn] = {
    "cursor": cursor.render,
    "copilot": copilot.render,
    "claude": claude.render,
}

_IDE_PLANNERS: dict[str, _PlannerFn] = {
    "cursor": lambda skill, _canonical: cursor.plan(skill),
    "copilot": lambda skill, _canonical: copilot.plan(skill),
    "claude": claude.plan,
}

_VALID_IDES = frozenset(_IDE_RENDERERS.keys())


def _infer_ides_from_records(files: list[FileRecord]) -> list[str]:
    """Infer which IDEs were installed based on file paths in the state."""
    ides: list[str] = []
    for rec in files:
        if rec.path.startswith(".cursor/"):
            if "cursor" not in ides:
                ides.append("cursor")
        elif rec.path.startswith(".github/instructions/"):
            if "copilot" not in ides:
                ides.append("copilot")
        elif rec.path.startswith(".claude/"):
            if "claude" not in ides:
                ides.append("claude")
    return ides


def _installed_old_ids(installed: InstalledState, skill_id: str) -> list[str]:
    """Return the ids *skill_id* was installed under before it was renamed."""
    return [
        old_id
        for old_id, new_id in RENAMED_SKILL_IDS.items()
        if new_id == skill_id and old_id in installed.skills
    ]


@dataclass
class OperationResult:
    """Outcome of an install/update/uninstall operation."""

    skill_id: str
    operation: str  # "install" | "update" | "uninstall"
    requested_ides: list[str]
    written: list[FileRecord] = field(default_factory=list)
    refused: list[DriftedFile] = field(default_factory=list)
    kept: list[DriftedFile] = field(default_factory=list)
    # Untracked files already on disk that the operation would overwrite.
    conflicts: list[DriftedFile] = field(default_factory=list)
    # Untracked files that a forced operation did overwrite.
    overwritten: list[DriftedFile] = field(default_factory=list)
    # Edited managed files that a forced operation did overwrite.
    overwritten_drift: list[DriftedFile] = field(default_factory=list)


def _extract_block(content: str, block_id: str) -> str | None:
    """Extract the managed block (markers inclusive) for *block_id* from *content*."""
    start_marker = f"<!-- {block_id}:start -->"
    end_marker = f"<!-- {block_id}:end -->"
    pattern = re.compile(
        re.escape(start_marker) + r".*?" + re.escape(end_marker),
        re.DOTALL,
    )
    match = pattern.search(content)
    if match:
        return match.group(0)
    return None


def _actual_sha256(
    project_root: Path, path: str, kind: str, block_id: str | None
) -> str | None:
    """Hash what is on disk at *path*, as a record of *kind* would be hashed.

    For an ``agents_md_block`` only the block between its markers is hashed.
    Returns ``None`` when the file, or the block, is absent.
    """
    abs_path = project_root / path
    if not abs_path.is_file():
        return None
    if kind == "agents_md_block" and block_id:
        block_text = _extract_block(abs_path.read_text(encoding="utf-8"), block_id)
        if block_text is None:
            return None
        return hashlib.sha256(block_text.encode("utf-8")).hexdigest()
    return compute_sha256(abs_path)


def check_drift_for_skill(project_root: Path, skill_id: str) -> list[DriftedFile]:
    """Block-aware drift check that handles AGENTS.md blocks correctly.

    For ``agents_md_block`` records, extracts the block between markers,
    hashes only that text, and compares against the stored SHA-256.
    For other record kinds, compares the whole file's SHA-256.
    """
    from kedro_skills.state import read  # noqa: PLC0415

    installed = read(project_root)
    if skill_id not in installed.skills:
        return []

    drifted: list[DriftedFile] = []
    for rec in installed.skills[skill_id].files:
        actual = _actual_sha256(project_root, rec.path, rec.kind, rec.block_id)
        if actual != rec.sha256:
            drifted.append(
                DriftedFile(
                    path=rec.path,
                    expected_sha256=rec.sha256,
                    actual_sha256=actual,
                )
            )

    return drifted


def _target_ides(skill: SkillMetadata, ides: list[str] | None) -> list[str]:
    """Return the IDEs to render for: all supported ones when *ides* is None."""
    if ides is None:
        return [ide for ide in skill.ide_support if ide in _VALID_IDES]
    return [ide for ide in ides if ide in _VALID_IDES]


def _plan_install(skill: SkillMetadata, ides: list[str] | None) -> list[PlannedFile]:
    """Return every file (and AGENTS.md block) an install would write."""
    canonical = plan_canonical(skill)
    planned = [canonical, *agents_md.plan(skill)]
    for ide in _target_ides(skill, ides):
        planned.extend(_IDE_PLANNERS[ide](skill, canonical.content))
    return planned


def find_conflicts(
    project_root: Path,
    skill: SkillMetadata,
    ides: list[str] | None,
    tracked: set[tuple[str, str | None]],
) -> list[DriftedFile]:
    """Return untracked files on disk that an install would overwrite.

    A planned file conflicts when it is not in *tracked* (``(path, block_id)``
    pairs recorded in state), already exists on disk, and differs from what
    the install would write.  For ``AGENTS.md`` only the skill's own block is
    compared; the file itself is shared.  An untracked file identical to what
    would be written is not a conflict: the install records it as managed.

    Tracked paths are compared with forward slashes: versions up to 0.3.0
    recorded the canonical path with ``str(Path)``, which is backslashed on
    Windows.  Line endings are ignored when comparing whole files, so a copy
    checked out with CRLF (git ``core.autocrlf``) is adopted, not flagged.
    ``AGENTS.md`` blocks are read as text, which already turns CRLF into LF.
    """
    tracked = {(path.replace("\\", "/"), block_id) for path, block_id in tracked}
    conflicts: list[DriftedFile] = []
    for planned in _plan_install(skill, ides):
        if (planned.path, planned.block_id) in tracked:
            continue
        actual = _actual_sha256(
            project_root, planned.path, planned.kind, planned.block_id
        )
        if actual is None or actual == planned.sha256:
            continue
        if planned.kind != "agents_md_block" and _same_ignoring_crlf(
            project_root / planned.path, planned.content
        ):
            continue
        conflicts.append(
            DriftedFile(
                path=planned.path,
                expected_sha256=planned.sha256,
                actual_sha256=actual,
            )
        )
    return conflicts


def _same_ignoring_crlf(path: Path, content: bytes) -> bool:
    """Return True if *path* holds *content* once CRLF is turned into LF."""
    return path.read_bytes().replace(b"\r\n", b"\n") == content.replace(b"\r\n", b"\n")


def _dispatch_renderers(
    skill: SkillMetadata, project_root: Path, ides: list[str] | None
) -> list[FileRecord]:
    """Run agents_md unconditionally, then IDE-specific renderers."""
    records: list[FileRecord] = []
    records.extend(agents_md.render(skill, project_root))

    for ide in _target_ides(skill, ides):
        renderer = _IDE_RENDERERS[ide]
        records.extend(renderer(skill, project_root))

    return records


def install_skill(
    skill_id: str,
    project_root: Path,
    ides: list[str] | None = None,
    force: bool = False,
) -> OperationResult:
    """Install a single skill into the project.

    An install of the same skill under its old, pre-``kedro-`` id is replaced
    rather than left alongside the new one.

    Nothing is written, and the result carries the reasons, when either:

    * managed files were edited since they were installed (``refused``), or
    * untracked files at the target paths differ from what would be written
      (``conflicts``, see :func:`find_conflicts`).

    *force* overwrites both, and lists what it overwrote in
    ``overwritten_drift`` and ``overwritten``.

    *ides* adds to the IDEs the skill is already installed for: a re-install
    with a narrower list re-renders the existing IDE files too, so they stay
    recorded in state.  Removing an IDE takes an uninstall and a new install.
    """
    from kedro_skills import state  # noqa: PLC0415

    skill = get_skill(skill_id)
    requested = (
        ides if ides is not None else [i for i in skill.ide_support if i in _VALID_IDES]
    )
    before = state.read(project_root)
    old_ids = _installed_old_ids(before, skill_id)
    previous = [
        rec
        for installed_id in [skill_id, *old_ids]
        if installed_id in before.skills
        for rec in before.skills[installed_id].files
    ]
    if ides is not None:
        installed_ides = _infer_ides_from_records(previous)
        ides = [*ides, *(i for i in installed_ides if i not in ides)]

    drifted = check_drift_for_skill(project_root, skill_id)
    for old_id in old_ids:
        drifted.extend(
            replace(d, previous_id=old_id)
            for d in check_drift_for_skill(project_root, old_id)
        )
    tracked = {(rec.path, rec.block_id) for rec in previous}
    conflicts = find_conflicts(project_root, skill, ides, tracked)
    if (drifted or conflicts) and not force:
        return OperationResult(
            skill_id=skill_id,
            operation="install",
            requested_ides=requested,
            refused=drifted,
            conflicts=conflicts,
        )

    for old_id in old_ids:
        uninstall_skill(old_id, project_root, force=True)

    canonical_record = write_canonical(skill, project_root)
    all_records: list[FileRecord] = [canonical_record]
    all_records.extend(_dispatch_renderers(skill, project_root, ides))

    installed = state.read(project_root)
    installed.skills[skill_id] = SkillState(version=__version__, files=all_records)
    state.write(project_root, installed)

    return OperationResult(
        skill_id=skill_id,
        operation="install",
        requested_ides=requested,
        written=all_records,
        overwritten=conflicts,
        overwritten_drift=drifted,
    )


def update_skills(project_root: Path, force: bool = False) -> list[OperationResult]:
    """Re-install all currently installed skills for the IDEs they were installed for.

    A skill installed under its old, pre-``kedro-`` id is re-installed under its
    new id.  Each skill goes through :func:`install_skill`, so it is refused
    over edited or untracked files unless *force* is set; one refusal does not
    stop the other skills.
    """
    from kedro_skills import state  # noqa: PLC0415

    installed = state.read(project_root)
    if not installed.skills:
        return []

    skill_ids = dict.fromkeys(RENAMED_SKILL_IDS.get(i, i) for i in installed.skills)

    results: list[OperationResult] = []
    for skill_id in skill_ids:
        records = [
            rec
            for installed_id in [skill_id, *_installed_old_ids(installed, skill_id)]
            if installed_id in installed.skills
            for rec in installed.skills[installed_id].files
        ]
        installed_ides = _infer_ides_from_records(records)
        result = install_skill(skill_id, project_root, ides=installed_ides, force=force)
        results.append(
            OperationResult(
                skill_id=result.skill_id,
                operation="update",
                requested_ides=result.requested_ides,
                written=result.written,
                refused=result.refused,
                conflicts=result.conflicts,
                overwritten=result.overwritten,
                overwritten_drift=result.overwritten_drift,
            )
        )

    return results


def uninstall_skill(
    skill_id: str,
    project_root: Path,
    force: bool = False,
    keep_modified: bool = False,
) -> OperationResult:
    """Remove all managed files for *skill_id* from the project.

    When drifted files exist and neither *force* nor *keep_modified* is set,
    returns early with ``refused`` populated and no files touched.

    *force* deletes every file regardless of drift.  *keep_modified* deletes
    non-drifted files and drops the drifted ones from state so they become
    ordinary unmanaged files in the user's repo.
    """
    from kedro_skills import state  # noqa: PLC0415

    installed = state.read(project_root)
    if skill_id not in installed.skills:
        raise KeyError(
            f"Skill {skill_id!r} is not installed. "
            f"Installed skills: {', '.join(installed.skills.keys()) or 'none'}"
        )

    skill_state = installed.skills[skill_id]
    skill = get_skill(RENAMED_SKILL_IDS.get(skill_id, skill_id))
    requested = [i for i in skill.ide_support if i in _VALID_IDES]

    written: list[FileRecord] = []
    kept: list[DriftedFile] = []

    if force:
        for rec in skill_state.files:
            _remove_file_record(rec, project_root)
            written.append(rec)
    else:
        drifted_list = check_drift_for_skill(project_root, skill_id)
        drifted_map = {d.path: d for d in drifted_list}

        if drifted_map and not keep_modified:
            return OperationResult(
                skill_id=skill_id,
                operation="uninstall",
                requested_ides=requested,
                refused=drifted_list,
            )

        for rec in skill_state.files:
            if rec.path in drifted_map:
                kept.append(drifted_map[rec.path])
            else:
                _remove_file_record(rec, project_root)
                written.append(rec)

    del installed.skills[skill_id]
    state_path = project_root / state.STATE_FILENAME
    if installed.skills:
        state.write(project_root, installed)
    elif state_path.is_file():
        state_path.unlink()

    return OperationResult(
        skill_id=skill_id,
        operation="uninstall",
        requested_ides=requested,
        written=written,
        kept=kept,
    )


_WELL_KNOWN_ROOTS = frozenset([".cursor", ".github", ".claude", ".agents"])


def _remove_file_record(rec: FileRecord, project_root: Path) -> None:
    """Remove a single managed file or AGENTS.md block."""
    abs_path = project_root / rec.path
    if rec.kind == "agents_md_block" and rec.block_id:
        _remove_agents_md_block(abs_path, rec.block_id, project_root)
    elif abs_path.is_file():
        abs_path.unlink()
        _cleanup_empty_parents(abs_path.parent, project_root)
    else:
        _cleanup_empty_parents(abs_path.parent, project_root)


def _cleanup_empty_parents(directory: Path, project_root: Path) -> None:
    """Remove empty parent directories up to (but not including) well-known roots."""
    current = directory
    while current != project_root:
        if current.name in _WELL_KNOWN_ROOTS:
            break
        try:
            current.rmdir()
        except OSError:
            break
        current = current.parent


def _remove_agents_md_block(
    agents_md_path: Path, block_id: str, project_root: Path
) -> None:
    """Remove the managed block from AGENTS.md; delete the file if it becomes empty."""
    if not agents_md_path.is_file():
        return

    content = agents_md_path.read_text(encoding="utf-8")
    start_marker = f"<!-- {block_id}:start -->"
    end_marker = f"<!-- {block_id}:end -->"
    pattern = re.compile(
        r"\n?" + re.escape(start_marker) + r".*?" + re.escape(end_marker) + r"\n?",
        re.DOTALL,
    )
    new_content = pattern.sub("", content)

    stripped = new_content.strip()
    if not stripped or _is_header_only(stripped):
        agents_md_path.unlink()
        _cleanup_empty_parents(agents_md_path.parent, project_root)
    else:
        agents_md_path.write_text(new_content, encoding="utf-8")


def _is_header_only(text: str) -> bool:
    """Return True if text is just the AGENTS.md header with no skill blocks."""
    from kedro_skills.renderers.agents_md import _HEADER  # noqa: PLC0415

    header_lines = {line.strip() for line in _HEADER.splitlines() if line.strip()}
    content_lines = [line.strip() for line in text.splitlines() if line.strip()]
    return all(line in header_lines for line in content_lines)
