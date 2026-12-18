from __future__ import annotations

import sys
from typing import TYPE_CHECKING

import click

from kedro_skills.utils import find_project_root

if TYPE_CHECKING:
    from pathlib import Path

    from kedro_skills.orchestrator import OperationResult


@click.group(name="kedro-skills")
def commands() -> None:
    pass


@commands.group(name="skills")
def skills() -> None:
    """Distribute AI coding skills to Kedro projects."""


@skills.command(name="list")
def list_skills() -> None:
    """List available skills and their install status."""
    project_root = find_project_root()

    from kedro_skills.registry import (  # noqa: PLC0415
        RENAMED_SKILL_IDS,
        load_registry,
    )
    from kedro_skills.state import read  # noqa: PLC0415

    registry = load_registry()
    installed = read(project_root)
    id_width = max((len(skill.id) for skill in registry), default=len("ID"))

    click.echo("\nAvailable skills:\n")
    click.echo(f"  {'ID':<{id_width}} {'Category':<12} {'Status':<14} Description")
    click.echo(f"  {'─' * id_width} {'─' * 12} {'─' * 14} {'─' * 40}")

    for skill in registry:
        if skill.id in installed.skills:
            version = installed.skills[skill.id].version
            status = f"v{version} ✓"
        else:
            status = "not installed"
        _max_desc = 50
        desc = (
            skill.description[:_max_desc] + "..."
            if len(skill.description) > _max_desc
            else skill.description
        )
        click.echo(f"  {skill.id:<{id_width}} {skill.category:<12} {status:<14} {desc}")

    renamed = [
        skill_id for skill_id in installed.skills if skill_id in RENAMED_SKILL_IDS
    ]
    if renamed:
        click.echo("\nThese installed skills have been renamed:\n")
        for skill_id in renamed:
            click.echo(f"  {skill_id} → {RENAMED_SKILL_IDS[skill_id]}")
        click.echo("\nRun `kedro skills update` to install them under their new names.")

    click.echo()


def _parse_ides(ides_str: str | None) -> list[str] | None:
    """Parse and validate the --ide comma-separated string."""
    if ides_str is None:
        return None
    valid = {"cursor", "copilot", "claude"}
    ides = [i.strip() for i in ides_str.split(",") if i.strip()]
    invalid = set(ides) - valid
    if invalid:
        raise click.BadParameter(
            f"Unknown IDE(s): {', '.join(sorted(invalid))}. "
            f"Valid options: {', '.join(sorted(valid))}"
        )
    return ides


def _prompt_ide_selection(skill_id: str) -> list[str] | None:
    """Interactively ask the user which IDEs to install for.

    Returns None (meaning all) if the user accepts the default.
    """
    from kedro_skills.registry import get_skill  # noqa: PLC0415

    try:
        skill = get_skill(skill_id)
    except KeyError:
        return None

    valid_ides = [
        ide for ide in skill.ide_support if ide in {"cursor", "copilot", "claude"}
    ]
    if not valid_ides:
        return None

    options = ", ".join(valid_ides)
    response = click.prompt(
        f"Available IDEs for '{skill_id}': {options}\nInstall for which IDEs?",
        default="all",
    )

    if response.strip().lower() == "all":
        return None

    selected = [i.strip() for i in response.split(",") if i.strip()]
    invalid = set(selected) - set(valid_ides)
    if invalid:
        raise click.ClickException(
            f"Unknown IDE(s): {', '.join(sorted(invalid))}. Valid options: {options}"
        )
    return selected


def _is_interactive() -> bool:
    """Return True when the user can answer a prompt."""
    return sys.stdin.isatty()


