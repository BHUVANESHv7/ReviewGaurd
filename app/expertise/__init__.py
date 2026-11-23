"""Research expertise coverage: which reviewer can judge which part of a manuscript, and a panel that covers it.

coverage.py builds the component x reviewer matrix (scores from authors-mcp score_components, levels from policy,
eligibility from the Conflict Checker's verdicts); panel.py picks a complementary panel (greedy weighted set cover).
Both are pure functions: no I/O, no LLM, and nothing here can change a conflict verdict.
"""
