"""Integration tests for the full install/update/uninstall lifecycle."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

import pytest
from click.testing import CliRunner

from kedro_skills import cli, installer, orchestrator
from kedro_skills.cli import skills
from kedro_skills.registry import RENAMED_SKILL_IDS, get_skill, load_registry
from kedro_skills.state import read

if TYPE_CHECKING:
    from pathlib import Path


@pytest.fixture(params=["kedro_project", "non_kedro_dir"])
def install_dir(request: pytest.FixtureRequest) -> Path:
    """Run the test both inside a Kedro project and in a plain directory."""
    path: Path = request.getfixturevalue(request.param)
    return path


class TestInstallLifecycle:
    """Full install → list → idempotent → update → uninstall cycle."""

    def test_install_creates_all_files(
        self, install_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(install_dir)
        runner = CliRunner()
        result = runner.invoke(
            skills, ["install", "kedro-catalog-config"], input="all\n"
        )
        assert result.exit_code == 0, result.output
        assert "Installed" in result.output or "install" in result.output.lower()

        assert (install_dir / ".agents/skills/kedro-catalog-config/SKILL.md").is_file()
        assert (install_dir / "AGENTS.md").is_file()
        assert (install_dir / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        assert (
            install_dir / ".github/instructions/kedro-catalog-config.instructions.md"
        ).is_file()
        assert (install_dir / ".claude/skills/kedro-catalog-config/SKILL.md").is_file()
        assert (install_dir / ".agents/skills/.installed.json").is_file()

    def test_list_shows_installed(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        result = runner.invoke(skills, ["list"])
        assert result.exit_code == 0
        assert "kedro-catalog-config" in result.output
        # The kedro-catalog-config line should show as installed (✓), even though
        # other skills in the registry may still be "not installed".
        for line in result.output.splitlines():
            if "kedro-catalog-config" in line:
                assert "✓" in line
                assert "not installed" not in line

    def test_install_is_idempotent(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")
        result = runner.invoke(
            skills, ["install", "kedro-catalog-config"], input="all\n"
        )
        assert result.exit_code == 0
        assert "refused" not in result.output.lower()

    def test_update_refuses_drifted_file(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        cursor_rule = kedro_project / ".cursor/rules/kedro-catalog-config.mdc"
        cursor_rule.write_text("user edited content\n", encoding="utf-8")

        result = runner.invoke(skills, ["update"])
        assert result.exit_code == 0
        assert ".cursor/rules/kedro-catalog-config.mdc" in result.output
        assert "refused" in result.output.lower() or "--force" in result.output
        assert "previous id" not in result.output

    def test_update_force_overrides_drift(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        cursor_rule = kedro_project / ".cursor/rules/kedro-catalog-config.mdc"
        cursor_rule.write_text("user edited content\n", encoding="utf-8")

        result = runner.invoke(skills, ["update", "--force"])
        assert result.exit_code == 0
        assert "refused" not in result.output.lower()

    def test_agents_md_user_edits_outside_markers_no_drift(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        agents_md = kedro_project / "AGENTS.md"
        content = agents_md.read_text(encoding="utf-8")
        content += "\n## My custom section\n\nUser notes here.\n"
        agents_md.write_text(content, encoding="utf-8")

        result = runner.invoke(skills, ["update"])
        assert result.exit_code == 0
        assert "refused" not in result.output.lower()
        assert "--force" not in result.output

    def test_uninstall_removes_all_managed_files(
        self, install_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(install_dir)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")
        result = runner.invoke(skills, ["uninstall", "kedro-catalog-config"])
        assert result.exit_code == 0

        assert not (
            install_dir / ".agents/skills/kedro-catalog-config/SKILL.md"
        ).is_file()
        assert not (install_dir / "AGENTS.md").is_file()
        assert not (install_dir / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        assert not (
            install_dir / ".github/instructions/kedro-catalog-config.instructions.md"
        ).is_file()
        assert not (
            install_dir / ".claude/skills/kedro-catalog-config/SKILL.md"
        ).is_file()
        assert not (install_dir / ".agents/skills/.installed.json").is_file()

    def test_list_shows_not_installed_after_uninstall(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")
        runner.invoke(skills, ["uninstall", "kedro-catalog-config"])

        result = runner.invoke(skills, ["list"])
        assert result.exit_code == 0
        assert "not installed" in result.output

    def test_install_all(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(skills, ["install", "--all"])
        assert result.exit_code == 0

        from kedro_skills.registry import load_registry  # noqa: PLC0415

        for skill in load_registry():
            assert (kedro_project / ".agents/skills" / skill.id / "SKILL.md").is_file()

    def test_install_outside_kedro_project(
        self, non_kedro_dir: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(non_kedro_dir)
        runner = CliRunner()
        result = runner.invoke(
            skills, ["install", "kedro-catalog-config"], input="all\n"
        )
        assert result.exit_code == 0, result.output
        assert "Not inside a Kedro project" in result.output


class TestErrorHandling:
    def test_uninstall_not_installed(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(skills, ["uninstall", "kedro-catalog-config"])
        assert result.exit_code != 0
        assert "not installed" in result.output.lower()

    def test_install_unknown_skill(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(skills, ["install", "nonexistent-skill"])
        assert result.exit_code != 0
        assert "Unknown skill" in result.output or "nonexistent-skill" in result.output


class TestUpdatePreservesIdes:
    def test_update_does_not_expand_ides(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Update should re-install only the originally selected IDEs."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config", "--ide", "cursor"])

        assert (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        assert not (
            kedro_project / ".github/instructions/kedro-catalog-config.instructions.md"
        ).is_file()

        result = runner.invoke(skills, ["update"])
        assert result.exit_code == 0

        assert (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        assert not (
            kedro_project / ".github/instructions/kedro-catalog-config.instructions.md"
        ).is_file()
        assert not (
            kedro_project / ".claude/skills/kedro-catalog-config/SKILL.md"
        ).is_file()

    def test_narrower_reinstall_keeps_existing_ides(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Re-installing for fewer IDEs keeps the others tracked, so a later
        install does not flag kedro-skills' own files as unmanaged."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(
            skills, ["install", "kedro-catalog-config"], input="all\n"
        )
        assert result.exit_code == 0, result.output

        result = runner.invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"]
        )
        assert result.exit_code == 0, result.output

        recorded = {
            f.path for f in read(kedro_project).skills["kedro-catalog-config"].files
        }
        assert {
            ".cursor/rules/kedro-catalog-config.mdc",
            ".github/instructions/kedro-catalog-config.instructions.md",
            ".claude/skills/kedro-catalog-config/SKILL.md",
        } <= recorded

        result = runner.invoke(
            skills, ["install", "kedro-catalog-config"], input="all\n"
        )
        assert result.exit_code == 0, result.output
        assert "not managed by kedro-skills" not in result.output

    def test_update_keeps_agents_md_only_install(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """An install with no IDE wrappers must not gain them on update."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(skills, ["install", "kedro-catalog-config", "--ide", ""])
        assert result.exit_code == 0, result.output

        result = runner.invoke(skills, ["update"])
        assert result.exit_code == 0, result.output

        assert not (kedro_project / ".cursor").exists()
        assert not (kedro_project / ".github/instructions").exists()
        assert not (kedro_project / ".claude").exists()
        agents_md = (kedro_project / "AGENTS.md").read_text(encoding="utf-8")
        assert "<!-- kedro-skills:kedro-catalog-config:start -->" in agents_md

        files = read(kedro_project).skills["kedro-catalog-config"].files
        assert {f.path for f in files} == {
            ".agents/skills/kedro-catalog-config/SKILL.md",
            "AGENTS.md",
        }


