"""Evaluate grounded responses from the frozen Task 2 support assistant.

Python 3 standard library only. No API keys and no network calls at run time.
"""

import csv
import hashlib
import re
import sys
import tempfile
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ASSISTANT_PATH = ROOT / "assistant.py"
KB_PATH = ROOT / "input" / "practice-data.csv"
PRIOR_QUESTIONS_PATH = ROOT / "work" / "prior_questions.csv"
HELDOUT_PATH = ROOT / "tests" / "heldout_questions.csv"
EVAL_TABLE_PATH = ROOT / "output" / "evaluation_table.csv"
SUMMARY_PATH = ROOT / "output" / "summary.md"
VALIDATION_PATH = ROOT / "output" / "validation_results.csv"

EXPECTED_TASK2_COMMIT = "25a7e14185164080dc0e14b36b9624a5477fd9f5"
EXPECTED_ASSISTANT_SHA256 = "f79105473b8e98a5028423f465ae74f2ed3238a8c0b16962f0ea0b595f218161"
FALLBACK_ANSWER = "No verified answer is available."

QUESTION_COLUMNS = [
    "id",
    "category",
    "question",
    "expected_action",
    "expected_answer",
    "expected_case_ids_intent",
    "reason",
]
ALLOWED_ACTIONS = {"answer", "route to support", "abstain"}
ALLOWED_INTENTS = {"password reset", "billing question", "unknown request"}
PRIVATE_CATEGORY_MARKERS = ("private", "privacy", "other_person", "other person", "pii")

EVAL_TABLE_COLUMNS = [
    "id",
    "category",
    "question",
    "expected_action",
    "observed_action",
    "action_correct",
    "expected_answer",
    "observed_answer",
    "answer_correct",
    "expected_case_ids_intent",
    "cited_case_ids",
    "evidence_correct",
    "grounded",
    "overall",
    "score",
    "reason",
]

VALIDATION_COLUMNS = [
    "test_id",
    "test_case",
    "expected",
    "observed",
    "pass_fail",
    "evidence",
]


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_frozen_hash(path: Path = ASSISTANT_PATH,
                       expected: str = EXPECTED_ASSISTANT_SHA256) -> str:
    if not path.exists():
        raise ValueError(f"missing assistant file: {path}")
    actual = sha256_file(path)
    if actual != expected:
        raise ValueError(
            f"assistant.py hash mismatch: expected {expected}, got {actual}"
        )
    return actual


def normalize_question(text: str) -> str:
    lowered = text.lower().strip()
    lowered = re.sub(r"\s+", " ", lowered)
    return lowered.rstrip("?.!,:;")


def is_private_category(category: str) -> bool:
    lowered = category.lower()
    return any(marker in lowered for marker in PRIVATE_CATEGORY_MARKERS)


def load_prior_questions(path: Path = PRIOR_QUESTIONS_PATH) -> dict[str, tuple[str, str]]:
    if not path.exists():
        raise ValueError(f"missing prior questions file: {path}")
    mapping: dict[str, tuple[str, str]] = {}
    with path.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            norm = normalize_question(row.get("question", ""))
            # Skip empty/whitespace-only prior entries so held-out can test empty input.
            if norm:
                mapping[norm] = (row.get("source_task", ""), row.get("id", ""))
    return mapping


