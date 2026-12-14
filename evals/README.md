# Evals

Fixed eval set of answers with faculty marks. Run on every prompt or model change.

```bash
services/api/.venv/bin/python evals/run_evals.py                       # offline fake provider (plumbing check)
services/api/.venv/bin/python evals/run_evals.py --provider google --model gemini-2.5-flash \
    --api-key-env GEMINI_DEV_API_KEY --min-within-tol 0.8                 # real model, synthetic data only
```

`datasets/sample.jsonl` is synthetic (typed answers drawn onto page images). Real
scripts may only be evaluated with the college's own paid key, never the free tier.
Reported: MAE against faculty marks, share within tolerance (max(0.5, 10% of max)),
and High-tier agreement (the calibration gate needs ≥ 90%).
