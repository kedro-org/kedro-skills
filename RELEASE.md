# Upcoming Release

## Major features and improvements
- Added a skill evaluation harness in `evals/` (promptfoo, not packaged): each task runs with and without the skill, graded by code-block checks and an LLM judge. Includes a suite for `kedro-parameters-and-config` and `make eval`, `make eval-skill`, `make eval-config` and `make eval-test` targets.
## Bug fixes and other changes
- Fixed `kedro skills install` silently overwriting files it doesn't manage, including files kept by `kedro skills uninstall --keep-modified`. When such a file is at one of the skill's target paths and differs from the skill's version, install now asks before overwriting it; without a terminal, it refuses and names the files. `--force` overwrites them. A file identical to the skill's version is taken under management without asking.
- `kedro skills install` and `kedro skills update` exit with status 1 when they refuse to overwrite files they don't manage, so CI can tell a refused run from a successful one. Refusals over edited managed files alone still exit 0.
- A file that matches the skill's version except for CRLF line endings (for example from a git `core.autocrlf` checkout) is taken under management instead of being reported as unmanaged.
- `kedro skills install --all` accepts `all` at the overwrite question, to overwrite unmanaged files for every remaining skill without asking again.
- The install telemetry event now includes `drift_detected` and `conflicts_detected` fields, and the update event includes `conflicts_detected`. Both fields count files that `--force` overwrote as well as refusals. The update event's `success` is now false when any skill was refused.
- Fixed `kedro skills update` silently installing skills for non-desired IDEs
- Re-installing a skill with `--ide` now keeps the IDEs it was already installed for. Before, their files stayed on disk but were dropped from kedro-skills' records.

# Release 0.3.0

## Major features and improvements
- Added the `kedro-llm-context-nodes` skill: guidance for the `llm_context_node` API, activated on `src/**/pipelines/**/*.py`.
- Added `kedro-parameters-and-config` skill, offering guidance for writing Kedro parameter and credential files.
- Added the `kedro-explain-project` skill: guidance for explaining an existing Kedro project's structure, pipelines, data flow and configuration.
- Added the `kedro-testing-pipelines` skill: guidance for Kedro 1.x testing (node unit tests, in-memory pipeline tests and `KedroSession` smoke tests), activated on `tests/**/*.py`.
- Added the `kedro-deploy-databricks` skill: guidance for deploying Kedro projects to Databricks, activated on `databricks.yml`, `resources/*.yml`, `conf/**/databricks*.yml`, `conf/**/databricks/**/*.yml` and `.github/workflows/*databricks*.yml` (and their `.yaml` forms).
- Added the `kedro-build-demo` skill: guidance for building a small, end-to-end Kedro demo with a verified result, a self-contained HTML walkthrough showing its project location and Kedro-Viz guidance; other audience material only on request. Telemetry opt-out is documented for offline runs or user preference.
- `kedro skills` commands now work outside a Kedro project, installing into the current directory.
- Skills with empty `paths` now render request-based discovery instructions and omit file patterns from Cursor and Copilot wrappers.
## Breaking changes
- Skill ids now start with `kedro-`, so Kedro's skills stand apart from other skills installed alongside them: `catalog-config` is now `kedro-catalog-config`. Run `kedro skills update` to move skills installed under their old ids to the new ones; `kedro skills list` shows any that still need moving.
## Bug fixes and other changes
- Fixed `kedro skills uninstall` silently deleting non-drifted files when a drifted file was present. Uninstall now prompts the user to keep (as unmanaged) or delete modified files, defaulting to keep. Added `--keep-modified` and `--force` flags for non-interactive use.
- The uninstall telemetry event now includes `success` and `drift_detected` fields.
- The registry now rejects skill ids that don't follow the `kedro-` naming convention, so CI catches them.

# Release 0.2.0

## Major features and improvements
- Added anonymous usage telemetry for the `install`, `update` and `uninstall` commands, following the standard `kedro-telemetry` consent flow.
## Bug fixes and other changes
## Community contributions

# Release 0.1.1

## What's changed

- Automated release workflow validation (first release via `publish.yml`).
- No functional changes from 0.1.0.

# Release 0.1.0

## What is `kedro-skills`?

A PyPI package that distributes AI coding skills to Kedro projects. One command
installs contextual guidance that activates automatically when your AI assistant
edits matching files — across Cursor, GitHub Copilot, Claude Code, and Codex CLI.

## Highlights

- `kedro skills install catalog-config` — installs the catalog configuration
  skill with full file layout across all supported IDEs.
- `kedro skills list` — shows available skills and their install status.
- `kedro skills update` — re-renders all installed skills after a package upgrade.
- `kedro skills uninstall <id>` — clean removal of all managed files.
- Drift detection — warns when hand-edited files would be overwritten.
- Block-aware AGENTS.md management — user content outside managed blocks is preserved.

## Supported IDEs

- Cursor (`.cursor/rules/*.mdc`)
- GitHub Copilot (`.github/instructions/*.instructions.md`)
- Claude Code (`.claude/skills/<id>/SKILL.md`)
- Codex CLI (`AGENTS.md`)

## Skills included

- `catalog-config` — Kedro data catalog configuration guidance for `conf/**/*.yml` files.