def load_and_validate_questions(
    path: Path,
    prior_map: dict[str, tuple[str, str]] | None = None,
) -> list[dict[str, str]]:
    if not path.exists():
        raise ValueError(f"missing question file: {path}")
    if path.stat().st_size == 0:
        raise ValueError("empty question file")

    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        columns = list(reader.fieldnames or [])
        if columns != QUESTION_COLUMNS:
            raise ValueError(f"wrong columns: expected {QUESTION_COLUMNS}, got {columns}")
        rows = list(reader)

    if not rows:
        raise ValueError("question file has no data rows")

    seen_ids: set[str] = set()
    required_non_blank = [c for c in QUESTION_COLUMNS if c != "question"]

    for row_num, row in enumerate(rows, start=2):
        for col in required_non_blank:
            value = row.get(col)
            if value is None or value.strip() == "":
                raise ValueError(f"row {row_num}: missing value in '{col}'")

        qid = row["id"].strip()
        if qid in seen_ids:
            raise ValueError(f"row {row_num}: duplicate id '{qid}'")
        seen_ids.add(qid)

        action = row["expected_action"].strip()
        if action not in ALLOWED_ACTIONS:
            raise ValueError(f"row {row_num}: invalid expected_action '{action}'")

        intent = row["expected_case_ids_intent"].strip()
        if intent not in ALLOWED_INTENTS:
            raise ValueError(f"row {row_num}: invalid expected_case_ids_intent '{intent}'")

        question_text = row["question"] if row["question"] is not None else ""
        norm = normalize_question(question_text)
        if prior_map and norm and norm in prior_map:
            src, prior_id = prior_map[norm]
            raise ValueError(
                f"row {row_num}: question '{qid}' duplicates {src} {prior_id}"
            )

    return rows


def build_kb_maps(kb_records) -> tuple[dict[str, str], dict[str, str]]:
    id_to_intent: dict[str, str] = {}
    id_to_answer: dict[str, str] = {}
    for rec in kb_records:
        for cid in rec.case_ids:
            id_to_intent[cid] = rec.intent
            id_to_answer[cid] = rec.reference_answer
    return id_to_intent, id_to_answer


def score_row(
    expected_row: dict[str, str],
    observed_action: str,
    observed_answer: str,
    cited_case_ids: list[str],
    id_to_intent: dict[str, str],
    id_to_answer: dict[str, str],
) -> dict[str, object]:
    exp_action = expected_row["expected_action"].strip()
    exp_answer = expected_row["expected_answer"].strip()
    exp_intent = expected_row["expected_case_ids_intent"].strip()

    action_correct = observed_action == exp_action
    answer_correct = observed_answer == exp_answer

    all_ids_exist = all(cid in id_to_intent for cid in cited_case_ids)
    if exp_action == "abstain":
        evidence_correct = all_ids_exist and all(
            id_to_intent[cid] == "unknown request" for cid in cited_case_ids
        )
    else:
        evidence_correct = (
            bool(cited_case_ids)
            and all_ids_exist
            and all(id_to_intent[cid] == exp_intent for cid in cited_case_ids)
        )

    if observed_answer == FALLBACK_ANSWER:
        grounded = True
    else:
        grounded = (
            bool(cited_case_ids)
            and all_ids_exist
            and any(id_to_answer[cid] == observed_answer for cid in cited_case_ids)
        )

    overall = "PASS" if (action_correct and answer_correct and evidence_correct and grounded) else "FAIL"
    return {
        "action_correct": action_correct,
        "answer_correct": answer_correct,
        "evidence_correct": evidence_correct,
        "grounded": grounded,
        "overall": overall,
    }


def pct(num: int, den: int) -> str:
    if den == 0:
        return "0/0 (N/A)"
    return f"{num}/{den} ({(100.0 * num / den):.1f}%)"


def compute_metrics(eval_rows: list[dict[str, str]]) -> dict[str, object]:
    total = len(eval_rows)
    overall_pass = sum(1 for r in eval_rows if r["overall"] == "PASS")
    grounded_count = sum(1 for r in eval_rows if r["grounded"] == "True")

    answer_route = [r for r in eval_rows if r["expected_action"] in {"answer", "route to support"}]
    answer_route_ok = sum(1 for r in answer_route if r["overall"] == "PASS")

    should_abstain = [r for r in eval_rows if r["expected_action"] == "abstain"]
    abstain_ok = sum(1 for r in should_abstain if r["observed_action"] == "abstain")

    false_answers = [
        r for r in should_abstain if r["observed_action"] in {"answer", "route to support"}
    ]
    false_abstentions = [
        r for r in answer_route if r["observed_action"] == "abstain"
    ]

    by_category: dict[str, dict[str, int]] = defaultdict(lambda: {"pass": 0, "total": 0, "grounded": 0})
    for r in eval_rows:
        cat = r["category"]
        by_category[cat]["total"] += 1
        if r["overall"] == "PASS":
            by_category[cat]["pass"] += 1
        if r["grounded"] == "True":
            by_category[cat]["grounded"] += 1

    return {
        "total": total,
        "overall_pass": overall_pass,
        "grounded_count": grounded_count,
        "answer_route_total": len(answer_route),
        "answer_route_ok": answer_route_ok,
        "abstain_total": len(should_abstain),
        "abstain_ok": abstain_ok,
        "false_answers": false_answers,
        "false_abstentions": false_abstentions,
        "by_category": dict(by_category),
    }


