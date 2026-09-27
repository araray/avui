"""AC-12 (AC-AGENT) acceptance scenario pack: agent approval flow.

Table 16.7 scenario AC-12 — the agent approval flow end to end, exercised
headlessly through the B06 F0 acceptance framework: an agent-harness fixture
issuing destructive/high-risk tool calls over the protocol-neutral control
plane with scripted approve, deny, and timeout decisions; the approval
overlay lifecycle of [file 09, §10.3.1]; correlated audit/transcript records
per [file 10, §11.7.3] with policy redaction; remembered scope and grant
revocation; and the cancellation chord policy of [RAT §6] under virtual
time.
"""
