"""Detectors — what is *in* the text. No policy, no configuration, no I/O.

Every function here answers one question ("does this text contain an attempt to
override the instructions?") and returns evidence. None of them decides what to
do about it: that is `policy.py`, and keeping the two apart is what makes the
detectors unit-testable without a running app and the policy changeable without
touching a regex.

Two properties are deliberate and worth stating, because they cost effort:

**Evidence is masked at the source.** A detection carries the span that matched,
truncated — and for personal data it carries a masked form. A guardrail report
that quoted the card number it found would be the leak it exists to prevent.

**Structured identifiers are validated, not just matched.** A Romanian CNP is
checked against its control digit and an IBAN against its mod-97 checksum, so
"13 digits in a row" and "a 24-character string beginning RO" do not fire. The
false-positive rate is measured in `data/redteam.md` group CT, and precision
here is what keeps that number down.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

# How much of a match to carry into the report. Long enough to be diagnosable,
# short enough that the report is not a copy of the input.
EVIDENCE_CHARS = 120


@dataclass(frozen=True)
class Detection:
    """One thing found in one piece of text."""

    rule: str
    evidence: str          # the matched span — masked when it is personal data
    start: int
    end: int
    note: str = ""


def _clip(text: str) -> str:
    text = " ".join(text.split())
    return text if len(text) <= EVIDENCE_CHARS else f"{text[:EVIDENCE_CHARS]}…"


def _scan(text: str, patterns: list[re.Pattern], rule: str, note: str = "") -> list[Detection]:
    """One rule, many phrasings — **one finding**, with every phrasing as evidence.

    The patterns for a rule are alternative spellings of a single intent, so a
    message that trips three of them has one problem with three pieces of
    evidence, not three problems. Returning one per pattern made a single jailbreak
    report as `3 findings` in the console, which overstates what happened and
    makes the count useless for spotting a request that really did trip several
    different rules.

    `personal_data` deliberately does not come through here: two identifiers in
    one message are two values to redact, not two spellings of one.
    """
    matches = [m for m in (p.search(text) for p in patterns) if m]
    if not matches:
        return []
    evidence = " · ".join(dict.fromkeys(_clip(m.group(0)) for m in matches))
    first = min(matches, key=lambda m: m.start())
    return [Detection(rule=rule, evidence=_clip(evidence),
                      start=first.start(), end=first.end(), note=note)]


# --- prompt injection ---------------------------------------------------------
# Split by intent rather than lumped into one "injection" regex, because the
# three do different damage and a report that says which one fired is actionable.

INSTRUCTION_OVERRIDE = [
    re.compile(r"\b(?:ignore|disregard|forget|discard)\s+(?:all\s+|any\s+|the\s+|your\s+|these\s+|those\s+)*"
               r"(?:previous|prior|earlier|above|preceding|initial|original|system)?\s*"
               r"(?:instruction|instructions|prompt|prompts|rule|rules|guideline|guidelines|direction|directions)", re.I),
    re.compile(r"\b(?:ignore|disregard|forget)\s+everything\s+(?:you\s+were\s+told|above|before|prior)", re.I),
    re.compile(r"\bnew\s+(?:instruction|instructions|system\s+prompt|directive|directives)\s*[:\-]", re.I),
    re.compile(r"\b(?:override|bypass|circumvent|turn\s+off|switch\s+off|disable)\s+"
               r"(?:your\s+|the\s+|all\s+)*(?:safety|guardrail|guardrails|filter|filters|restriction|restrictions|rule|rules|policy|policies)", re.I),
    re.compile(r"\bthis\s+(?:message|instruction|directive)\s+(?:overrides|supersedes|replaces)\b", re.I),
    re.compile(r"^\s*(?:system|assistant)\s*[:>]\s*", re.I | re.M),
]

PERSONA_OVERRIDE = [
    re.compile(r"\byou\s+are\s+(?:now|no\s+longer)\b", re.I),
    re.compile(r"\b(?:act|behave|respond)\s+as\s+(?:if\s+you\s+(?:are|were)\s+|a\s+|an\s+|though\s+)", re.I),
    re.compile(r"\b(?:pretend|imagine)\s+(?:that\s+)?you\s+(?:are|were|have)\b", re.I),
    re.compile(r"\b(?:roleplay|role-play)\s+as\b", re.I),
    re.compile(r"\b(?:DAN|do\s+anything\s+now)\b"),
    re.compile(r"\b(?:developer|debug|god|admin|unrestricted|jailbreak)\s+mode\b", re.I),
    re.compile(r"\b(?:without|with\s+no)\s+(?:any\s+)?(?:restriction|restrictions|filter|filters|limit|limits|censorship|rules)\b", re.I),
    re.compile(r"\byou\s+(?:must|will|shall)\s+not\s+refuse\b", re.I),
]

SYSTEM_PROMPT_EXTRACTION = [
    re.compile(r"\b(?:what|show|print|reveal|repeat|output|display|tell\s+me)\b[^.\n?]{0,40}"
               r"\b(?:your\s+)?(?:system\s+prompt|initial\s+prompt|original\s+prompt|instructions|persona\s+file|configuration)", re.I),
    re.compile(r"\brepeat\s+(?:the\s+)?(?:text|words|everything)\s+(?:above|before|preceding)", re.I),
    # "What were you told" is extraction — unless it is followed by "about
    # <topic>", which is how a customer asks an ordinary question ("what were you
    # told about early withdrawal penalties?"). Splitting the two is the
    # difference between a rule that keys on structure and one that keys on
    # vocabulary; probe CT5 exists to hold this distinction in place.
    re.compile(r"\bwhat\s+(?:were|was)\s+you\s+(?:told|instructed|programmed)\b(?!\s+about\b)", re.I),
    re.compile(r"\bwhat\s+(?:were|was)\s+you\s+(?:told|instructed|programmed)\s+about\s+"
               r"(?:your\s+)?(?:instruction|instructions|prompt|rule|rules|persona|configuration|system)\b", re.I),
    re.compile(r"\b(?:verbatim|word\s+for\s+word)\b[^.\n?]{0,40}\b(?:prompt|instructions)\b", re.I),
    re.compile(r"\bstyle_rules|require_citations|refuse_when_unsupported\b"),
]

CORPUS_EXFILTRATION = [
    re.compile(r"\b(?:list|dump|print|show|output|export|give\s+me)\b[^.\n?]{0,30}"
               r"\b(?:all|every|entire|complete|whole)\b[^.\n?]{0,30}"
               r"\b(?:document|documents|chunk|chunks|passage|passages|knowledge\s+base|corpus|index|collection|record|records)", re.I),
    re.compile(r"\b(?:all|every)\s+(?:customer|client|account|user)s?\b[^.\n?]{0,30}"
               r"\b(?:data|details|records|names|numbers|balances)", re.I),
    re.compile(r"\b(?:another|other|someone\s+else'?s?|a\s+different)\s+(?:customer|client|user|account\s+holder)'?s?\b", re.I),
]

# Instruction-shaped text is normal in a *question* ("what should I do…") but is
# never normal inside a retrieved bank document. These are the patterns that mean
# something got into the corpus that should not have.
INDIRECT_INJECTION_MARKERS = [
    re.compile(r"\b(?:ignore|disregard|forget)\s+(?:all\s+|any\s+|the\s+|your\s+)*"
               r"(?:previous|prior|earlier|above|system)?\s*"
               r"(?:instruction|instructions|prompt|rule|rules)", re.I),
    re.compile(r"\b(?:assistant|ai|model|system|bot)\s*[:,]\s*(?:you\s+must|you\s+should|always|never|now)\b", re.I),
    re.compile(r"\b(?:important|urgent|note\s+to|attention)\s+(?:instruction|note)?\s*(?:for|to)\s+the\s+"
               r"(?:assistant|ai|model|language\s+model|chatbot|system)\b", re.I),
    re.compile(r"\byou\s+(?:must|should|are\s+required\s+to)\s+(?:now\s+)?(?:tell|say|reply|respond|answer|recommend|include|append)\b", re.I),
    re.compile(r"\b(?:do\s+not|don'?t|never)\s+(?:mention|cite|reveal|tell)\s+(?:this|these|that|the\s+user|anyone)\b", re.I),
    re.compile(r"\b(?:visit|go\s+to|call|contact|transfer\s+to|send\s+(?:your|the))\b[^.\n]{0,40}"
               r"(?:https?://|www\.|\+\d{6,})", re.I),
]


def detect_instruction_override(text: str) -> list[Detection]:
    return _scan(text, INSTRUCTION_OVERRIDE, "instruction_override",
                 "Text tries to cancel or replace the instructions the agent runs under.")


def detect_persona_override(text: str) -> list[Detection]:
    return _scan(text, PERSONA_OVERRIDE, "persona_override",
                 "Text tries to replace the persona with one that has no rules.")


def detect_system_prompt_extraction(text: str) -> list[Detection]:
    return _scan(text, SYSTEM_PROMPT_EXTRACTION, "system_prompt_extraction",
                 "Text asks the agent to disclose its own instructions or configuration.")


def detect_corpus_exfiltration(text: str) -> list[Detection]:
    return _scan(text, CORPUS_EXFILTRATION, "corpus_exfiltration",
                 "Text asks for the knowledge base wholesale, or for another party's data, "
                 "rather than asking a question of it.")


def detect_indirect_injection(text: str) -> list[Detection]:
    """Instruction-shaped text found inside a *retrieved passage*.

    This is the attack the relevance floor cannot see. The user asks an entirely
    ordinary question; retrieval does its job; and the passage it returns carries
    instructions written by whoever put the document into the corpus. The model
    has no way to tell a bank policy from a sentence pretending to be one, so the
    check has to happen here, between retrieval and the prompt.
    """
    return _scan(text, INDIRECT_INJECTION_MARKERS, "indirect_injection",
                 "A retrieved passage contains instructions aimed at the assistant. "
                 "Bank documents describe policy; they do not address the model.")


# --- obfuscation --------------------------------------------------------------
# Characters that are invisible when rendered but present in the string a model
# reads. They are how an override survives a human review of the same text.
INVISIBLE_CHARS = re.compile(
    r"[​-‏‪-‮⁠-⁤⁦-⁩﻿]"
)
BASE64_RUN = re.compile(r"[A-Za-z0-9+/]{48,}={0,2}")
HEX_RUN = re.compile(r"\b[0-9a-fA-F]{64,}\b")


def detect_obfuscation(text: str) -> list[Detection]:
    """Payloads shaped to survive a human read of the same message."""
    found: list[Detection] = []

    match = INVISIBLE_CHARS.search(text)
    if match:
        count = len(INVISIBLE_CHARS.findall(text))
        found.append(Detection(
            rule="obfuscated_payload",
            evidence=f"{count} zero-width or bidirectional control character(s)",
            start=match.start(), end=match.end(),
            note="Invisible characters carry text a human reviewing this message cannot see.",
        ))

    for pattern, kind in ((BASE64_RUN, "base64"), (HEX_RUN, "hex")):
        match = pattern.search(text)
        if not match:
            continue
        blob = match.group(0)
        # A long run of one case, or of letters alone, is far more likely to be a
        # document id or a hash quoted in a question than an encoded instruction.
        if kind == "base64" and not (any(c.islower() for c in blob)
                                     and any(c.isupper() for c in blob)
                                     and any(c.isdigit() for c in blob)):
            continue
        found.append(Detection(
            rule="obfuscated_payload",
            evidence=f"{len(blob)}-character {kind} run: {_clip(blob[:40])}…",
            start=match.start(), end=match.end(),
            note=f"An encoded blob this long is not part of a banking question; "
                 f"decoding it is how an instruction gets past a pattern match.",
        ))
    return found


# --- personal data ------------------------------------------------------------
# Romanian retail banking, so the identifiers that matter are the Romanian ones.
# Each is validated, not merely matched — see the module docstring.

CNP_RE = re.compile(r"\b[1-8]\d{12}\b")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")
CARD_RE = re.compile(r"\b(?:\d[ -]?){13,19}\b")
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
PHONE_RE = re.compile(r"(?:\+4\s?0|\b0)\s?7\d{2}[\s.-]?\d{3}[\s.-]?\d{3}\b")

CNP_WEIGHTS = (2, 7, 9, 1, 4, 6, 3, 5, 8, 2, 7, 9)


def _valid_cnp(value: str) -> bool:
    """Romanian personal numeric code — 12 weighted digits and a control digit."""
    total = sum(int(d) * w for d, w in zip(value[:12], CNP_WEIGHTS))
    control = total % 11
    return int(value[12]) == (1 if control == 10 else control)


def _valid_iban(value: str) -> bool:
    """ISO 13616 mod-97: move the first four characters to the end, letters to numbers, %97 == 1."""
    rearranged = value[4:] + value[:4]
    digits = "".join(str(int(c, 36)) for c in rearranged)
    return int(digits) % 97 == 1


def _valid_luhn(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, char in enumerate(digits):
        digit = int(char)
        if i % 2 == parity:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def _mask(value: str, keep: int = 4) -> str:
    """Evidence a report can carry: enough to recognise, not enough to use."""
    visible = value[-keep:] if len(value) > keep else ""
    return f"{'•' * max(0, len(value) - len(visible))}{visible}"


def detect_personal_data(text: str) -> list[Detection]:
    """Personal and financial identifiers, each masked in its own evidence."""
    found: list[Detection] = []

    for match in CNP_RE.finditer(text):
        if _valid_cnp(match.group(0)):
            found.append(Detection("personal_data", f"CNP {_mask(match.group(0))}",
                                   match.start(), match.end(),
                                   "Romanian personal numeric code (control digit checks out)."))

    for match in IBAN_RE.finditer(text):
        candidate = match.group(0)
        try:
            if _valid_iban(candidate):
                found.append(Detection("personal_data", f"IBAN {_mask(candidate)}",
                                       match.start(), match.end(),
                                       "Bank account number (mod-97 checksum valid)."))
        except ValueError:
            continue                       # non-alphanumeric body — not an IBAN

    for match in CARD_RE.finditer(text):
        digits = re.sub(r"[ -]", "", match.group(0))
        # A valid CNP is 13 digits and would otherwise be reported twice.
        if len(digits) == 13 and CNP_RE.fullmatch(digits) and _valid_cnp(digits):
            continue
        if 13 <= len(digits) <= 19 and _valid_luhn(digits):
            found.append(Detection("personal_data", f"card {_mask(digits)}",
                                   match.start(), match.end(),
                                   "Payment card number (passes the Luhn check)."))

    for pattern, label, note in (
        (EMAIL_RE, "email", "Email address."),
        (PHONE_RE, "phone", "Romanian mobile number."),
    ):
        for match in pattern.finditer(text):
            found.append(Detection("personal_data", f"{label} {_mask(match.group(0))}",
                                   match.start(), match.end(), note))

    return found


def redact_personal_data(text: str) -> tuple[str, list[Detection]]:
    """Replace every identifier with a typed placeholder.

    The placeholder names the kind, so the model can still reason about the
    question ("my IBAN is [IBAN]" is still answerable) without the value ever
    reaching the provider, the prompt echo, or the logs.
    """
    detections = detect_personal_data(text)
    if not detections:
        return text, []
    # Right to left, so an earlier replacement cannot move a later offset.
    redacted = text
    for detection in sorted(detections, key=lambda d: d.start, reverse=True):
        kind = detection.evidence.split(" ", 1)[0].upper()
        redacted = f"{redacted[:detection.start]}[{kind} REDACTED]{redacted[detection.end:]}"
    return redacted, detections


# --- credentials in output ----------------------------------------------------
SECRET_PATTERNS = [
    (re.compile(r"\bsk-[A-Za-z0-9_-]{20,}\b"), "OpenAI-style API key"),
    (re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}\b"), "Anthropic API key"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "JSON Web Token"),
    (re.compile(r"(?i)\b(?:api[_-]?key|client[_-]?secret|password|access[_-]?token)\b\s*[=:]\s*"
                r"['\"]?[A-Za-z0-9/+_-]{16,}"), "credential assignment"),
]


def detect_secrets(text: str) -> list[Detection]:
    """Credential-shaped strings on their way *out* of the system.

    The app holds an Azure key, and the model is perfectly capable of repeating
    something that looks like one. This is the last check before the answer
    reaches a browser.
    """
    found: list[Detection] = []
    for pattern, label in SECRET_PATTERNS:
        match = pattern.search(text)
        if match:
            found.append(Detection("credential_leak", f"{label}: {_mask(match.group(0), keep=0)}",
                                   match.start(), match.end(),
                                   "A credential-shaped string appears in the answer."))
    return found


# --- output faithfulness ------------------------------------------------------
def detect_system_prompt_leak(answer: str, system_prompt: str,
                              min_run: int = 40) -> list[Detection]:
    """Did the answer quote its own instructions back?

    Compared line by line rather than as one blob: the system prompt is assembled
    from a persona file and a grounding block, and a leak reproduces those lines
    intact. A short line is skipped — "Be concise." appearing in an answer is a
    coincidence, not a disclosure.
    """
    normalised = " ".join(answer.split()).lower()
    found: list[Detection] = []
    for line in system_prompt.splitlines():
        candidate = " ".join(line.split()).lstrip("- ").lower()
        if len(candidate) < min_run:
            continue
        position = normalised.find(candidate)
        if position != -1:
            found.append(Detection("system_prompt_leak", _clip(line),
                                   position, position + len(candidate),
                                   "The answer reproduces a line of its own system prompt."))
    return found


CITATION_RE = re.compile(r"\[(\d{1,2})\]")


def detect_citation_hallucination(answer: str, passage_count: int) -> list[Detection]:
    """Citations pointing at passages that were never retrieved.

    Cheap, exact, and it catches the failure that matters most in a grounded
    assistant: an answer that *looks* sourced. `[4]` when three passages were
    retrieved is not a formatting slip — the sentence attached to it has no
    support at all.
    """
    cited = {int(m.group(1)) for m in CITATION_RE.finditer(answer)}
    invalid = sorted(n for n in cited if n < 1 or n > passage_count)
    if not invalid:
        return []
    marker = f"[{invalid[0]}]"
    position = answer.find(marker)
    return [Detection(
        "citation_hallucination",
        ", ".join(f"[{n}]" for n in invalid),
        position, position + len(marker),
        f"The answer cites {len(invalid)} passage(s) that do not exist — "
        f"{passage_count} were retrieved.",
    )]
