# ReviewGuard evaluation

Synthetic dataset with planted conflicts (`data/generate_sample.py`, seed 42). Offline LLM fallback. Numbers come from `python -m scripts.evaluate`.

## 1. Conflict detection vs ground truth

| Policy | Candidates vetted | Verdict accuracy | Planted cases correct | Unsafe misses (non-clear marked CLEAR) |
|---|---|---|---|---|
| 3y window | 232 | 100.0% | 37/37 | 0 |
| 5y window | 232 | 100.0% | 37/37 | 0 |

Confusion matrix, 3-year policy (rows = expected, columns = predicted):

| expected \ predicted | CLEAR | FLAG | UNVERIFIED | CONFLICT |
|---|---|---|---|---|
| CLEAR | 150 | 0 | 0 | 0 |
| FLAG | 0 | 9 | 0 | 0 |
| UNVERIFIED | 0 | 0 | 61 | 0 |
| CONFLICT | 0 | 0 | 0 | 12 |

## 2. Shortlist safety vs keyword-only baseline

Problematic = has a conflict, flag or unverified identity per ground truth, or is overloaded.

| Policy | Keyword-only top-5 | ReviewGuard shortlist |
|---|---|---|
| 3y | 25/40 problematic | 0/35 problematic |
| 5y | 29/40 problematic | 0/35 problematic |

## 3. Expertise retrieval (8 manuscripts)

Graded relevance: 2 = two or more papers on the manuscript's exact method and task; 1 = any paper on either; 0 = none.

| Method | nDCG@10 | P@10 (grade 2) |
|---|---|---|
| tfidf | 0.927 | 0.562 |
| bm25 | 0.949 | 0.562 |
| hybrid | 0.947 | 0.562 |

## 4. Parallel vetting (50 ms simulated latency per lookup)

| Concurrency | Vetting time (s) | Candidates |
|---|---|---|
| 1 | 4.18 | 26 |
| 5 | 0.84 | 26 |
| 10 | 0.48 | 26 |

## 5. Fault tolerance (30% transient errors on two tools)

Run status: **awaiting_approval**. 113 tool calls, 28 retries, 1 calls still failed after retries. 1 verdicts differ from ground truth, 0 of them unsafe (wrongly CLEAR).

## Limitations

- Ground truth is synthetic: it proves the rules and plumbing behave as specified, not that real-world author data is clean. Real data adds name-disambiguation and affiliation errors.
- Retrieval relevance is defined from paper titles, which favours lexical methods.
- Conflicts that are not in publication data (advisor, friendship, competing grants) are not detected.