class TestUninstallDrift:
    def test_drift_no_flags_prompts_and_defaults_to_keep(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """No flags + drift → prompt, default 'keep' unmanages the file."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        cursor_file = kedro_project / ".cursor/rules/kedro-catalog-config.mdc"
        cursor_file.write_text("user modified content", encoding="utf-8")

        result = runner.invoke(
            skills, ["uninstall", "kedro-catalog-config"], input="\n"
        )
        assert result.exit_code == 0
        assert "modified" in result.output
        assert "Kept 1 modified file" in result.output
        assert cursor_file.is_file()

        from kedro_skills.state import read  # noqa: PLC0415

        installed = read(kedro_project)
        assert "kedro-catalog-config" not in installed.skills

    def test_drift_prompt_delete_removes_all(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Prompt answer 'delete' removes drifted files too."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        cursor_file = kedro_project / ".cursor/rules/kedro-catalog-config.mdc"
        cursor_file.write_text("user modified content", encoding="utf-8")

        result = runner.invoke(
            skills, ["uninstall", "kedro-catalog-config"], input="delete\n"
        )
        assert result.exit_code == 0
        assert not cursor_file.is_file()

        from kedro_skills.state import read  # noqa: PLC0415

        installed = read(kedro_project)
        assert "kedro-catalog-config" not in installed.skills

    def test_keep_modified_flag(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--keep-modified skips prompt and unmanages drifted files."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        cursor_file = kedro_project / ".cursor/rules/kedro-catalog-config.mdc"
        cursor_file.write_text("user modified content", encoding="utf-8")

        result = runner.invoke(
            skills, ["uninstall", "kedro-catalog-config", "--keep-modified"]
        )
        assert result.exit_code == 0
        assert "Kept 1 modified file" in result.output
        assert cursor_file.is_file()

        from kedro_skills.state import read  # noqa: PLC0415

        installed = read(kedro_project)
        assert "kedro-catalog-config" not in installed.skills

    def test_force_deletes_drifted_files(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--force deletes all files including drifted ones."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        cursor_file = kedro_project / ".cursor/rules/kedro-catalog-config.mdc"
        cursor_file.write_text("user modified content", encoding="utf-8")

        result = runner.invoke(skills, ["uninstall", "kedro-catalog-config", "--force"])
        assert result.exit_code == 0
        assert not cursor_file.is_file()

        from kedro_skills.state import read  # noqa: PLC0415

        installed = read(kedro_project)
        assert "kedro-catalog-config" not in installed.skills

    def test_force_and_keep_modified_mutually_exclusive(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(
            skills, ["uninstall", "kedro-catalog-config", "--force", "--keep-modified"]
        )
        assert result.exit_code != 0
        assert "mutually exclusive" in result.output.lower()

    def test_no_drift_does_not_prompt(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Clean uninstall never prompts."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        result = runner.invoke(skills, ["uninstall", "kedro-catalog-config"])
        assert result.exit_code == 0
        assert "modified" not in result.output
        assert "Keep" not in result.output

    def test_reinstall_after_keep_modified_keeps_the_kept_file(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A file kept by keep-modified is not overwritten by a later install."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        cursor_file = kedro_project / ".cursor/rules/kedro-catalog-config.mdc"
        cursor_file.write_text("user modified content", encoding="utf-8")

        runner.invoke(skills, ["uninstall", "kedro-catalog-config", "--keep-modified"])

        result = runner.invoke(
            skills, ["install", "kedro-catalog-config"], input="all\n"
        )
        assert result.exit_code == 1
        assert "refused" in result.output
        assert ".cursor/rules/kedro-catalog-config.mdc" in result.output
        assert cursor_file.read_text(encoding="utf-8") == "user modified content"

    def test_drift_does_not_delete_non_drifted_files(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Without flags, no files are deleted when drift is detected."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        cursor_file = kedro_project / ".cursor/rules/kedro-catalog-config.mdc"
        cursor_file.write_text("user modified content", encoding="utf-8")

        from kedro_skills.orchestrator import uninstall_skill  # noqa: PLC0415

        result = uninstall_skill("kedro-catalog-config", kedro_project)
        assert result.refused
        assert not result.written
        assert not result.kept

        assert (
            kedro_project / ".agents/skills/kedro-catalog-config/SKILL.md"
        ).is_file()
        assert (kedro_project / "AGENTS.md").is_file()
        assert (
            kedro_project / ".github/instructions/kedro-catalog-config.instructions.md"
        ).is_file()
        assert (
            kedro_project / ".claude/skills/kedro-catalog-config/SKILL.md"
        ).is_file()


class TestUninstallDriftEdgeCases:
    def test_keep_modified_no_drift_behaves_like_plain_uninstall(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """--keep-modified with no drifted files is a normal uninstall."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        from kedro_skills.orchestrator import uninstall_skill  # noqa: PLC0415

        result = uninstall_skill(
            "kedro-catalog-config", kedro_project, keep_modified=True
        )
        assert result.written
        assert not result.kept
        assert not result.refused

        assert not (
            kedro_project / ".agents/skills/kedro-catalog-config/SKILL.md"
        ).is_file()
        assert not (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()

    def test_agents_md_block_drift_keep_modified(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Drifted AGENTS.md block is kept with --keep-modified."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")

        agents_md = kedro_project / "AGENTS.md"
        content = agents_md.read_text(encoding="utf-8")
        content = content.replace(
            "<!-- kedro-skills:kedro-catalog-config:end -->",
            "User edit inside block\n<!-- kedro-skills:kedro-catalog-config:end -->",
        )
        agents_md.write_text(content, encoding="utf-8")

        result = runner.invoke(
            skills, ["uninstall", "kedro-catalog-config", "--keep-modified"]
        )
        assert result.exit_code == 0
        assert agents_md.is_file()
        assert "Kept 1 modified file" in result.output
        assert not (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        assert not (
            kedro_project / ".claude/skills/kedro-catalog-config/SKILL.md"
        ).is_file()


class TestParametersAndConfigSkill:
    """Install/uninstall lifecycle for the kedro-parameters-and-config skill."""

    def test_install_creates_all_files(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(
            skills, ["install", "kedro-parameters-and-config"], input="all\n"
        )
        assert result.exit_code == 0, result.output

        assert (
            kedro_project / ".agents/skills/kedro-parameters-and-config/SKILL.md"
        ).is_file()
        assert (kedro_project / "AGENTS.md").is_file()
        assert (
            kedro_project / ".cursor/rules/kedro-parameters-and-config.mdc"
        ).is_file()
        assert (
            kedro_project
            / ".github/instructions/kedro-parameters-and-config.instructions.md"
        ).is_file()
        assert (
            kedro_project / ".claude/skills/kedro-parameters-and-config/SKILL.md"
        ).is_file()

    def test_uninstall_removes_all_files(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-parameters-and-config"], input="all\n")
        result = runner.invoke(skills, ["uninstall", "kedro-parameters-and-config"])
        assert result.exit_code == 0

        assert not (
            kedro_project / ".agents/skills/kedro-parameters-and-config/SKILL.md"
        ).is_file()
        assert not (
            kedro_project / ".cursor/rules/kedro-parameters-and-config.mdc"
        ).is_file()
        assert not (
            kedro_project
            / ".github/instructions/kedro-parameters-and-config.instructions.md"
        ).is_file()
        assert not (
            kedro_project / ".claude/skills/kedro-parameters-and-config/SKILL.md"
        ).is_file()

    def test_both_skills_coexist_in_agents_md(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Both skills can be installed and each gets its own AGENTS.md block."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config"], input="all\n")
        runner.invoke(skills, ["install", "kedro-parameters-and-config"], input="all\n")

        agents_md = (kedro_project / "AGENTS.md").read_text(encoding="utf-8")
        assert "<!-- kedro-skills:kedro-catalog-config:start -->" in agents_md
        assert "<!-- kedro-skills:kedro-catalog-config:end -->" in agents_md
        assert "<!-- kedro-skills:kedro-parameters-and-config:start -->" in agents_md
        assert "<!-- kedro-skills:kedro-parameters-and-config:end -->" in agents_md

    def test_install_all_includes_both_skills(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(skills, ["install", "--all"])
        assert result.exit_code == 0
        assert (
            kedro_project / ".agents/skills/kedro-catalog-config/SKILL.md"
        ).is_file()
        assert (
            kedro_project / ".agents/skills/kedro-parameters-and-config/SKILL.md"
        ).is_file()

    def test_uninstall_one_preserves_other(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Uninstalling one skill does not remove the other's files."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "--all"])
        runner.invoke(skills, ["uninstall", "kedro-parameters-and-config"])

        # kedro-catalog-config files still present
        assert (
            kedro_project / ".agents/skills/kedro-catalog-config/SKILL.md"
        ).is_file()
        assert (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        # AGENTS.md still exists with kedro-catalog-config block
        agents_md = (kedro_project / "AGENTS.md").read_text(encoding="utf-8")
        assert "<!-- kedro-skills:kedro-catalog-config:start -->" in agents_md
        assert "kedro-parameters-and-config" not in agents_md


_RULE = ".cursor/rules/kedro-catalog-config.mdc"


def _leave_unmanaged_rule(project_root: Path, content: str) -> Path:
    """Install, edit the Cursor rule, then uninstall keeping it as unmanaged."""
    runner = CliRunner()
    runner.invoke(skills, ["install", "kedro-catalog-config", "--ide", "cursor"])
    rule = project_root / _RULE
    rule.write_text(content, encoding="utf-8")
    runner.invoke(skills, ["uninstall", "kedro-catalog-config", "--keep-modified"])
    assert "kedro-catalog-config" not in read(project_root).skills
    return rule


def _recorded_paths(project_root: Path, skill_id: str) -> set[str]:
    return {rec.path for rec in read(project_root).skills[skill_id].files}


class TestInstallConflicts:
    """Install must not silently overwrite files kedro-skills does not manage."""

    def test_refuses_without_tty_and_names_the_file(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        rule = _leave_unmanaged_rule(kedro_project, "user edit\n")

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"]
        )
        assert result.exit_code == 1, result.output
        assert "refused" in result.output
        assert "not managed by kedro-skills" in result.output
        assert _RULE in result.output
        assert "--force" in result.output

        assert rule.read_text(encoding="utf-8") == "user edit\n"
        assert "kedro-catalog-config" not in read(kedro_project).skills
        assert not (kedro_project / ".agents/skills/kedro-catalog-config").exists()

    def test_interactive_abort_leaves_the_file(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        rule = _leave_unmanaged_rule(kedro_project, "user edit\n")
        monkeypatch.setattr(cli, "_is_interactive", lambda: True)

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"], input="n\n"
        )
        assert result.exit_code == 1, result.output
        assert "Overwrite" in result.output
        assert rule.read_text(encoding="utf-8") == "user edit\n"
        assert "kedro-catalog-config" not in read(kedro_project).skills

    def test_interactive_confirm_overwrites_and_records(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        rule = _leave_unmanaged_rule(kedro_project, "user edit\n")
        monkeypatch.setattr(cli, "_is_interactive", lambda: True)

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"], input="y\n"
        )
        assert result.exit_code == 0, result.output
        assert "Installed 'kedro-catalog-config'" in result.output
        assert rule.read_text(encoding="utf-8") != "user edit\n"
        assert _RULE in _recorded_paths(kedro_project, "kedro-catalog-config")

    def test_force_overwrites_and_records(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        rule = _leave_unmanaged_rule(kedro_project, "user edit\n")

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor", "--force"]
        )
        assert result.exit_code == 0, result.output
        assert "Installed 'kedro-catalog-config'" in result.output
        assert rule.read_text(encoding="utf-8") != "user edit\n"
        assert _RULE in _recorded_paths(kedro_project, "kedro-catalog-config")

    def test_install_all_installs_the_rest_and_exits_1(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """One conflicting skill doesn't stop --all, but the run exits 1."""
        monkeypatch.chdir(kedro_project)
        rule = _leave_unmanaged_rule(kedro_project, "user edit\n")

        result = CliRunner().invoke(skills, ["install", "--all", "--ide", "cursor"])
        assert result.exit_code == 1, result.output
        assert "Install of 'kedro-catalog-config' refused." in result.output
        assert rule.read_text(encoding="utf-8") == "user edit\n"

        installed = read(kedro_project).skills
        assert "kedro-catalog-config" not in installed
        others = [s.id for s in load_registry() if s.id != "kedro-catalog-config"]
        assert others
        assert set(others) <= set(installed)

    def test_install_all_without_conflicts_exits_0(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        result = CliRunner().invoke(skills, ["install", "--all", "--ide", "cursor"])
        assert result.exit_code == 0, result.output
        assert "refused" not in result.output

    def test_forced_install_reports_overwritten_conflicts(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        _leave_unmanaged_rule(kedro_project, "user edit\n")

        result = orchestrator.install_skill(
            "kedro-catalog-config", kedro_project, ides=["cursor"], force=True
        )
        assert result.conflicts == []
        assert [d.path for d in result.overwritten] == [_RULE]

    def test_identical_untracked_file_is_adopted(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config", "--ide", "cursor"])
        original = (kedro_project / _RULE).read_bytes()
        runner.invoke(skills, ["uninstall", "kedro-catalog-config"])
        rule = kedro_project / _RULE
        rule.parent.mkdir(parents=True, exist_ok=True)
        rule.write_bytes(original)

        result = runner.invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"]
        )
        assert result.exit_code == 0, result.output
        assert "refused" not in result.output
        assert "Installed 'kedro-catalog-config'" in result.output
        assert _RULE in _recorded_paths(kedro_project, "kedro-catalog-config")

    def test_leftover_agents_md_block_is_a_conflict(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """keep-modified leaves a drifted block's markers; install must not
        overwrite it silently."""
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config", "--ide", ""])
        agents_md = kedro_project / "AGENTS.md"
        edited = agents_md.read_text(encoding="utf-8").replace(
            "## Kedro catalog config", "## Kedro catalog config\n\nMy notes."
        )
        assert "My notes." in edited
        agents_md.write_text(edited, encoding="utf-8")
        runner.invoke(skills, ["uninstall", "kedro-catalog-config", "--keep-modified"])

        result = runner.invoke(skills, ["install", "kedro-catalog-config", "--ide", ""])
        assert result.exit_code == 1, result.output
        assert "refused" in result.output
        assert "AGENTS.md" in result.output
        assert "My notes." in agents_md.read_text(encoding="utf-8")

    def test_existing_agents_md_without_the_block_is_not_a_conflict(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        (kedro_project / "AGENTS.md").write_text("# My own notes\n", encoding="utf-8")

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", ""]
        )
        assert "refused" not in result.output
        content = (kedro_project / "AGENTS.md").read_text(encoding="utf-8")
        assert content.startswith("# My own notes\n")
        assert "<!-- kedro-skills:kedro-catalog-config:start -->" in content

    def test_backslashed_tracked_path_is_not_a_conflict(
        self, kedro_project: Path
    ) -> None:
        """State from <= 0.3.0 on Windows records the canonical path with
        backslashes; a changed canonical must still count as tracked."""
        skill = get_skill("kedro-catalog-config")
        canonical = kedro_project / ".agents/skills/kedro-catalog-config/SKILL.md"
        canonical.parent.mkdir(parents=True)
        canonical.write_text("previous release's skill text\n", encoding="utf-8")
        tracked = {(".agents\\skills\\kedro-catalog-config\\SKILL.md", None)}

        assert orchestrator.find_conflicts(kedro_project, skill, [], tracked) == []
        assert [
            c.path for c in orchestrator.find_conflicts(kedro_project, skill, [], set())
        ] == [".agents/skills/kedro-catalog-config/SKILL.md"]

    def test_crlf_copy_of_the_skill_file_is_adopted(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A git core.autocrlf checkout has CRLF on disk; same text, so adopt."""
        monkeypatch.chdir(kedro_project)
        skill = get_skill("kedro-catalog-config")
        planned = {p.path: p for p in orchestrator._plan_install(skill, ["cursor"])}
        rule = kedro_project / _RULE
        rule.parent.mkdir(parents=True)
        rule.write_bytes(planned[_RULE].content.replace(b"\n", b"\r\n"))

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"]
        )
        assert result.exit_code == 0, result.output
        assert "refused" not in result.output
        assert _RULE in _recorded_paths(kedro_project, "kedro-catalog-config")

    def test_drift_with_conflicts_refuses_without_asking(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Drift and conflicts together skip the prompt and exit 1; --force
        then overwrites the unmanaged file without asking about it."""
        monkeypatch.chdir(kedro_project)
        rule = _leave_unmanaged_rule(kedro_project, "user edit\n")
        runner = CliRunner()
        result = runner.invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "claude"]
        )
        assert result.exit_code == 0, result.output
        claude_copy = kedro_project / ".claude/skills/kedro-catalog-config/SKILL.md"
        claude_copy.write_text("edited\n", encoding="utf-8")
        monkeypatch.setattr(cli, "_is_interactive", lambda: True)

        result = runner.invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"]
        )
        assert result.exit_code == 1, result.output
        assert "Overwrite" not in result.output
        assert "Use --force" in result.output
        assert rule.read_text(encoding="utf-8") == "user edit\n"

        forced = orchestrator.install_skill(
            "kedro-catalog-config", kedro_project, ides=["cursor"], force=True
        )
        assert [d.path for d in forced.overwritten] == [_RULE]
        assert [d.path for d in forced.overwritten_drift] == [
            ".claude/skills/kedro-catalog-config/SKILL.md"
        ]
        assert rule.read_text(encoding="utf-8") != "user edit\n"

    def test_declined_conflicts_are_listed_once(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        _leave_unmanaged_rule(kedro_project, "user edit\n")
        monkeypatch.setattr(cli, "_is_interactive", lambda: True)

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"], input="n\n"
        )
        assert result.exit_code == 1, result.output
        assert result.output.count(_RULE) == 1
        assert "refused" in result.output

    def test_install_all_answer_all_overwrites_remaining_skills(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        ids = ["kedro-catalog-config", "kedro-parameters-and-config"]
        rules = [kedro_project / f".cursor/rules/{i}.mdc" for i in ids]
        runner.invoke(skills, ["install", "--all", "--ide", "cursor"])
        for skill_id, rule in zip(ids, rules, strict=True):
            rule.write_text("user edit\n", encoding="utf-8")
            runner.invoke(skills, ["uninstall", skill_id, "--keep-modified"])
        monkeypatch.setattr(cli, "_is_interactive", lambda: True)

        result = runner.invoke(
            skills, ["install", "--all", "--ide", "cursor"], input="all\n"
        )
        assert result.exit_code == 0, result.output
        assert result.output.count("Overwrite with the skill's version?") == 1
        assert "refused" not in result.output
        for rule in rules:
            assert rule.read_text(encoding="utf-8") != "user edit\n"

    @pytest.mark.parametrize("ides", [None, [], ["cursor", "copilot", "claude"]])
    def test_plan_matches_what_install_records(
        self, kedro_project: Path, ides: list[str] | None
    ) -> None:
        """Adoption relies on planned hashes equalling the recorded ones."""
        skill = get_skill("kedro-catalog-config")
        planned = {
            (p.path, p.block_id, p.sha256)
            for p in orchestrator._plan_install(skill, ides)
        }
        result = orchestrator.install_skill(
            "kedro-catalog-config", kedro_project, ides=ides
        )
        written = {(r.path, r.block_id, r.sha256) for r in result.written}
        assert planned == written


def _install_under_old_id(project_root: Path, old_id: str, ides: list[str]) -> None:
    """Install a skill the way kedro-skills did before it was renamed."""
    skill = get_skill(RENAMED_SKILL_IDS[old_id])
    skill_md = installer._resolve_skill_path(skill.id)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(orchestrator, "get_skill", lambda _: replace(skill, id=old_id))
        mp.setattr(installer, "_resolve_skill_path", lambda _: skill_md)
        orchestrator.install_skill(old_id, project_root, ides=ides)


class TestRenamedSkills:
    """Skills installed under their old, pre-``kedro-`` id move to the new id."""

    def test_update_moves_skill_to_new_id(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_under_old_id(kedro_project, "catalog-config", ["cursor"])
        monkeypatch.chdir(kedro_project)

        result = CliRunner().invoke(skills, ["update"])
        assert result.exit_code == 0, result.output
        assert "Updated 'kedro-catalog-config'" in result.output

        assert not (kedro_project / ".agents/skills/catalog-config").exists()
        assert not (kedro_project / ".cursor/rules/catalog-config.mdc").exists()
        assert (
            kedro_project / ".agents/skills/kedro-catalog-config/SKILL.md"
        ).is_file()
        assert (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        # Only for the IDEs it was installed for under the old id.
        assert not (kedro_project / ".claude/skills/kedro-catalog-config").exists()

        agents_md = (kedro_project / "AGENTS.md").read_text(encoding="utf-8")
        assert "kedro-skills:catalog-config:" not in agents_md
        assert "<!-- kedro-skills:kedro-catalog-config:start -->" in agents_md

        assert list(read(kedro_project).skills) == ["kedro-catalog-config"]

    def test_update_moves_agents_md_only_install_without_widening(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_under_old_id(kedro_project, "catalog-config", [])
        monkeypatch.chdir(kedro_project)

        result = CliRunner().invoke(skills, ["update"])
        assert result.exit_code == 0, result.output

        assert not (kedro_project / ".cursor").exists()
        assert not (kedro_project / ".github/instructions").exists()
        assert not (kedro_project / ".claude").exists()
        files = read(kedro_project).skills["kedro-catalog-config"].files
        assert {f.path for f in files} == {
            ".agents/skills/kedro-catalog-config/SKILL.md",
            "AGENTS.md",
        }

    def test_update_refuses_when_old_files_modified(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_under_old_id(kedro_project, "catalog-config", ["cursor"])
        old_rule = kedro_project / ".cursor/rules/catalog-config.mdc"
        old_rule.write_text("user edited content\n", encoding="utf-8")
        monkeypatch.chdir(kedro_project)

        result = CliRunner().invoke(skills, ["update"])
        assert result.exit_code == 0, result.output
        assert (
            ".cursor/rules/catalog-config.mdc "
            "(modified, from previous id 'catalog-config')"
        ) in result.output
        assert "--force" in result.output

        assert old_rule.read_text(encoding="utf-8") == "user edited content\n"
        assert not (kedro_project / ".agents/skills/kedro-catalog-config").exists()
        assert list(read(kedro_project).skills) == ["catalog-config"]

    def test_update_force_replaces_modified_old_files(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_under_old_id(kedro_project, "catalog-config", ["cursor"])
        old_rule = kedro_project / ".cursor/rules/catalog-config.mdc"
        old_rule.write_text("user edited content\n", encoding="utf-8")
        monkeypatch.chdir(kedro_project)

        result = CliRunner().invoke(skills, ["update", "--force"])
        assert result.exit_code == 0, result.output

        assert not old_rule.exists()
        assert (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        assert list(read(kedro_project).skills) == ["kedro-catalog-config"]

    def test_update_with_old_and_new_ids_installed(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", "kedro-catalog-config", "--ide", "cursor"])
        _install_under_old_id(kedro_project, "catalog-config", ["cursor"])

        result = runner.invoke(skills, ["update"])
        assert result.exit_code == 0, result.output
        assert result.output.count("Updated") == 1

        assert not (kedro_project / ".cursor/rules/catalog-config.mdc").exists()
        assert (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        assert list(read(kedro_project).skills) == ["kedro-catalog-config"]

    def test_install_replaces_old_install(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_under_old_id(kedro_project, "catalog-config", ["cursor"])
        monkeypatch.chdir(kedro_project)

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"]
        )
        assert result.exit_code == 0, result.output

        assert not (kedro_project / ".cursor/rules/catalog-config.mdc").exists()
        assert (kedro_project / ".cursor/rules/kedro-catalog-config.mdc").is_file()
        agents_md = (kedro_project / "AGENTS.md").read_text(encoding="utf-8")
        assert agents_md.count(":start -->") == 1
        assert list(read(kedro_project).skills) == ["kedro-catalog-config"]

    def test_install_refuses_when_old_files_modified(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_under_old_id(kedro_project, "catalog-config", ["cursor"])
        old_rule = kedro_project / ".cursor/rules/catalog-config.mdc"
        old_rule.write_text("user edited content\n", encoding="utf-8")
        monkeypatch.chdir(kedro_project)

        result = CliRunner().invoke(
            skills, ["install", "kedro-catalog-config", "--ide", "cursor"]
        )
        assert result.exit_code == 0, result.output
        assert (
            ".cursor/rules/catalog-config.mdc "
            "(modified, from previous id 'catalog-config')"
        ) in result.output

        assert old_rule.read_text(encoding="utf-8") == "user edited content\n"
        assert list(read(kedro_project).skills) == ["catalog-config"]

    def test_install_old_id_names_new_id(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        result = CliRunner().invoke(
            skills, ["install", "catalog-config", "--ide", "cursor"]
        )
        assert result.exit_code != 0
        assert "renamed to 'kedro-catalog-config'" in result.output

    def test_uninstall_old_id(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_under_old_id(kedro_project, "catalog-config", ["cursor"])
        monkeypatch.chdir(kedro_project)

        result = CliRunner().invoke(skills, ["uninstall", "catalog-config"])
        assert result.exit_code == 0, result.output

        assert not (kedro_project / ".agents/skills/catalog-config").exists()
        assert not (kedro_project / ".cursor/rules/catalog-config.mdc").exists()
        assert not (kedro_project / "AGENTS.md").exists()
        assert not (kedro_project / ".agents/skills/.installed.json").exists()

    def test_list_points_at_update(
        self, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _install_under_old_id(kedro_project, "catalog-config", ["cursor"])
        monkeypatch.chdir(kedro_project)

        result = CliRunner().invoke(skills, ["list"])
        assert result.exit_code == 0, result.output
        assert "catalog-config → kedro-catalog-config" in result.output
        assert "kedro skills update" in result.output


@pytest.mark.parametrize("skill_id", ["kedro-testing-pipelines"])
class TestTestingPipelinesSkills:
    """Install/uninstall lifecycle for the testing skill."""

    def test_install_creates_all_files(
        self, skill_id: str, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        result = runner.invoke(skills, ["install", skill_id], input="all\n")
        assert result.exit_code == 0, result.output

        assert (kedro_project / f".agents/skills/{skill_id}/SKILL.md").is_file()
        assert f"<!-- kedro-skills:{skill_id}:start -->" in (
            kedro_project / "AGENTS.md"
        ).read_text(encoding="utf-8")
        assert (kedro_project / f".cursor/rules/{skill_id}.mdc").is_file()
        assert (
            kedro_project / f".github/instructions/{skill_id}.instructions.md"
        ).is_file()
        assert (kedro_project / f".claude/skills/{skill_id}/SKILL.md").is_file()

    def test_uninstall_removes_all_files(
        self, skill_id: str, kedro_project: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.chdir(kedro_project)
        runner = CliRunner()
        runner.invoke(skills, ["install", skill_id], input="all\n")
        result = runner.invoke(skills, ["uninstall", skill_id])
        assert result.exit_code == 0

        assert not (kedro_project / f".agents/skills/{skill_id}/SKILL.md").is_file()
        assert not (kedro_project / f".cursor/rules/{skill_id}.mdc").is_file()
        assert not (
            kedro_project / f".github/instructions/{skill_id}.instructions.md"
        ).is_file()
        assert not (kedro_project / f".claude/skills/{skill_id}/SKILL.md").is_file()