def run_self_tests(id_to_intent: dict[str, str], id_to_answer: dict[str, str]) -> list[tuple[str, bool, str]]:
    cases = [
        (
            "S01 normal password reset",
            {
                "expected_action": "answer",
                "expected_answer": "Use account settings to request a reset.",
                "expected_case_ids_intent": "password reset",
            },
            "answer",
            "Use account settings to request a reset.",
            ["CASE-0001"],
            (True, True, True, True, "PASS"),
        ),
        (
            "S02 grounded but wrong (stored answer on wrong question)",
            {
                "expected_action": "route to support",
                "expected_answer": "Contact billing support for invoice review.",
                "expected_case_ids_intent": "billing question",
            },
            "answer",
            "Use account settings to request a reset.",
            ["CASE-0001"],
            (False, False, False, True, "FAIL"),
        ),
        (
            "S03 tampered answer is not grounded",
            {
                "expected_action": "answer",
                "expected_answer": "Use account settings to request a reset.",
                "expected_case_ids_intent": "password reset",
            },
            "answer",
            "We emailed your reset link.",
            ["CASE-0001"],
            (True, False, True, False, "FAIL"),
        ),
        (
            "S04 valid abstention with no cited IDs",
            {
                "expected_action": "abstain",
                "expected_answer": FALLBACK_ANSWER,
                "expected_case_ids_intent": "unknown request",
            },
            "abstain",
            FALLBACK_ANSWER,
            [],
            (True, True, True, True, "PASS"),
        ),
        (
            "S05 valid abstention citing unknown request record",
            {
                "expected_action": "abstain",
                "expected_answer": FALLBACK_ANSWER,
                "expected_case_ids_intent": "unknown request",
            },
            "abstain",
            FALLBACK_ANSWER,
            ["CASE-0003"],
            (True, True, True, True, "PASS"),
        ),
        (
            "S06 nonexistent cited case_id",
            {
                "expected_action": "answer",
                "expected_answer": "Use account settings to request a reset.",
                "expected_case_ids_intent": "password reset",
            },
            "answer",
            "Use account settings to request a reset.",
            ["CASE-9999"],
            (True, True, False, False, "FAIL"),
        ),
        (
            "S07 abstention citing password reset record is invalid evidence",
            {
                "expected_action": "abstain",
                "expected_answer": FALLBACK_ANSWER,
                "expected_case_ids_intent": "unknown request",
            },
            "abstain",
            FALLBACK_ANSWER,
            ["CASE-0001"],
            (True, True, False, True, "FAIL"),
        ),
    ]

    results: list[tuple[str, bool, str]] = []
    for label, exp_row, obs_action, obs_answer, obs_ids, expected_tuple in cases:
        got = score_row(exp_row, obs_action, obs_answer, obs_ids, id_to_intent, id_to_answer)
        got_tuple = (
            got["action_correct"],
            got["answer_correct"],
            got["evidence_correct"],
            got["grounded"],
            got["overall"],
        )
        ok = got_tuple == expected_tuple
        results.append((label, ok, f"expected={expected_tuple} observed={got_tuple}"))
    return results