def _confirm_conflicts(
    result: OperationResult,
    project_root: Path,
    ides: list[str] | None,
    *,
    offer_all: bool = False,
    overwrite_all: bool = False,
) -> tuple[OperationResult, str | None]:
    """Ask before an install overwrites untracked files; re-run it on yes.

    Only conflicts are asked about.  Drift on managed files still refuses and
    needs ``--force``, and without a TTY the refusal stands.

    *offer_all* adds an ``all`` answer, for ``install --all``; once it has been
    given, pass *overwrite_all* to overwrite without asking again.

    Returns the result to report (the forced re-run on ``y`` or ``all``,
    otherwise *result* unchanged) and the answer given: ``"y"``, ``"n"``,
    ``"all"``, or ``None`` when nothing was asked.
    """
    if not result.conflicts or result.refused:
        return result, None
    if not overwrite_all and not _is_interactive():
        return result, None

    from kedro_skills.orchestrator import install_skill  # noqa: PLC0415

    if overwrite_all:
        answer = "all"
    else:
        n = len(result.conflicts)
        noun = "file exists" if n == 1 else "files exist"
        click.echo(
            f"\n  {n} {noun} but {'is' if n == 1 else 'are'} "
            "not managed by kedro-skills:"
        )
        for d in result.conflicts:
            click.echo(f"     {d.path}")
        click.echo()
        question = "  Overwrite with the skill's version?"
        if offer_all:
            answer = click.prompt(
                question + " ('all' for every remaining skill)",
                type=click.Choice(["y", "n", "all"], case_sensitive=False),
                default="n",
            ).lower()
        else:
            answer = "y" if click.confirm(question, default=False) else "n"

    if answer == "n":
        return result, answer
    # The first call returned early without touching files or state, so a
    # second call is safe.  force=True is only reached when nothing drifted.
    forced = install_skill(result.skill_id, project_root, ides=ides, force=True)
    return forced, answer


def _exit_on_conflicts(results: list[OperationResult]) -> None:
    """Exit with status 1 if any operation was refused over untracked files.

    Lets CI tell a refused install apart from a successful one.  A refusal
    over drift alone keeps exiting 0, as before this check existed; drift
    together with conflicts exits 1.
    """
    if any(result.conflicts for result in results):
        click.get_current_context().exit(1)


@skills.command(name="install")
@click.argument("skill_id", required=False)
@click.option(
    "--all", "install_all", is_flag=True, help="Install all available skills."
)
@click.option(
    "--ide",
    "ides",
    default=None,
    help="Comma-separated list of IDEs (cursor,copilot,claude).",
)
@click.option(
    "--force", is_flag=True, help="Overwrite files even if they have been modified."
)
def install_cmd(
    skill_id: str | None,
    install_all: bool,
    ides: str | None,
    force: bool,
) -> None:
    """Install a skill into the current Kedro project or directory."""
    project_root = find_project_root()
    parsed_ides = _parse_ides(ides)

    from kedro_skills.orchestrator import install_skill  # noqa: PLC0415
    from kedro_skills.registry import load_registry  # noqa: PLC0415
    from kedro_skills.telemetry import (  # noqa: PLC0415
        track_install,
        track_install_failure,
    )

    if install_all:
        registry = load_registry()
        results = []
        overwrite_all = False
        for skill in registry:
            result = install_skill(
                skill.id, project_root, ides=parsed_ides, force=force
            )
            result, answer = _confirm_conflicts(
                result,
                project_root,
                parsed_ides,
                offer_all=True,
                overwrite_all=overwrite_all,
            )
            overwrite_all = overwrite_all or answer == "all"
            _print_result(result, list_conflicts=answer != "n")
            track_install(result, install_all=True, project_root=project_root)
            results.append(result)
        _exit_on_conflicts(results)
    elif skill_id:
        if parsed_ides is None:
            parsed_ides = _prompt_ide_selection(skill_id)
        try:
            result = install_skill(
                skill_id, project_root, ides=parsed_ides, force=force
            )
        except KeyError as exc:
            track_install_failure(
                skill_id, install_all=False, project_root=project_root
            )
            raise click.ClickException(str(exc)) from exc
        result, answer = _confirm_conflicts(result, project_root, parsed_ides)
        _print_result(result, list_conflicts=answer != "n")
        track_install(result, install_all=False, project_root=project_root)
        _exit_on_conflicts([result])
    else:
        raise click.UsageError("Provide a SKILL_ID or use --all.")


