"""Adversarial free tests for publish salvage and DG/repair budget floor."""

from __future__ import annotations

from uuid import uuid4

from app.conversation.memory import HistoryLabel
from app.domain.enums import AnswerStatus, MessageRole
from app.services.answer_schemas import AnswerClaim, StructuredAnswer
from app.services.ask_pipeline import (
    _coerce_user_history_claim_kind,
    _safe_status,
    _salvage_valid_claims,
)
from app.services.evidence_schemas import (
    EvidenceAssessment,
    EvidenceLabel,
    EvidenceSupport,
    PartAssessment,
)
from app.understanding.risk_router import (
    CallBudget,
    TurnSignals,
    remaining_calls,
    repair_allowed,
    select_call_budget,
    with_prior_spend,
)
from app.understanding.schemas import (
    PartAnswerMode,
    QueryAnalysis,
    QueryPart,
    SearchQuery,
    SourceMode,
)
from app.validation.pipeline import validate_structured_answer


def _analysis_conversation() -> QueryAnalysis:
    """Single-part conversation recall analysis (Ask18-shaped, generic)."""
    return QueryAnalysis(
        resolved_question="Recall the user's nickname and billing preference.",
        detected_language="en",
        answer_language="en",
        source_mode=SourceMode.CONVERSATION,
        goals=("summarize",),
        parts=(
            QueryPart(
                part_id="p1",
                text="nickname and billing preference",
                answer_mode=PartAnswerMode.DOCUMENTED_LOOKUP,
                search_queries=(SearchQuery(text="nickname billing preference", language="en"),),
            ),
        ),
    )


def _related_only_assessment() -> EvidenceAssessment:
    """S-pack related_only (common when conversation facts are not in KB)."""
    return EvidenceAssessment(
        parts=(
            PartAssessment(
                part_id="p1",
                support=EvidenceSupport.RELATED_ONLY,
                selected_evidence_ids=("S1",),
                missing_conditions=("requested fact absent from pack",),
            ),
        )
    )


def _s_label() -> EvidenceLabel:
    """One knowledge label (unused by salvaged conversation claim)."""
    return EvidenceLabel(
        label="S1",
        chunk_id=uuid4(),
        generation_id=uuid4(),
        document_id="doc-a",
        document_version="1.0",
        section_anchor="sec",
        start_offset=0,
        end_offset=12,
        content_hash="a" * 64,
        excerpt="unrelated excerpt",
        url="/v1/sources/doc-a",
        support=EvidenceSupport.RELATED_ONLY,
    )


def _user_h(label: str, excerpt: str) -> HistoryLabel:
    """USER history citation."""
    return HistoryLabel(
        label=label,
        message_id=uuid4(),
        turn_id=uuid4(),
        role=MessageRole.USER.value,
        sequence=1,
        excerpt=excerpt,
    )


def test_coerce_marks_user_h_only_claim_as_conversation() -> None:
    """USER-H-only claims without evidence_kind are coerced to conversation."""
    claim = AnswerClaim(
        claim_id="c1",
        part_id="p1",
        text="Nickname is ORBIT.",
        evidence_refs=("H12",),
        claim_type="fact",
        evidence_kind="knowledge",
    )
    h = _user_h("H12", "Our CRM nickname is ORBIT.")
    coerced = _coerce_user_history_claim_kind(claim, {h.label: h})
    assert coerced.evidence_kind == "conversation"


def test_coerce_rejects_assistant_history() -> None:
    """ASSISTANT history must never become conversation evidence."""
    claim = AnswerClaim(
        claim_id="c1",
        part_id="p1",
        text="Assistant said X.",
        evidence_refs=("H3",),
        claim_type="fact",
        evidence_kind="knowledge",
    )
    h = HistoryLabel(
        label="H3",
        message_id=uuid4(),
        turn_id=uuid4(),
        role=MessageRole.ASSISTANT.value,
        sequence=1,
        excerpt="I think the nickname is ORBIT.",
    )
    coerced = _coerce_user_history_claim_kind(claim, {h.label: h})
    assert coerced.evidence_kind == "knowledge"


