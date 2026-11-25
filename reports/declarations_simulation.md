# Declaration Reconciliation 2.0: simulated reviewers

`python -m eval.simulate_declarations --seeds 42,7,99`. Truth: the generator's latent world (true co-authorships, careers, advisors). The comparison sees only the noisy database, through authors-mcp. Run once per seed; nothing tuned to these numbers.

| Seed | Reviewers | Undeclared true links caught | Unseen relations surfaced | False discrepancies (data noise) | Wrong-identity cases | Cases per manuscript |
|---|---|---|---|---|---|---|
| 42 | 420 | 101/106 (0.953) | 3/6 | 0/501 (0.0) | 33/60 | 3.1 |
| 7 | 420 | 107/118 (0.907) | 2/5 | 0/479 (0.0) | 37/60 | 3.47 |
| 99 | 420 | 113/115 (0.983) | 1/4 | 2/489 (0.004) | 33/60 | 3.53 |

Per kind of reviewer (all seeds):

| Kind | Reviewers | Cases | Undeclared true links | Caught | Of those, UNVERIFIED | False discrepancies |
|---|---|---|---|---|---|---|
| honest | 360 | 101 | 0 | 0 | 0 | 0/494 |
| forgetful | 360 | 162 | 99 | 92 | 7 | 1/495 |
| concealing | 360 | 240 | 240 | 229 | 10 | 1/480 |
| wrong identity | 180 | 103 | 0 | 0 | 0 | 8/338 |

Definitions: *caught* = a No to a checkable question whose true answer is Yes comes out as DISCREPANCY or REQUIRES_REVIEW. *Unseen relations* = true advisor/student relations (no rule can see them); *surfaced* = declared with a Yes and routed to the editor as REQUIRES_REVIEW. *False discrepancy* = a truthful No that comes out as DISCREPANCY because of data noise (wrong year, split or merged records, name collisions). Wrong-identity reviewers answer about themselves while their account points to a namesake's record; a case means the mismatch reached the editor.