@skills.command(name="update")
@click.option(
    "--force", is_flag=True, help="Overwrite files even if they have been modified."
)
def update_cmd(force: bool) -> None:
    """Re-install all currently installed skills (picks up new versions)."""
    project_root = find_project_root()

    from kedro_skills.orchestrator import update_skills  # noqa: PLC0415
    from kedro_skills.telemetry import (  # noqa: PLC0415
        track_update,
        track_update_failure,
    )

    try:
        results = update_skills(project_root, force=force)
    except Exception:
        track_update_failure(project_root)
        raise

    if not results:
        click.echo("Nothing to update — no skills are installed.")
    else:
        for result in results:
            _print_result(result)
    track_update(results, project_root)
    _exit_on_conflicts(results)


@skills.command(name="uninstall")
@click.argument("skill_id")
@click.option(
    "--force", is_flag=True, help="Remove files even if they have been modified."
)
@click.option(
    "--keep-modified",
    is_flag=True,
    help="Keep modified files as unmanaged; uninstall everything else.",
)
def uninstall_cmd(skill_id: str, force: bool, keep_modified: bool) -> None:
    """Uninstall a skill from the current Kedro project."""
    if force and keep_modified:
        raise click.UsageError("--force and --keep-modified are mutually exclusive.")

    project_root = find_project_root()

    from kedro_skills.orchestrator import uninstall_skill  # noqa: PLC0415
    from kedro_skills.telemetry import track_uninstall  # noqa: PLC0415

    try:
        result = uninstall_skill(
            skill_id, project_root, force=force, keep_modified=keep_modified
        )
    except KeyError as exc:
        raise click.ClickException(str(exc)) from exc

    if result.refused:
        n = len(result.refused)
        s = "s" if n > 1 else ""
        has_have = "has" if n == 1 else "have"
        click.echo(f"\n  {n} file{s} {has_have} been modified since installation:")
        for d in result.refused:
            click.echo(f"     {d.path}")
        click.echo()

        choice = click.prompt(
            "  Keep modified files (no longer managed), or delete them?",
            type=click.Choice(["keep", "delete"], case_sensitive=False),
            default="keep",
            show_choices=True,
        )

        # Re-calls the orchestrator; the first call returned early without
        # touching files or state, so a second call is safe and consistent.
        if choice == "keep":
            result = uninstall_skill(skill_id, project_root, keep_modified=True)
        else:
            result = uninstall_skill(skill_id, project_root, force=True)

    _print_result(result)
    track_uninstall(result, project_root)


def _past_tense(operation: str) -> str:
    """Return a friendly past-tense verb for the operation."""
    mapping = {"install": "Installed", "update": "Updated", "uninstall": "Uninstalled"}
    return mapping.get(operation, operation.capitalize() + "ed")


def _print_result(result: object, list_conflicts: bool = True) -> None:
    """Format and print an OperationResult.

    *list_conflicts* is False when the conflicting files were just listed in
    the overwrite prompt, so they are not printed twice.
    """
    from kedro_skills.orchestrator import OperationResult  # noqa: PLC0415

    if not isinstance(result, OperationResult):
        return

    if result.refused or result.conflicts:
        click.echo(
            f"\n⚠  {result.operation.capitalize()} of '{result.skill_id}' refused."
        )
        if result.refused:
            click.echo("   These files have been modified since installation:")
            for d in result.refused:
                status = "deleted" if d.actual_sha256 is None else "modified"
                if d.previous_id:
                    status += f", from previous id '{d.previous_id}'"
                click.echo(f"     {d.path} ({status})")
        if result.conflicts and list_conflicts:
            click.echo("   These files exist but are not managed by kedro-skills:")
            for d in result.conflicts:
                click.echo(f"     {d.path}")
        click.echo("   Use --force to overwrite.")
    elif result.written or result.kept:
        verb = _past_tense(result.operation)
        click.echo(f"✓  {verb} '{result.skill_id}' ({len(result.written)} files)")
        if result.kept:
            n = len(result.kept)
            s = "s" if n > 1 else ""
            click.echo(f"   Kept {n} modified file{s}, now unmanaged:")
            for d in result.kept:
                click.echo(f"     {d.path}")
    else:
        verb = _past_tense(result.operation)
        click.echo(f"✓  {verb} '{result.skill_id}'")
