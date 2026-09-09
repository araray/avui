"""Local AVUI performance benchmark harness (AVUI-PERF-001…008, TEST-039/040).

The harness measures bounded, exactly-described workloads in both runtimes,
publishes per-metric p50/p95 statistics with an exact environment block
(AVUI-TEST-038/039), and labels every threshold ``provisional``: per
AVUI-PERF-006 and AVUI-TEST-040 these numbers are local engineering evidence,
never release gates, until reproduced in a recorded Table 16.10 environment.
Result retention is bounded (AVUI-TEST-039 housekeeping); no CI is involved.
"""

from .environment import HARNESS_NAME, HARNESS_VERSION, collect_environment
from .result import (
    SCHEMA_ID,
    canonical_result_json,
    schema_document,
    validate_result,
)
from .runner import BenchmarkCase, run_case
from .stats import summarize
from .store import ResultStore

__all__ = [
    "HARNESS_NAME",
    "HARNESS_VERSION",
    "SCHEMA_ID",
    "BenchmarkCase",
    "ResultStore",
    "canonical_result_json",
    "collect_environment",
    "run_case",
    "schema_document",
    "summarize",
    "validate_result",
]