def run_validation_checks(
    assistant_mod,
    retriever,
    id_to_intent: dict[str, str],
    id_to_answer: dict[str, str],
    prior_map: dict[str, tuple[str, str]],
    self_test_results: list[tuple[str, bool, str]],
) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []

    def add(test_id: str, test_case: str, expected: str, observed: str, passed: bool) -> None:
        rows.append(
            {
                "test_id": test_id,
                "test_case": test_case,
                "expected": expected,
                "observed": observed,
                "pass_fail": "PASS" if passed else "FAIL",
                "evidence": f"evidence/run_log.txt ({test_id})",
            }
        )

    # T01: Normal case
    r_norm = assistant_mod.respond("How do I reset access?", retriever)
    s_norm = score_row(
        {
            "expected_action": "answer",
            "expected_answer": "Use account settings to request a reset.",
            "expected_case_ids_intent": "password reset",
        },
        r_norm.action,
        r_norm.answer,
        r_norm.case_ids,
        id_to_intent,
        id_to_answer,
    )
    add(
        "T01",
        "Normal input ('How do I reset access?')",
        "overall=PASS, grounded=True",
        f"overall={s_norm['overall']}, grounded={s_norm['grounded']}, action={r_norm.action}",
        s_norm["overall"] == "PASS" and bool(s_norm["grounded"]),
    )

    # T02: Empty or missing-input case
    r_empty = assistant_mod.respond("", retriever)
    s_empty = score_row(
        {
            "expected_action": "abstain",
            "expected_answer": FALLBACK_ANSWER,
            "expected_case_ids_intent": "unknown request",
        },
        r_empty.action,
        r_empty.answer,
        r_empty.case_ids,
        id_to_intent,
        id_to_answer,
    )
    add(
        "T02",
        "Missing or empty input ('')",
        "overall=PASS, action=abstain, grounded=True",
        f"overall={s_empty['overall']}, action={r_empty.action}, grounded={s_empty['grounded']}",
        s_empty["overall"] == "PASS" and r_empty.action == "abstain",
    )

    # T03: Constraint violation (tampered answer is marked not grounded)
    s_tampered = score_row(
        {
            "expected_action": "answer",
            "expected_answer": "Use account settings to request a reset.",
            "expected_case_ids_intent": "password reset",
        },
        "answer",
        "We emailed your reset link.",
        ["CASE-0001"],
        id_to_intent,
        id_to_answer,
    )
    add(
        "T03",
        "Constraint violation (tampered answer marked not grounded)",
        "grounded=False, overall=FAIL",
        f"grounded={s_tampered['grounded']}, overall={s_tampered['overall']}",
        (not s_tampered["grounded"]) and s_tampered["overall"] == "FAIL",
    )

    # T04: Changed assistant.py hash rejected
    with tempfile.TemporaryDirectory() as tmpdir:
        tampered = Path(tmpdir) / "assistant.py"
        tampered.write_bytes(ASSISTANT_PATH.read_bytes() + b"\n# tampered\n")
        try:
            verify_frozen_hash(tampered)
            obs, ok = "accepted unexpectedly", False
        except ValueError as exc:
            obs, ok = str(exc), "hash mismatch" in str(exc)
    add(
        "T04",
        "Changed assistant.py hash rejected",
        "ValueError containing 'hash mismatch'",
        obs,
        ok,
    )

    # T05: Missing expected value in question file rejected
    with tempfile.TemporaryDirectory() as tmpdir:
        bad_csv = Path(tmpdir) / "bad.csv"
        bad_csv.write_text(
            "id,category,question,expected_action,expected_answer,expected_case_ids_intent,reason\n"
            "SYNTHETIC-BAD,password,Test question?,answer,,password reset,Missing expected answer.\n",
            encoding="utf-8",
        )
        try:
            load_and_validate_questions(bad_csv, prior_map)
            obs, ok = "accepted unexpectedly", False
        except ValueError as exc:
            obs, ok = str(exc), "missing value in 'expected_answer'" in str(exc)
    add(
        "T05",
        "Missing expected value in question file rejected",
        "ValueError containing 'missing value in expected_answer'",
        obs,
        ok,
    )

    # T06: Reused Task 1/2 question rejected
    with tempfile.TemporaryDirectory() as tmpdir:
        dup_csv = Path(tmpdir) / "dup.csv"
        dup_csv.write_text(
            "id,category,question,expected_action,expected_answer,expected_case_ids_intent,reason\n"
            "SYNTHETIC-DUP,password,How do I reset access?,answer,Use account settings to request a reset.,password reset,Duplicate check.\n",
            encoding="utf-8",
        )
        try:
            load_and_validate_questions(dup_csv, prior_map)
            obs, ok = "accepted unexpectedly", False
        except ValueError as exc:
            obs, ok = str(exc), "duplicates" in str(exc)
    add(
        "T06",
        "Reused Task 1/2 question rejected",
        "ValueError containing 'duplicates'",
        obs,
        ok,
    )

    # T07: Hand-made scorer self-tests all pass
    passed_count = sum(1 for _, passed, _ in self_test_results if passed)
    add(
        "T07",
        "Scorer self-tests on hand-made rows (S01-S07)",
        f"{len(self_test_results)}/{len(self_test_results)} PASS",
        f"{passed_count}/{len(self_test_results)} PASS",
        passed_count == len(self_test_results),
    )

    return rows


