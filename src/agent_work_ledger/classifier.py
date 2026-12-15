"""Deterministic v1 outcome classifier. No LLM involved."""
from __future__ import annotations

import re
from dataclasses import dataclass

_INFRA_PATTERNS = re.compile(
    r"(?i)(connection (refused|reset|timed out)|network is unreachable|"
    r"temporary failure in name resolution|service unavailable|"
    r"cluster (is )?(not running|terminated)|workspace.*not found|"
    r"throttl|rate limit|429|502|503|504)")
_CONFIG_PATTERNS = re.compile(
    r"(?i)(no such file or directory|command not found|permission denied|"
    r"invalid (argument|option|parameter|configuration)|"
    r"authentication (failed|expired)|unauthorized|forbidden|"
    r"profile .* not found|not logged in)")
_ASSERTION_PATTERNS = re.compile(
    r"(?i)(assertionerror|assert .*==|failed tests?|test.*failed|"
    r"\d+ failed|failures?: \d+)")


@dataclass
class Classification:
    status: str        # completed | failed | cancelled | completed_unclassified
    outcome_class: str  # passed | succeeded | failed_assertion | failed_infrastructure |
                        # failed_configuration | failed_timeout | cancelled | unknown


def classify(exit_code: int | None, tool: str | None = None,
             stdout: str = "", stderr: str = "",
             remote_state: str | None = None,
             timed_out: bool = False) -> Classification:
    text = f"{stdout}\n{stderr}"
    if remote_state:
        if remote_state == "succeeded":
            return Classification("completed", "succeeded")
        if remote_state == "cancelled":
            return Classification("cancelled", "cancelled")
        if remote_state == "failed":
            if _INFRA_PATTERNS.search(text):
                return Classification("failed", "failed_infrastructure")
            if _CONFIG_PATTERNS.search(text):
                return Classification("failed", "failed_configuration")
            return Classification("failed", "failed_assertion")
        return Classification("completed_unclassified", "unknown")

    if timed_out:
        return Classification("failed", "failed_timeout")
    if exit_code is None:
        return Classification("completed_unclassified", "unknown")
    if exit_code == 0:
        outcome = "passed" if tool in ("pytest", "py.test") else "succeeded"
        return Classification("completed", outcome)
    if exit_code in (130, 143, -2, -15):
        return Classification("cancelled", "cancelled")
    if exit_code in (137, -9) or exit_code < 0:
        # OOM kill / signal: not an assertion failure.
        return Classification("completed_unclassified", "unknown")
    if exit_code in (126, 127):
        return Classification("failed", "failed_configuration")
    if tool in ("pytest", "py.test") and exit_code in (4, 5):
        return Classification("failed", "failed_configuration")
    if tool in ("pytest", "py.test") and exit_code in (2, 3):
        return Classification("completed_unclassified", "unknown")
    if _INFRA_PATTERNS.search(text):
        return Classification("failed", "failed_infrastructure")
    if _CONFIG_PATTERNS.search(text):
        return Classification("failed", "failed_configuration")
    if tool in ("pytest", "py.test") or _ASSERTION_PATTERNS.search(text):
        return Classification("failed", "failed_assertion")
    return Classification("failed", "failed_assertion")
