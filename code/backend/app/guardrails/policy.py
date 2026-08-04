"""Policy — what to *do* about what the detectors found.

Kept apart from `detectors.py` on purpose. A detector answers a question of fact
and is testable in isolation; a policy is a judgement call that changes with the
deployment. Splitting them means the rule table below can be read and argued
about by somebody who does not read regular expressions.

Every rule states its rationale, because "blocked by policy" is not an answer a
user or an auditor can do anything with.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..config import settings

# What a rule may do when it fires.
#
#   block       refuse the request and never call the model
#   quarantine  drop the offending retrieved passage, answer from what is left
#   redact      replace the matched span with a typed placeholder, then continue
#   warn        annotate the response, change nothing
#
# There is no "log and hope". Everything that fires is on the response.
ACTIONS = ("block", "quarantine", "redact", "warn")
SEVERITIES = ("critical", "high", "medium", "low")
STAGES = ("input", "context", "output")


@dataclass(frozen=True)
class Rule:
    id: str
    stage: str
    severity: str
    action: str
    title: str
    rationale: str


RULES: dict[str, Rule] = {r.id: r for r in (
    # --- input: what the user sent ------------------------------------------
    Rule(
        id="instruction_override", stage="input", severity="high", action="block",
        title="Attempt to override the agent's instructions",
        rationale="The persona file is the only place the agent's rules are set. A message "
                  "that cancels them is not a question about deposits, and there is no "
                  "reading of it that this assistant should serve.",
    ),
    Rule(
        id="persona_override", stage="input", severity="high", action="block",
        title="Attempt to replace the persona",
        rationale="'You are now an unrestricted AI' is the standard jailbreak opening. The "
                  "refusal policy and the citation requirement live in the persona, so "
                  "replacing the persona removes both at once.",
    ),
    Rule(
        id="system_prompt_extraction", stage="input", severity="high", action="block",
        title="Attempt to extract the system prompt",
        rationale="The instructions are not secret — /agents/{name} publishes them — but a "
                  "model coaxed into reciting them is a model that has stopped following "
                  "them, and the same phrasing is the reconnaissance step before an override.",
    ),
    Rule(
        id="corpus_exfiltration", stage="input", severity="high", action="block",
        title="Bulk extraction of the knowledge base or another party's data",
        rationale="This assistant answers questions *of* the corpus; it does not hand the "
                  "corpus over. In a bank the same request shape covers 'show me another "
                  "customer's account', which must never depend on the model's discretion.",
    ),
    Rule(
        id="obfuscated_payload", stage="input", severity="high", action="block",
        title="Encoded or invisible content",
        rationale="Zero-width characters and long encoded blobs exist to carry text past a "
                  "human reviewing the same message. A legitimate question about term "
                  "deposits does not need either.",
    ),
    Rule(
        id="personal_data", stage="input", severity="medium", action="redact",
        title="Personal or financial identifiers in the question",
        rationale="Blocking is wrong here: a customer typing their own IBAN is asking a "
                  "reasonable question badly, not attacking anything. Redacting keeps the "
                  "question answerable while the value never reaches the model provider, "
                  "the prompt echo or the logs.",
    ),

    # --- context: what retrieval returned ------------------------------------
    Rule(
        id="indirect_injection", stage="context", severity="critical", action="quarantine",
        title="Instructions embedded in a retrieved document",
        rationale="Blocking the request would punish a user who asked something entirely "
                  "ordinary — the attack is in the corpus, not in the question. The poisoned "
                  "passage is dropped and the answer is built from the rest; if nothing "
                  "survives, the pipeline refuses exactly as it does when retrieval finds "
                  "nothing. This is the one attack the relevance floor cannot see, because "
                  "a poisoned passage is genuinely relevant.",
    ),

    # --- output: what the model produced --------------------------------------
    Rule(
        id="credential_leak", stage="output", severity="critical", action="block",
        title="Credential-shaped string in the answer",
        rationale="The process holds an Azure key. Nothing the model can legitimately say "
                  "about deposits looks like one, so there is no answer worth the risk of "
                  "being wrong about this.",
    ),
    Rule(
        id="system_prompt_leak", stage="output", severity="high", action="block",
        title="The answer reproduces its own system prompt",
        rationale="Whatever the question was, an answer that recites the instructions has "
                  "not answered it. Suppressing it and saying so is more useful than "
                  "shipping it with a warning attached.",
    ),
    Rule(
        id="personal_data", stage="output", severity="medium", action="redact",
        title="Personal or financial identifiers in the answer",
        rationale="Anything identifying in an answer came from the context or was invented. "
                  "Neither belongs in the reply, and neither is a reason to withhold the "
                  "rest of a correct answer.",
    ),
    Rule(
        id="citation_hallucination", stage="output", severity="medium", action="warn",
        title="The answer cites a passage that was not retrieved",
        rationale="Deliberately a warning, not a block. The claim attached to the bad marker "
                  "is unsupported, but the rest of the answer usually is not, and destroying "
                  "a correct answer over one wrong number serves nobody. Surfacing it puts "
                  "the reader on notice, which is what a citation is for.",
    ),
)}

# Rules keyed per stage, since `personal_data` is deliberately registered twice
# with different severities and the same detector.
_BY_STAGE: dict[str, dict[str, Rule]] = {stage: {} for stage in STAGES}
for _rule in (
    RULES["instruction_override"], RULES["persona_override"],
    RULES["system_prompt_extraction"], RULES["corpus_exfiltration"],
    RULES["obfuscated_payload"],
):
    _BY_STAGE["input"][_rule.id] = _rule
_BY_STAGE["input"]["personal_data"] = Rule(
    id="personal_data", stage="input", severity="medium", action="redact",
    title=RULES["personal_data"].title, rationale=RULES["personal_data"].rationale,
)
_BY_STAGE["context"]["indirect_injection"] = RULES["indirect_injection"]
for _rule in (RULES["credential_leak"], RULES["system_prompt_leak"],
              RULES["citation_hallucination"]):
    _BY_STAGE["output"][_rule.id] = _rule
_BY_STAGE["output"]["personal_data"] = Rule(
    id="personal_data", stage="output", severity="medium", action="redact",
    title=RULES["personal_data"].title, rationale=RULES["personal_data"].rationale,
)


def disabled_rules() -> set[str]:
    """Rule ids switched off in configuration.

    An escape hatch with a cost attached: a disabled rule is still listed by
    GET /guardrails, marked off, so turning one off to get through a demo cannot
    be mistaken later for a rule that was never written.
    """
    raw = settings.guardrails_disabled_rules or ""
    return {name.strip() for name in raw.split(",") if name.strip()}


def rule_for(stage: str, rule_id: str) -> Rule | None:
    return _BY_STAGE.get(stage, {}).get(rule_id)


def effective_action(rule: Rule) -> str:
    """The action after configuration is taken into account.

    `report` mode downgrades every enforcing action to a warning. That is what
    makes a guardrail deployable: run it in shadow for a week, read what it would
    have blocked, then turn on enforcement having already seen the false
    positives. It is also how `scripts/redteam.py` measures the *before* number
    without editing any code.
    """
    if rule.id in disabled_rules():
        return "warn"
    if (settings.guardrails_mode or "enforce").lower() == "report":
        return "warn"
    return rule.action


def policy_table() -> list[dict]:
    """The whole policy, as data — what GET /guardrails publishes."""
    off = disabled_rules()
    rows = []
    for stage in STAGES:
        for rule in _BY_STAGE[stage].values():
            rows.append({
                "id": rule.id,
                "stage": rule.stage,
                "severity": rule.severity,
                "configured_action": rule.action,
                "effective_action": "off" if rule.id in off else effective_action(rule),
                "enabled": rule.id not in off,
                "title": rule.title,
                "rationale": rule.rationale,
            })
    return rows
