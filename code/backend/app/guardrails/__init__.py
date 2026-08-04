"""Guardrails — three checkpoints around the agent, each with a published policy.

    from .guardrails import screen_input, screen_context, screen_output

`detectors` finds things, `policy` decides what they are worth, `engine` runs the
two together at the right moment. Import from here; the split is an implementation
detail everywhere except the tests, which exercise the detectors directly.
"""
from .engine import (
    BLOCKED_OUTPUT_MESSAGE, ContextResult, Finding, StageResult, build_report,
    refusal_message, screen_context, screen_input, screen_output,
)
from .policy import RULES, policy_table

__all__ = [
    "BLOCKED_OUTPUT_MESSAGE", "ContextResult", "Finding", "RULES", "StageResult",
    "build_report", "policy_table", "refusal_message", "screen_context",
    "screen_input", "screen_output",
]