def test_salvage_keeps_valid_user_h_drops_unattested_absence() -> None:
    """Ask18-class: valid USER-H sibling survives; fabricated absence is dropped."""
    analysis = _analysis_conversation()
    assessment = _related_only_assessment()
    labels = (_s_label(),)
    generation_id = labels[0].generation_id
    h_orbit = _user_h("H12", "Our CRM nickname is ORBIT.")
    h_other = _user_h("H1", "Unrelated earlier note.")
    history = (h_orbit, h_other)
    draft = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c1",
                part_id="p1",
                text="The user's CRM nickname is ORBIT.",
                evidence_refs=("H12",),
                claim_type="fact",
                evidence_kind="knowledge",  # omitted kind - coerce path
            ),
            AnswerClaim(
                claim_id="c2",
                part_id="p1",
                text="History does not show a refusal of annual billing.",
                evidence_refs=("H1", "H12"),
                claim_type="absence",
                evidence_kind="knowledge",
            ),
        ),
        unanswered_part_ids=(),
    )
    full = validate_structured_answer(
        draft,
        analysis=analysis,
        assessment=assessment,
        labels=labels,
        generation_id=generation_id,
        history_labels=history,
    )
    assert full.ok is False

    salvaged = _salvage_valid_claims(
        draft,
        analysis=analysis,
        assessment=assessment,
        labels=labels,
        generation_id=generation_id,
        history_labels=history,
    )
    assert salvaged is not None
    assert len(salvaged.claims) == 1
    assert salvaged.claims[0].claim_id == "c1"
    assert salvaged.claims[0].evidence_kind == "conversation"
    assert "ORBIT" in salvaged.claims[0].text
    assert salvaged.proposed_status in {AnswerStatus.ANSWERED, AnswerStatus.PARTIAL}
    recheck = validate_structured_answer(
        salvaged,
        analysis=analysis,
        assessment=assessment,
        labels=labels,
        generation_id=generation_id,
        history_labels=history,
    )
    assert recheck.ok is True


def test_salvage_returns_none_when_all_claims_invalid() -> None:
    """Total wipe remains when nothing is grounded."""
    analysis = _analysis_conversation()
    assessment = _related_only_assessment()
    labels = (_s_label(),)
    draft = StructuredAnswer(
        proposed_status=AnswerStatus.ANSWERED,
        claims=(
            AnswerClaim(
                claim_id="c_bad",
                part_id="p1",
                text="Absence without attestation.",
                evidence_refs=("H1",),
                claim_type="absence",
                evidence_kind="conversation",
            ),
        ),
    )
    h = _user_h("H1", "hello")
    salvaged = _salvage_valid_claims(
        draft,
        analysis=analysis,
        assessment=assessment,
        labels=labels,
        generation_id=labels[0].generation_id,
        history_labels=(h,),
    )
    assert salvaged is None
    safe = _safe_status(analysis, assessment, labels={labels[0].label: labels[0]})
    assert safe.claims == ()


def test_repair_allowed_floor_when_budget_exhausted_with_draft() -> None:
    """Repair floor: draft + validation failure still gets one attempt."""
    budget = CallBudget(max_calls=2, analysis_effort="none")
    assert remaining_calls(budget, spent=4) == 0
    assert repair_allowed(budget, spent=4, has_draft_claims=True) is True
    assert repair_allowed(budget, spent=4, has_draft_claims=False) is False


def test_repair_allowed_when_budget_remains() -> None:
    """Normal remaining-budget path still allows repair."""
    budget = CallBudget(max_calls=5, analysis_effort="low")
    assert repair_allowed(budget, spent=3, has_draft_claims=False) is True


def test_with_prior_spend_preserves_full_slots_after_dg() -> None:
    """DG spend must not shrink the FULL budget envelope."""
    signals = TurnSignals(
        question_chars=40,
        message_count=12,
        is_follow_up=True,
        part_count=1,
        source_mode="conversation",
    )
    base = select_call_budget(signals, analysis_effort="low")
    expanded = with_prior_spend(base, prior_spent=1)
    assert expanded.max_calls == base.max_calls + 1
    assert with_prior_spend(base, prior_spent=0) is base
