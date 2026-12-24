# Demo script (about 3 minutes)
1. `uvicorn app.main:app`, open http://127.0.0.1:8000 and sign in as `editor` / `editor123`.
2. Validate Claims: Load sample batch, Run validation. Show a flag, a review_required and a not_evaluated reason.
3. Rule Editor: generate a draft, save it, show the conflict check. The author cannot review it.
4. Sign in as `approver` / `approver123`, review the draft, then open Audit Log.
5. Evaluation & Benchmarks: show results and say they use synthetic data.
