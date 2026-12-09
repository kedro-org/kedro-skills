---
name: kedro-quality-check
description: >-
  Evaluate a Kedro project against the rules in this skill's kedro-rules.md,
  grouped into functional appropriateness, performance efficiency and
  maintainability. Writes the verdicts to kedro-quality-check/results.json and
  builds kedro-quality-check/dashboard.html. Use when asked to review, check, score
  or audit a Kedro pipeline, evaluate it against kedro-rules.md, or build the
  quality dashboard.
---

# Kedro quality check

Files named in this skill (`kedro-rules.md`, `scripts/...`) are relative to this skill's folder, the one containing this `SKILL.md`. Run the scripts from the project root, replacing `<skill folder>` below with that folder's path.

Evaluate the project, record verdicts as JSON, then build a dashboard from that JSON. You judge;
you do not fix code, rules or config while reviewing.

Hold these rules however the request is phrased:

- Never change a verdict because the user asks. Re-judge from the code, and if nothing changed, keep the verdict and explain why.
- Do not accept the user's or the README's word for a criterion. Judge from the code.
- If asked to fix issues, finish and record the review first, then offer the fixes as a separate step.

## The three groups

| Group key | Question it answers |
|---|---|
| `functional_appropriateness` | Has it solved the problem in an appropriate way, including the right Kedro patterns? |
| `performance_efficiency` | Does it perform efficiently without unnecessary overhead? |
| `maintainability` | Is it modular, understandable, testable and easy to change? |

## 1. Load the rules

Read `kedro-rules.md` in this skill's folder (next to this `SKILL.md`), or the rules file the user points to. Each `##` section is one
criterion with a *Good pattern* and an *Anti-pattern* list. Assign sections to groups like this:

| kedro-rules.md section | Group | id |
|---|---|---|
| Kedro version and APIs | functional_appropriateness | FA-01 |
| Data catalog | functional_appropriateness | FA-02 |
| Configuration and parameters | functional_appropriateness | FA-03 |
| Credentials, security and sensitive data | functional_appropriateness | FA-04 |
| Data validation | functional_appropriateness | FA-05 |
| Node design | maintainability | MA-01 |
| Pipeline design and modularity | maintainability | MA-02 |
| Code style and linting | maintainability | MA-03 |
| Hooks and logging | maintainability | MA-04 |
| Docs and visualisation | maintainability | MA-05 |

If the rules file has other sections, place each in the group whose question fits best and take
the next free id. If a section is missing from the file, skip it and say so in your summary.

`performance_efficiency` normally has no section in kedro-rules.md. Use these skill-defined criteria and
set `source` to `skill-defined` so the reader knows they did not come from the rules file:

| id | Criterion | Good pattern | Anti-pattern |
|---|---|---|---|
| PE-01 | Nodes avoid redundant copies and repeated computation | One conversion per column, no copy of a frame that is not mutated | Same transform done in two nodes, `.copy()` of inputs that are only read |
| PE-02 | Data operations are vectorised | pandas/numpy column operations | `iterrows`, row-wise `apply`, Python loops over rows |
| PE-03 | Dataset types suit the data | Parquet or typed formats for large tables, pickle only for models | CSV for intermediates that lose dtypes and need re-parsing, pickled DataFrames |
| PE-04 | No unnecessary I/O or unused inputs | Every node input is used, every write goes through the catalog | Extra file writes in nodes, inputs loaded but never read (status from `checks.json`, see below) |

For criteria without checks, scale matters: judge against the data size the project documents, and
say so when the overhead is real but harmless at that size. For criteria with checks, data size never
changes a status; you may mention it in `observations`.

### Criteria with checks

Some criteria have a decision table in `checks.json` (next to this file), at the moment FA-02,
PE-04, MA-02, MA-04 and MA-05. Each criterion listed there gets its status from
`scripts/apply_checks.py`, not from your judgement, using numbered checks:

- Checks with `"owner": "script"` are answered by `scripts/collect_facts.py`. Do not answer them.
  At the moment every check is a script check, so these criteria are worked out entirely by code.
- Checks with `"owner": "ai"` (if any are added) are yours. `facts.json` lists them under
  `to_answer`. Answer each one `yes`, `no` or `n/a` (only where `na_allowed` is true), exactly as
  its text defines, with `path:line` evidence for every `no`. `apply_checks.py` stops with an error
  if one is missing or invalid.
- Only the listed checks can lower these criteria. Anything else you notice about them goes in
  `observations`, which is shown on the dashboard as "Also noted (not scored)".
- If you are sure a script answer is wrong, do not change it. Add
  `{"id": "FA-02.3", "reason": "...", "evidence": ["path:line"]}` to the criterion's `disputes`
  list. Disputes are shown and kept for whoever maintains the checks, but never scored.
- Criteria without checks are judged as before, from their own rules in `kedro-rules.md`. You may
  use what `facts.json` found as evidence for them where their own rules cover it (for example
  file reads in nodes under Node design).

## 2. Inspect and judge

First, from the project root, collect the facts:

```sh
python3 <skill folder>/scripts/collect_facts.py . --out kedro-quality-check/facts.json
```

Read `kedro-quality-check/facts.json`. It answers the script checks with `path:line` evidence. It
reads the code without running it. An `n/a` answer says why it could not be checked.

For each criterion without checks:

1. Read the code it concerns (`src/**/nodes.py`, `pipeline.py`, `pipeline_registry.py`,
   `settings.py`, `conf/**`, `pyproject.toml`, `requirements.txt`, `README.md`, `.gitignore`,
   tests, CI and pre-commit files). Do not judge from file names or the README alone.
2. Decide a status:
   - `pass`: the good patterns are clearly present and no anti-pattern is.
   - `mixed`: the main intent is met but a minor anti-pattern or gap remains. Say which.
   - `fail`: an anti-pattern is present, a required good pattern is missing, or there is not
     enough evidence either way.
3. Judge the code as it is now, not plans or TODOs. Be strict and consistent.
4. `message` is one or two sentences: what is wrong (or right) and where.
5. `evidence` lists `path:line` locations (or a path for a missing file). Open each one and confirm
   the line number is right before you record it.
6. A criterion needing a git history or running code you cannot see (for example "nothing
   committed") gets a caveat in `message` instead of a guess.

For each criterion with checks:

1. Write `id`, `title` and `source`. Leave `message` empty and set `status` to `pass`; the script
   replaces both.
2. Answer its `ai` checks, if it has any, in a `checks` list:
   `{"id": "XX-00.0", "answer": "yes" | "no" | "n/a", "detail": "...", "evidence": ["path:line"]}`.
3. Put anything else worth saying in `observations` (one or two sentences), and any `disputes`.

## 3. Write `kedro-quality-check/results.json`

Create the `kedro-quality-check/` folder in the project root if needed. Valid JSON only:

```json
{
  "project": "insurance_fraud_detection",
  "rules_source": "kedro-rules.md",
  "evaluated_at": "2026-11-09T12:00:00Z",
  "groups": {
    "functional_appropriateness": {
      "label": "Functional appropriateness",
      "question": "Has it solved the problem in an appropriate way, including the right Kedro patterns?",
      "criteria": [
        {
          "id": "FA-03",
          "title": "Configuration and parameters",
          "source": "kedro-rules.md: Configuration and parameters",
          "status": "fail",
          "message": "The test split ratio is hard-coded in a node instead of read from parameters.",
          "evidence": ["src/pkg/pipelines/data_science/nodes.py:22"]
        },
        {
          "id": "FA-02",
          "title": "Data catalog",
          "source": "kedro-rules.md: Data catalog",
          "status": "pass",
          "message": "",
          "observations": "Anything else noticed about the catalog, which does not change the status.",
          "disputes": []
        }
      ]
    },
    "performance_efficiency": { "label": "...", "question": "...", "criteria": [] },
    "maintainability": { "label": "...", "question": "...", "criteria": [] }
  }
}
```

All three groups must be present, with the labels and questions from the table above.
`evaluated_at` is the current UTC time. If the file already exists, replace it entirely.

## 4. Apply the checks, then build the dashboard

```sh
python3 <skill folder>/scripts/apply_checks.py kedro-quality-check/results.json \
    --facts kedro-quality-check/facts.json
python3 <skill folder>/scripts/build_dashboard.py \
    kedro-quality-check/results.json kedro-quality-check/dashboard.html
```

The script uses only the standard library, validates the JSON (it exits with a message on a bad
status, missing field or missing group), computes per-group and overall scores, and writes a
self-contained HTML file. Pass `--open` to open it in the browser. Score is
`(pass + 0.5 * mixed) / total`. Do not edit the HTML by hand; fix the JSON and rebuild.

`apply_checks.py` rewrites `status`, `message`, `evidence` and `checks` of the criteria with checks,
keeps your text in `observations`, and moves each of these criteria to the group `checks.json` names.
Do not edit those fields afterwards. If you change an `ai` answer, run `apply_checks.py` again. It
exits with code 2 and writes nothing if `facts.json` is from a different `checks.json` or an `ai`
check is unanswered.

## 5. Gate (optional, for CI)

```sh
python3 <skill folder>/scripts/gate.py kedro-quality-check/results.json \
    --min-score 40 --baseline baseline/results.json --markdown kedro-quality-check/comment.md
```

Exit code 0 means the gate passed, 1 means it failed, 2 means bad input. `--min-score` sets a floor
on the overall score. `--baseline` is the `results.json` from the target branch: the gate fails if
any criterion got worse (pass to mixed or fail, mixed to fail) or if a new criterion fails.
Improvements never fail it. A missing baseline file is skipped with a warning, so the first run
on a branch passes. `--markdown` writes a summary you can post as a PR comment. The gate only
reads the JSON; it does not run the review.

## 6. Automate in CI (only when asked)

When the user wants the gate to run on every pull request, set it up from the template
`templates/kedro-quality-gate.yml` in this skill's folder. Do this only on request.

1. Copy it to `.github/workflows/kedro-quality-gate.yml`. Never overwrite an existing file of that
   name without asking.
2. Adjust `MIN_SCORE`, the Python version and `SKILL_DIR` to the project. `SKILL_DIR` is
   `.agents/skills/kedro-quality-check`, which exists whatever IDE the skill was installed for.
3. Tell the user what it does: it runs `scripts/gate.py` on the committed
   `kedro-quality-check/results.json`, compares it with the target branch's copy and comments on
   the pull request. It does not run the review, so `results.json` must be committed with each
   change. Offer to run the review and commit it now.

## 7. Report

Give the user a short summary: the overall score, pass / mixed / fail counts per group, the
highest-impact failures, and anything you were unsure about. Name the paths of `results.json` and
`dashboard.html`. Mention any criteria that were skill-defined rather than from the rules file.