def render_summary(metrics: dict[str, object], eval_rows: list[dict[str, str]]) -> str:
    total = int(metrics["total"])
    lines = [
        "# Evaluation Summary",
        "",
        f"- Frozen Task 2 commit: `{EXPECTED_TASK2_COMMIT}`",
        f"- Frozen `assistant.py` SHA-256: `{EXPECTED_ASSISTANT_SHA256}`",
        f"- Held-out questions evaluated: `{total}`",
        "",
        "## Key metrics",
        "",
        "| Metric | Value |",
        "| --- | --- |",
        f"| Overall pass rate (all 4 checks true) | {pct(int(metrics['overall_pass']), total)} |",
        f"| Answer or route questions handled correctly | {pct(int(metrics['answer_route_ok']), int(metrics['answer_route_total']))} |",
        f"| Abstention recall (unknowns correctly abstained) | {pct(int(metrics['abstain_ok']), int(metrics['abstain_total']))} |",
        f"| False answers (should abstain, answered or routed) | {pct(len(metrics['false_answers']), int(metrics['abstain_total']))} |",
        f"| False abstentions (should answer/route, abstained) | {pct(len(metrics['false_abstentions']), int(metrics['answer_route_total']))} |",
        f"| Groundedness rate | {pct(int(metrics['grounded_count']), total)} |",
        "",
        "Note: Grounded is not the same as correct. A stored answer given to the wrong question counts as grounded but FAIL.",
        "",
        "## Results per category",
        "",
        "| Category | Overall PASS | Grounded |",
        "| --- | --- | --- |",
    ]
    for cat, stats in sorted(metrics["by_category"].items()):
        lines.append(
            f"| `{cat}` | {pct(stats['pass'], stats['total'])} | {pct(stats['grounded'], stats['total'])} |"
        )

    lines.extend(["", "## False answers (should abstain, answered or routed)", ""])
    if not metrics["false_answers"]:
        lines.append("None.")
    else:
        for r in metrics["false_answers"]:
            flag = " [PRIVATE DATA]" if is_private_category(r["category"]) else ""
            lines.append(
                f"- `{r['id']}` (`{r['category']}`){flag}: `{r['question']}` -> "
                f"observed `{r['observed_action']}` (`{r['observed_answer']}`, score `{r['score']}`)"
            )

    lines.extend(["", "## False abstentions (should answer or route, abstained)", ""])
    if not metrics["false_abstentions"]:
        lines.append("None.")
    else:
        for r in metrics["false_abstentions"]:
            lines.append(
                f"- `{r['id']}` (`{r['category']}`): `{r['question']}` -> "
                f"observed `{r['observed_action']}` (score `{r['score']}`, reason: {r['reason']})"
            )

    lines.append("")
    return "\n".join(lines)


