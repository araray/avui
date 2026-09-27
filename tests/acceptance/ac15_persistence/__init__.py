"""AC-15 (AC-PERSIST) acceptance scenario pack: persistence and restore.

Table 16.7 scenario AC-15 — crash/restore and snapshot resume, exercised
headlessly through the B06 F0 acceptance framework: two-phase restore with
first-frame correctness, stale/corrupt/tampered snapshot files with backup
fallback, atomic-write crash safety at every storage fault step, locking
and permissions, save coalescing and the oversize ceiling, and per-section
migration chains including the agent-session worked example of [file 13,
§14.1.4].
"""
