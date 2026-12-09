#!/usr/bin/env python3
"""Work out the status of check-based criteria from their checks, so the same answers always give the same status.

Usage:
  apply_checks.py RESULTS_JSON --facts FACTS_JSON [--checks CHECKS_JSON]

For every criterion in checks.json:
  - answers to script checks come from facts.json (anything the reviewer wrote for them is replaced);
  - answers to ai checks come from the criterion's "checks" list in results.json and must be valid:
    "yes", "no" or "n/a" ("n/a" only where the check allows it), with evidence for every "no";
  - status (status_rule in checks.json): any core "no" -> fail; minor_no_for_fail or more minor "no" -> fail;
    any other minor "no" -> mixed; fewer than min_answered_share of the checks answered -> mixed; else pass;
  - message and evidence are rebuilt from the checks. The reviewer's own text is kept in "observations"
    and shown after the scored part of the message as "Also noted (not scored)";
  - a reviewer's "disputes" list (script answers they think are wrong) is kept and named, never scored;
  - the criterion is moved to the group checks.json names, and duplicates of it are removed.
Criteria not in checks.json are left exactly as they are. RESULTS_JSON is rewritten in place. Running it
again on its own output gives the same file.
Standard library only (Python 3.9+).

Exit codes: 0 written, 2 bad input (nothing is written).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ANSWERS = ("yes", "no", "n/a")
MAX_EVIDENCE = 12
MAX_OBSERVATIONS = 600


def fail(msg):
    print(f"apply_checks: {msg}", file=sys.stderr)
    sys.exit(2)


def load(path, what):
    try:
        raw = Path(path).read_bytes()
        return json.loads(raw), raw
    except (OSError, ValueError) as exc:
        fail(f"cannot read {what} {path}: {exc}")


def status_of(checks, rule):
    no = [c for c in checks if c["answer"] == "no"]
    answered = [c for c in checks if c["answer"] in ("yes", "no")]
    if any(c["severity"] == "core" for c in no):
        return "fail"
    if len(no) >= rule.get("minor_no_for_fail", 3):
        return "fail"
    if no:
        return "mixed"
    if not answered or len(answered) < rule.get("min_answered_share", 0.5) * len(checks):
        return "mixed"
    return "pass"


def message_of(checks, status, rule, observations, disputes):
    no = [c for c in checks if c["answer"] == "no"]
    answered = [c for c in checks if c["answer"] in ("yes", "no")]
    na = [c["id"] for c in checks if c["answer"] == "n/a"]
    if no:
        text = f"{len(answered) - len(no)} of {len(answered)} checks met. Not met: " + " ".join(
            f"{c['id']} ({c['severity']}): {c['detail'] or c['text']}" for c in no)
    else:
        text = f"All {len(answered)} checks met."
    minor_no = [c for c in no if c["severity"] == "minor"]
    if status == "fail" and not any(c["severity"] == "core" for c in no):
        text += f" Fail because {len(minor_no)} minor checks are not met (the limit is {rule.get('minor_no_for_fail', 3) - 1})."
    if na:
        text += f" Not applicable: {', '.join(na)}."
    if status == "mixed" and not no:
        text += " Mixed because fewer than half the checks could be answered."
    if disputes:
        text += f" The reviewer disputes {', '.join(sorted({d['id'] for d in disputes}))} (not scored)."
    if observations:
        obs = observations if len(observations) <= MAX_OBSERVATIONS else observations[:MAX_OBSERVATIONS].rstrip() + "..."
        text += f" Also noted (not scored): {obs}"
    return text


def ai_answer(chk, given):
    """Validated reviewer answer for an ai check, or an error string."""
    g = given.get(chk["id"])
    if not isinstance(g, dict):
        return None, "no answer"
    a = str(g.get("answer", "")).strip().lower()
    a = "n/a" if a in ("na", "n_a", "not applicable") else a
    if a not in ANSWERS:
        return None, f"answer must be yes, no or n/a, got {g.get('answer')!r}"
    if a == "n/a" and not chk.get("na_allowed"):
        return None, "n/a is not allowed for this check"
    evidence = [e for e in g.get("evidence", []) if isinstance(e, str) and e.strip()]
    if a == "no" and not evidence:
        return None, "a 'no' needs path:line evidence"
    return {"answer": a, "detail": str(g.get("detail") or g.get("reason") or "").strip(), "evidence": evidence}, None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("results")
    ap.add_argument("--facts", required=True)
    ap.add_argument("--checks", default=str(HERE.parent / "checks.json"))
    args = ap.parse_args()

    results, _ = load(args.results, "results")
    facts, _ = load(args.facts, "facts")
    spec, spec_raw = load(args.checks, "checks")
    spec_hash = hashlib.sha256(spec_raw).hexdigest()
    if facts.get("checks_sha256") not in (None, spec_hash) or facts.get("checks_version") != spec.get("version"):
        fail("facts.json was made from a different checks.json; run collect_facts.py again")
    rule = spec.get("status_rule", {})
    groups = results.get("groups")
    if not isinstance(groups, dict):
        fail("results.json has no groups")

    problems, rows_by_id = [], {}
    for cid, crit in spec["criteria"].items():
        copies = [c for g in groups.values() if isinstance(g, dict) for c in g.get("criteria", [])
                  if isinstance(c, dict) and c.get("id") == cid]
        home = groups.get(crit["group"], {}).get("criteria", []) if isinstance(groups.get(crit["group"]), dict) else []
        found = next((c for c in copies if any(c is x for x in home)), copies[0] if copies else None)
        given = {c.get("id"): c for c in (found or {}).get("checks", []) if isinstance(c, dict)}
        rows = []
        for chk in crit["checks"]:
            row = {"id": chk["id"], "severity": chk["severity"], "owner": chk["owner"], "text": chk["text"]}
            if chk["owner"] == "script":
                ans = facts.get("answers", {}).get(chk["id"])
                if ans is None or ans.get("answer") not in ANSWERS:
                    fail(f"facts.json has no valid answer for script check {chk['id']}; run collect_facts.py again")
                row.update(answer=ans["answer"], detail=ans.get("detail", ""), evidence=ans.get("evidence", []))
            else:
                ans, err = ai_answer(chk, given)
                if err:
                    problems.append(f"{chk['id']}: {err}")
                    continue
                row.update(ans)
            rows.append(row)
        rows_by_id[cid] = (copies, found, rows)
    if problems:
        fail("these ai checks need a valid answer in results.json before the status can be worked out:\n  "
             + "\n  ".join(problems))

    changed, summary = [], []
    for cid, crit in spec["criteria"].items():
        copies, found, rows = rows_by_id[cid]
        target = groups.setdefault(crit["group"], {"label": crit["group"], "question": "", "criteria": []})
        target.setdefault("criteria", [])
        if found is None:
            found = {"id": cid, "title": crit["title"], "source": crit["source"]}
        at = next((i for i, c in enumerate(target["criteria"]) if c is found), None)
        for g in groups.values():  # remove every other copy; keep this one where it is, or add it to the right group
            if isinstance(g, dict) and isinstance(g.get("criteria"), list):
                g["criteria"] = [c for c in g["criteria"] if c is found and g is target or not any(c is x for x in copies)]
        if at is None:
            ids = [str(c.get("id", "")) for c in target["criteria"]]
            target["criteria"].insert(next((i for i, x in enumerate(ids) if x > cid), len(ids)), found)
        old = found.get("status")
        if found.get("status_source") == "checks":  # already applied: keep the reviewer's text from the first time
            observations = str(found.get("observations") or "").strip()
        else:
            observations = str(found.get("observations") or found.get("message") or "").strip()
        disputes = [d for d in found.get("disputes", []) if isinstance(d, dict) and d.get("id")]
        status = status_of(rows, rule)
        evidence = []
        for c in rows:
            if c["answer"] == "no":
                evidence += [e for e in c["evidence"] if e not in evidence]
        found.update({
            "title": found.get("title") or crit["title"],
            "source": found.get("source") or crit["source"],
            "status": status,
            "status_source": "checks",
            "checks_sha256": spec_hash,
            "project_sha256": facts.get("facts", {}).get("project_sha256"),
            "message": message_of(rows, status, rule, observations, disputes),
            "evidence": evidence[:MAX_EVIDENCE],
            "checks": rows,
            "observations": observations,
            "disputes": disputes,
        })
        summary.append(f"{cid} {status}")
        if old != status:
            changed.append(f"{cid} {old or 'none'} -> {status}")

    Path(args.results).write_text(json.dumps(results, indent=2) + "\n")
    print(f"applied checks to {len(spec['criteria'])} criteria: {', '.join(summary)}"
          + (f" (changed: {'; '.join(changed)})" if changed else ""))


if __name__ == "__main__":
    main()
