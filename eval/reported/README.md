# Saved evaluation reports

Kept so the scores quoted in the main README can be checked without an API key. Produced by `leads eval`
(the same command writes new ones to `eval/results/`, which is not committed).

| File | What it is |
|---|---|
| `eval_set_qwen3.8-flash_3runs.md` | `data/conversations_eval.jsonl`, 3 runs: every field 100%, 12/12 rows |
| `heldout_first_blind_run.md` | `data/conversations_heldout.jsonl`, written after the prompt was tuned: 11/12 (price currency on `held_010`) |
| `heldout_after_parser_fix.md` | Same set after the price-parser fix: 12/12 (no longer blind) |

Earlier 2-3 run evaluations of the same model showed `motivation` at 96-97%: one row can flip between runs.
