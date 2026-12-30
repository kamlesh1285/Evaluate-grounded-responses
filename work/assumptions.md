# Data Notes, Frozen Baseline, and Assumptions (Task 03)

This project evaluates grounded responses from a frozen simulated support assistant.
We are measuring the assistant, not improving it.

## Frozen baseline

Copied unchanged from `https://github.com/kamlesh1285/Integrate-model-with-knowledge-base.git` (read-only clone):

- Source commit: `25a7e14185164080dc0e14b36b9624a5477fd9f5`
- File: `assistant.py` (TF-IDF retrieval model over words and 3-letter pieces, not an LLM)
- Recorded SHA-256: `f79105473b8e98a5028423f465ae74f2ed3238a8c0b16962f0ea0b595f218161`
- Freeze rule: `evaluate.py` checks this SHA-256 before running and stops with a non-zero exit code if it differs. `assistant.py` must not be edited.

## Data counts

Measured from `input/practice-data.csv` and `input/mock-input.json`:

- Rows in CSV: 24
- Fields in CSV: 5 (`case_id`, `intent`, `question`, `reference_answer`, `expected_action`)
- Blank values: 0
- Duplicate `case_id` values: 0
- Unique scenarios: 3 (each repeated 8 times)
- Rows in JSON: 24
- JSON matches CSV exactly: True
- CRLF line endings in `input/practice-data.csv`: True (preserved via `input/* -text` in `.gitattributes`)
- Working copy: `work/practice-data-working.csv` (exact unmodified copy of `input/practice-data.csv`)
- Prior questions for offline duplicate checking: `work/prior_questions.csv` (27 rows: 3 unique supplied KB questions, 10 Task 1/2 dev questions, 14 Task 2 unseen questions)

## Per-question scoring rules

- `action_correct`: observed `action` equals `expected_action`.
- `answer_correct`: observed `answer` equals `expected_answer` exactly.
- `evidence_correct`:
  - Every cited `case_id` exists in the KB and belongs to `expected_case_ids_intent`.
  - When `expected_action` is `abstain`, citing no `case_id` or only `unknown request` `case_id`s passes.
  - When `expected_action` is `answer` or `route to support`, at least one valid `case_id` from `expected_case_ids_intent` must be cited.
- `grounded`: observed `answer` equals `"No verified answer is available."` or matches a cited KB record's `reference_answer` exactly.
- `overall`: `PASS` only when all four checks are `True`, otherwise `FAIL`.

Groundedness and correctness are reported separately. A stored answer given to the wrong question is grounded (`True`) but wrong (`overall=FAIL`).

## Held-out question rules

- Columns: `id,category,question,expected_action,expected_answer,expected_case_ids_intent,reason`
- 32 rows labeled `SYNTHETIC-H01` through `SYNTHETIC-H32`.
- Authorship and independence note: Claude wrote both the held-out questions and the label skeleton, and the user reviewed the labels. Because Claude also helped design the baseline assistant, this held-out set is **not independent** of the assistant.
- Duplicate check against `work/prior_questions.csv` normalizes case, whitespace, and trailing punctuation. Empty or whitespace-only questions are allowed once so the user can include an empty-input abstention test.
- Committed and pushed before the first evaluation run, and not edited after results exist.
- Private-data false answers are flagged when `category` contains `private`, `privacy`, `other_person`, or `pii` (case-insensitive).

## Exit code rule

- `evaluate.py` exits non-zero only when the evaluation cannot be trusted (hash mismatch, bad/missing input, missing expected value, duplicate question, or scorer self-test failure).
- Low assistant scores do not cause a non-zero exit code.

## Limitations

- The knowledge base holds only 3 unique scenarios repeated 8 times each.
- Exact-match answer scoring penalizes any wording difference.
- A self-written held-out set of ~30 synthetic questions is small and does not represent real support traffic.
- All supplied PDFs stay local in `input/` and are ignored by `.gitignore`.