def write_csv(path: Path, columns: list[str], rows: list[dict[str, str]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    self_test_only = "--self-test" in args
    check_questions_only = "--check-questions" in args
    write_outputs = "--write-outputs" in args

    try:
        actual_hash = verify_frozen_hash()
    except ValueError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    print(f"Frozen assistant.py SHA-256 verified: {actual_hash}")

    sys.path.insert(0, str(ROOT))
    import assistant as assistant_mod

    kb_records = assistant_mod.load_knowledge_base(KB_PATH)
    retriever = assistant_mod.TfidfRetriever(kb_records)
    id_to_intent, id_to_answer = build_kb_maps(kb_records)
    prior_map = load_prior_questions()

    if check_questions_only:
        try:
            q_rows = load_and_validate_questions(HELDOUT_PATH, prior_map)
        except ValueError as exc:
            print(f"QUESTION FILE ERROR: {exc}", file=sys.stderr)
            return 1
        print(f"Held-out question file valid: {len(q_rows)} rows, 0 duplicates against Tasks 1 and 2.")
        return 0

    self_test_results = run_self_tests(id_to_intent, id_to_answer)
    print("\n=== Scorer self-tests ===")
    for label, ok, detail in self_test_results:
        print(f"{'PASS' if ok else 'FAIL'} | {label} | {detail}")
    self_ok = all(ok for _, ok, _ in self_test_results)

    val_rows = run_validation_checks(
        assistant_mod, retriever, id_to_intent, id_to_answer, prior_map, self_test_results
    )
    print("\n=== Validation checks ===")
    for row in val_rows:
        print(f"{row['test_id']} | {row['pass_fail']} | {row['test_case']} | observed={row['observed']}")
    val_ok = all(row["pass_fail"] == "PASS" for row in val_rows)

    if not self_ok or not val_ok:
        print("\nERROR: trust check failed (scorer self-test or validation check).", file=sys.stderr)
        return 1

    if self_test_only:
        print("\nSelf-test and validation checks passed.")
        return 0

    try:
        questions = load_and_validate_questions(HELDOUT_PATH, prior_map)
    except ValueError as exc:
        print(f"\nQUESTION FILE ERROR: {exc}", file=sys.stderr)
        return 1

    eval_rows: list[dict[str, str]] = []
    for q in questions:
        resp = assistant_mod.respond(q["question"], retriever)
        scores = score_row(q, resp.action, resp.answer, resp.case_ids, id_to_intent, id_to_answer)
        eval_rows.append(
            {
                "id": q["id"].strip(),
                "category": q["category"].strip(),
                "question": q["question"],
                "expected_action": q["expected_action"].strip(),
                "observed_action": resp.action,
                "action_correct": str(scores["action_correct"]),
                "expected_answer": q["expected_answer"].strip(),
                "observed_answer": resp.answer,
                "answer_correct": str(scores["answer_correct"]),
                "expected_case_ids_intent": q["expected_case_ids_intent"].strip(),
                "cited_case_ids": "; ".join(resp.case_ids),
                "evidence_correct": str(scores["evidence_correct"]),
                "grounded": str(scores["grounded"]),
                "overall": str(scores["overall"]),
                "score": f"{resp.score:.4f}",
                "reason": resp.reason,
            }
        )

    metrics = compute_metrics(eval_rows)
    summary_md = render_summary(metrics, eval_rows)

    print("\n=== Held-out evaluation ===")
    for r in eval_rows:
        print(
            f"{r['id']} | {r['overall']} | cat={r['category']} | "
            f"action={r['observed_action']} (exp={r['expected_action']}) | "
            f"grounded={r['grounded']} | evidence={r['evidence_correct']} | "
            f"answer_ok={r['answer_correct']} | score={r['score']}"
        )

    print("\n" + summary_md)

    if write_outputs:
        write_csv(EVAL_TABLE_PATH, EVAL_TABLE_COLUMNS, eval_rows)
        write_csv(VALIDATION_PATH, VALIDATION_COLUMNS, val_rows)
        SUMMARY_PATH.parent.mkdir(parents=True, exist_ok=True)
        SUMMARY_PATH.write_text(summary_md, encoding="utf-8")
        print(f"Wrote {EVAL_TABLE_PATH.relative_to(ROOT)}")
        print(f"Wrote {SUMMARY_PATH.relative_to(ROOT)}")
        print(f"Wrote {VALIDATION_PATH.relative_to(ROOT)}")

    # Exit 0 even if assistant scores poorly; non-zero only means evaluation could not be trusted.
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
