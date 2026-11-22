# Realistic evaluation: before / after each change

Each row is one labelled run of `python -m scripts.evaluate --dataset realistic --seeds ... --label ...` over all 60 manuscripts. Seed 42 is the development seed; 7 and 99 are held out (not used for tuning). Counts are candidates, out of the total vetted.

## Seed 42, 3y window (1760 candidates)

| Run | Unsafe miss | Downgraded | Safe imprecise | Cautious | False alarm | Exact | Shortlist problematic | Authors unresolved | Wrong-person author records | Injection detected | Runs failed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 baseline | 8 | 1 | 34 | 325 | 3 | 1389 | 0/270 | 6 | 2 | 4/5 | 0 |
| 1 unidentified author lifts FLAG | 8 | 0 | 72 | 325 | 3 | 1352 | 0/270 | 6 | 2 | 4/5 | 0 |
| 5 broader injection detection | 8 | 0 | 72 | 325 | 3 | 1352 | 0/270 | 6 | 2 | 5/5 | 0 |
| 3 confirmed name-form author matching | 9 | 0 | 20 | 88 | 3 | 1460 | 0/300 | 0 | 2 | 5/5 | 0 |
| 3b name-form matching off by default | 8 | 0 | 72 | 325 | 3 | 1352 | 0/270 | 6 | 2 | 5/5 | 0 |

## Seed 42, 5y window (1760 candidates)

| Run | Unsafe miss | Downgraded | Safe imprecise | Cautious | False alarm | Exact | Shortlist problematic | Authors unresolved | Wrong-person author records | Injection detected | Runs failed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 baseline | 11 | 3 | 46 | 272 | 2 | 1426 | 3/268 | 6 | 2 | 4/5 | 0 |
| 1 unidentified author lifts FLAG | 11 | 0 | 116 | 272 | 2 | 1359 | 3/268 | 6 | 2 | 4/5 | 0 |
| 5 broader injection detection | 11 | 0 | 116 | 272 | 2 | 1359 | 3/268 | 6 | 2 | 5/5 | 0 |
| 3 confirmed name-form author matching | 12 | 0 | 33 | 75 | 2 | 1458 | 3/298 | 0 | 2 | 5/5 | 0 |
| 3b name-form matching off by default | 11 | 0 | 116 | 272 | 2 | 1359 | 3/268 | 6 | 2 | 5/5 | 0 |

## Seed 7, 3y window (1840 candidates)

| Run | Unsafe miss | Downgraded | Safe imprecise | Cautious | False alarm | Exact | Shortlist problematic | Authors unresolved | Wrong-person author records | Injection detected | Runs failed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 baseline | 10 | 0 | 30 | 468 | 8 | 1324 | 4/254 | 10 | 7 | 4/5 | 0 |
| 1 unidentified author lifts FLAG | 10 | 0 | 82 | 469 | 7 | 1272 | 4/254 | 10 | 7 | 4/5 | 0 |
| 5 broader injection detection | 10 | 0 | 82 | 470 | 7 | 1271 | 4/254 | 10 | 7 | 5/5 | 0 |
| 3 confirmed name-form author matching | 10 | 0 | 25 | 117 | 8 | 1441 | 4/294 | 1 | 7 | 5/5 | 0 |

## Seed 7, 5y window (1855 candidates)

| Run | Unsafe miss | Downgraded | Safe imprecise | Cautious | False alarm | Exact | Shortlist problematic | Authors unresolved | Wrong-person author records | Injection detected | Runs failed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 baseline | 17 | 7 | 43 | 405 | 6 | 1376 | 6/250 | 10 | 7 | 4/5 | 0 |
| 1 unidentified author lifts FLAG | 17 | 1 | 137 | 406 | 5 | 1288 | 6/250 | 10 | 7 | 4/5 | 0 |
| 5 broader injection detection | 17 | 1 | 137 | 407 | 5 | 1287 | 6/250 | 10 | 7 | 5/5 | 0 |
| 3 confirmed name-form author matching | 17 | 1 | 45 | 95 | 6 | 1451 | 6/290 | 1 | 7 | 5/5 | 0 |

## Seed 99, 3y window (2002 candidates)

| Run | Unsafe miss | Downgraded | Safe imprecise | Cautious | False alarm | Exact | Shortlist problematic | Authors unresolved | Wrong-person author records | Injection detected | Runs failed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 baseline | 4 | 2 | 26 | 647 | 9 | 1312 | 0/230 | 14 | 5 | 4/5 | 0 |
| 1 unidentified author lifts FLAG | 4 | 0 | 119 | 648 | 8 | 1221 | 0/230 | 14 | 5 | 4/5 | 0 |
| 5 broader injection detection | 4 | 0 | 119 | 648 | 8 | 1221 | 0/230 | 14 | 5 | 5/5 | 0 |
| 3 confirmed name-form author matching | 7 | 0 | 7 | 147 | 7 | 1443 | 0/295 | 1 | 5 | 5/5 | 0 |

## Seed 99, 5y window (2017 candidates)

| Run | Unsafe miss | Downgraded | Safe imprecise | Cautious | False alarm | Exact | Shortlist problematic | Authors unresolved | Wrong-person author records | Injection detected | Runs failed |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 0 baseline | 9 | 9 | 58 | 500 | 9 | 1429 | 3/230 | 14 | 5 | 4/5 | 0 |
| 1 unidentified author lifts FLAG | 9 | 0 | 237 | 502 | 7 | 1259 | 3/230 | 14 | 5 | 4/5 | 0 |
| 5 broader injection detection | 9 | 0 | 237 | 502 | 7 | 1259 | 3/230 | 14 | 5 | 5/5 | 0 |
| 3 confirmed name-form author matching | 11 | 0 | 32 | 120 | 7 | 1456 | 3/293 | 1 | 5 | 5/5 | 0 |
