"""B07-S1 acceptance scenario pack AC-01: recovery and terminal restoration.

Owns the exit-path matrix scenarios (Table 16.7 AC-01 / family AC-RECOVERY):
normal exit, cancellation chord, unhandled exception, partial backend
initialization, SIGTERM, SIGHUP, worker crash, and kill -9 of a worker, each
asserting restoration-before-diagnostics, complete terminal state reset, and
no leaked child processes (AVUI-TEST-030, AVUI-RUN-004/029, AVUI-BCK-002,
AVUI-REL-011/012).
"""
