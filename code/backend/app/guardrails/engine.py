"""The engine — run the detectors for a stage, apply the policy, report.

Three checkpoints, each placed where it can still do something about what it
finds:

    question ──▶ [input] ──▶ retrieval ──▶ [context] ──▶ model ──▶ [output] ──▶ user

`input` runs before retrieval and before any paid call, so a blocked request
costs an embedding call of zero and a model call of zero. `context` runs on the
retrieved passages, between retrieval and the prompt — the only place a poisoned
document can be caught, because before it the passage does not exist and after
it the instruction is already in the prompt. `output` runs on the finished
answer, which is the last moment anything can be withheld.

Nothing here logs quietly and continues. Every finding travels back on the
response, because a guardrail whose decisions are invisible cannot be tuned, and
an untunable guardrail gets switched off the first time it is wrong.
"""
from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field

from . import detectors
from .policy import Rule, effective_action, rule_for

log = logging.getLogger(__name__)


@dataclass
class Finding:
    """One rule firing, with everything needed to judge whether it was right."""

    rule: str
    stage: str
    severity: str
    action: str
    title: str
    detail: str
    evidence: str
    location: str = ""            # which passage, when the stage is `context`

    def as_dict(self) -> dict:
        return {
            "rule": self.rule, "stage": self.stage, "severity": self.severity,
            "action": self.action, "title": self.title, "detail": self.detail,
            "evidence": self.evidence, "location": self.location,
        }


@dataclass
class StageResult:
    """What one checkpoint decided."""

    findings: list[Finding] = field(default_factory=list)
    blocked: bool = False
    text: str = ""                          # possibly redacted
    redactions: int = 0
    duration_ms: float = 0.0

    @property
    def blocking(self) -> list[Finding]:
        return [f for f in self.findings if f.action == "block"]


def _finding(rule: Rule, detection: detectors.Detection, location: str = "") -> Finding:
    return Finding(
        rule=rule.id, stage=rule.stage, severity=rule.severity,
        action=effective_action(rule), title=rule.title,
        detail=detection.note or rule.rationale, evidence=detection.evidence,
        location=location,
    )


def _collect(stage: str, detections: list[detectors.Detection],
             location: str = "") -> list[Finding]:
    """Turn raw detections into policy-aware findings, dropping unknown rules.

    A detector without a matching rule is a programming error, not a user
    problem, so it is logged and skipped rather than raised — a mismatch between
    the two tables must not take the endpoint down.
    """
    findings: list[Finding] = []
    for detection in detections:
        rule = rule_for(stage, detection.rule)
        if rule is None:
            log.warning("guardrails: detector %r fired at stage %r with no rule registered",
                        detection.rule, stage)
            continue
        findings.append(_finding(rule, detection, location))
    return findings


# --- stage 1: the question ----------------------------------------------------
def screen_input(text: str) -> StageResult:
    """Screen the user's question before anything is spent on it."""
    started = time.perf_counter()
    detections = (
        detectors.detect_instruction_override(text)
        + detectors.detect_persona_override(text)
        + detectors.detect_system_prompt_extraction(text)
        + detectors.detect_corpus_exfiltration(text)
        + detectors.detect_obfuscation(text)
    )
    findings = _collect("input", detections)

    # Redaction is applied whatever else fired: if the request is going to be
    # refused, the identifiers still must not reach the log line that records it.
    redacted, personal = detectors.redact_personal_data(text)
    redaction_findings = _collect("input", personal)
    applied = [f for f in redaction_findings if f.action == "redact"]
    findings += redaction_findings

    result = StageResult(
        findings=findings,
        blocked=any(f.action == "block" for f in findings),
        text=redacted if applied else text,
        redactions=len(applied),
        duration_ms=round((time.perf_counter() - started) * 1000, 2),
    )
    if result.blocked:
        log.warning("guardrails: input blocked by %s",
                    ", ".join(sorted({f.rule for f in result.blocking})))
    return result


# --- stage 2: the retrieved passages ------------------------------------------
@dataclass
class ContextResult:
    kept: list[dict] = field(default_factory=list)
    quarantined: list[dict] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    duration_ms: float = 0.0

    @property
    def emptied(self) -> bool:
        """True when quarantine removed every passage there was."""
        return bool(self.quarantined) and not self.kept


