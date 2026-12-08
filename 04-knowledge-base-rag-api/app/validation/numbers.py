"""Require numeric literals from claims to appear exactly in cited evidence."""

import re
from collections.abc import Mapping

from app.conversation.memory import HistoryLabel
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.evidence_schemas import EvidenceLabel
from app.texts.answering import VALIDATION_NUMBER_INVALID

_NUMBER = re.compile(r"(?<![A-Za-z])\d+(?:[.,]\d+)?(?![A-Za-z])")
_CURRENCY = re.compile(r"\b(?:USD|EUR|GBP)\b", re.IGNORECASE)


def _evidence_number_tokens(text: str) -> set[str]:
    """Collect whole numeric tokens from evidence text (not bare substrings)."""
    tokens = set(_NUMBER.findall(text))
    # Include comma/dot normalized aliases for the same magnitude.
    aliases: set[str] = set()
    for token in tokens:
        aliases.add(token)
        if "," in token:
            aliases.add(token.replace(",", "."))
        elif "." in token:
            aliases.add(token.replace(".", ","))
    return aliases


def _cited_excerpts(
    claim: AnswerClaim,
    labels: Mapping[str, EvidenceLabel],
    history_labels: Mapping[str, HistoryLabel] | None = None,
) -> str:
    """Join cited knowledge or USER-history excerpts for one claim."""
    excerpts: list[str] = []
    history = history_labels or {}
    for ref in claim.evidence_refs:
        label = labels.get(ref)
        if label is not None:
            excerpts.append(label.excerpt)
            continue
        history_label = history.get(ref)
        if history_label is not None:
            excerpts.append(history_label.excerpt)
    return "\n".join(excerpts)


def _is_attested(literal: str, attested: set[str]) -> bool:
    """Return whether a claim numeral matches an evidence token or alias."""
    alt = literal.replace(",", ".") if "," in literal else literal.replace(".", ",")
    return literal in attested or alt in attested


def unattested_numerals(
    answer: StructuredAnswer,
    labels: Mapping[str, EvidenceLabel],
    history_labels: Mapping[str, HistoryLabel] | None = None,
) -> list[tuple[str, tuple[str, ...]]]:
    """List (claim_id, unsupported numerals) for repair prompts."""
    rows: list[tuple[str, tuple[str, ...]]] = []
    for claim in answer.claims:
        attested = _evidence_number_tokens(
            _cited_excerpts(claim, labels, history_labels=history_labels)
        )
        bad = tuple(
            literal
            for literal in _NUMBER.findall(claim.text)
            if not _is_attested(literal, attested)
        )
        if bad:
            rows.append((claim.claim_id, bad))
    return rows


def strip_unattested_numerals(
    answer: StructuredAnswer,
    labels: Mapping[str, EvidenceLabel],
    history_labels: Mapping[str, HistoryLabel] | None = None,
) -> StructuredAnswer:
    """Drop claims that contain any numeral absent from cited evidence.

    Used after structured repair so unsupported literals are not rewritten into
    broken prose. Fully attested claims are kept unchanged.
    """
    kept: list[AnswerClaim] = []
    changed = False
    for claim in answer.claims:
        attested = _evidence_number_tokens(
            _cited_excerpts(claim, labels, history_labels=history_labels)
        )
        has_unattested = any(
            not _is_attested(literal, attested) for literal in _NUMBER.findall(claim.text)
        )
        if has_unattested:
            changed = True
            continue
        kept.append(claim)
    if not changed:
        return answer
    return answer.model_copy(update={"claims": tuple(kept)})


def _currency_bound_to_literal(
    claim_text: str, currency_match: re.Match[str], literals: list[str]
) -> str:
    """Bind a currency token to the nearest following (else preceding) numeral."""
    start = currency_match.end()
    following = _NUMBER.search(claim_text, start)
    if following is not None:
        return following.group(0)
    preceding = list(_NUMBER.finditer(claim_text[: currency_match.start()]))
    if preceding:
        return preceding[-1].group(0)
    return literals[0] if literals else ""


def check_numbers(
    answer: StructuredAnswer,
    labels: Mapping[str, EvidenceLabel],
    history_labels: Mapping[str, HistoryLabel] | None = None,
) -> list[str]:
    """Reject claims whose numeric literals are absent from cited excerpts."""
    issues: list[str] = []
    for claim in answer.claims:
        literals = _NUMBER.findall(claim.text)
        if not literals:
            continue
        joined = _cited_excerpts(claim, labels, history_labels=history_labels)
        attested = _evidence_number_tokens(joined)
        for literal in literals:
            if not _is_attested(literal, attested):
                issues.append(VALIDATION_NUMBER_INVALID)
                break
        for currency_match in _CURRENCY.finditer(claim.text):
            currency = currency_match.group(0)
            bound = _currency_bound_to_literal(claim.text, currency_match, literals)
            currency_ok = currency.upper() in joined.upper()
            dollar_ok = bool(bound) and f"${bound}" in joined
            if not currency_ok and not dollar_ok:
                issues.append(VALIDATION_NUMBER_INVALID)
                break
    return issues
