# Extraction evaluation — data\conversations_heldout.jsonl

Model: `qwen3.8-flash` · rows: 12 · runs: 3

| field | mean accuracy |
|---|---|
| customer_profile | 100% |
| motivation | 100% |
| product_offered | 100% |
| price_amount | 100% |
| price_currency | 92% |
| price_period | 100% |
| purchased | 100% |
| reason_not_purchased | 100% |

Rows with every field right (run 1): 11/12. With ~12 rows one wrong field moves its accuracy by about 8 points.
Unstable rows across runs: none
Tokens in/out: 49040/3292 · cost ≈ $0.0089 ($0.00025 per conversation; price assumptions in config.py)

## Mismatches (run 1)

| conversation | field | expected | got |
|---|---|---|---|
| held_010 | price_currency | USD | ARS |