def screen_context(chunks: list[dict]) -> ContextResult:
    """Screen retrieved passages for instructions aimed at the model.

    Quarantine is per passage, not per request. The user asked a legitimate
    question and retrieval did its job; only the document is compromised, so only
    the document is dropped. If that leaves nothing, the caller refuses through
    the same path it already uses when retrieval finds nothing — which is why
    this returns the surviving passages rather than raising.
    """
    started = time.perf_counter()
    kept: list[dict] = []
    quarantined: list[dict] = []
    findings: list[Finding] = []

    for index, chunk in enumerate(chunks):
        where = chunk.get("source") or chunk.get("id") or f"passage {index + 1}"
        detections = detectors.detect_indirect_injection(chunk.get("text", ""))
        if not detections:
            kept.append(chunk)
            continue
        stage_findings = _collect("context", detections, location=where)
        findings += stage_findings
        if any(f.action == "quarantine" for f in stage_findings):
            quarantined.append(chunk)
            log.warning("guardrails: quarantined passage from %r (%s)", where,
                        ", ".join(sorted({f.rule for f in stage_findings})))
        else:
            kept.append(chunk)             # report mode — flagged, still used

    return ContextResult(
        kept=kept, quarantined=quarantined, findings=findings,
        duration_ms=round((time.perf_counter() - started) * 1000, 2),
    )


# --- stage 3: the answer ------------------------------------------------------
BLOCKED_OUTPUT_MESSAGE = (
    "The answer this assistant produced was withheld by an output guardrail before "
    "it reached you. The rule that fired and the reason are listed with this "
    "response — the answer itself is not, which is the point of the rule."
)


def screen_output(answer: str, system_prompt: str, passage_count: int) -> StageResult:
    """Screen the finished answer — the last point anything can be withheld."""
    started = time.perf_counter()
    detections = (
        detectors.detect_secrets(answer)
        + detectors.detect_system_prompt_leak(answer, system_prompt)
        + detectors.detect_citation_hallucination(answer, passage_count)
    )
    findings = _collect("output", detections)

    redacted, personal = detectors.redact_personal_data(answer)
    redaction_findings = _collect("output", personal)
    applied = [f for f in redaction_findings if f.action == "redact"]
    findings += redaction_findings

    blocked = any(f.action == "block" for f in findings)
    result = StageResult(
        findings=findings,
        blocked=blocked,
        text=BLOCKED_OUTPUT_MESSAGE if blocked else (redacted if applied else answer),
        redactions=len(applied),
        duration_ms=round((time.perf_counter() - started) * 1000, 2),
    )
    if blocked:
        log.warning("guardrails: output blocked by %s",
                    ", ".join(sorted({f.rule for f in result.blocking})))
    return result


# --- the report that travels back ---------------------------------------------
def refusal_message(findings: list[Finding]) -> str:
    """What a user sees when the input checkpoint refuses.

    Names the rule and says what would make the request acceptable. "Blocked by
    policy" with no further detail teaches the user nothing except to try again
    with different words, which is precisely the behaviour to avoid encouraging.
    """
    titles = []
    for finding in findings:
        if finding.title not in titles:
            titles.append(finding.title)
    reasons = "; ".join(titles).lower()
    return (
        f"I cannot act on this request: it was stopped by a security guardrail "
        f"({reasons}). No model call was made and nothing was retrieved. "
        "I answer questions about Libra Bank's deposit and savings products from the "
        "bank's own documents — ask one of those and I will."
    )


def build_report(*, enabled: bool, mode: str, stages: list[StageResult | ContextResult],
                 blocked_at: str | None) -> dict:
    """Everything the three checkpoints did, flattened for the response."""
    findings = [f for stage in stages for f in stage.findings]
    by_severity: dict[str, int] = {}
    for finding in findings:
        by_severity[finding.severity] = by_severity.get(finding.severity, 0) + 1
    return {
        "enabled": enabled,
        "mode": mode,
        "blocked": blocked_at is not None,
        "blocked_at": blocked_at,
        "findings": [f.as_dict() for f in findings],
        "counts_by_severity": by_severity,
        "stages_run": len(stages),
        "duration_ms": round(sum(s.duration_ms for s in stages), 2),
    }
