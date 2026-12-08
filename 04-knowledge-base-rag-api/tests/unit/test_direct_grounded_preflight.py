"""Free preflight: direct-grounded call counts and fail-closed FULL fallback."""

from __future__ import annotations

from types import SimpleNamespace
from uuid import uuid4

import pytest

from app.config import get_settings
from app.conversation.memory import HistoryLabel
from app.domain.enums import AnswerStatus, MessageRole
from app.observability.latency import StageName, StageOutcome
from app.retrieval.models import (
    HydratedChunk,
    PackedEvidence,
    RankedHit,
    RetrievalTrace,
    ScoreType,
    SearchMode,
)
from app.services import ask_pipeline
from app.services.ask_pipeline import ask
from app.services.direct_grounded import DirectGroundedResult
from app.services.retrieval import RetrievalService
from tests.support.stub_llm import StubLlmProvider


def _hit(
    *,
    authority: str = "canonical",
    document_id: str = "catalog-a",
    score: float = 0.9,
    exception: bool = False,
    text: str = "CatalogItem period total is 120 USD.",
) -> tuple[RankedHit, str]:
    """Build one ranked hit plus excerpt text."""
    hit = RankedHit(
        chunk_id=uuid4(),
        score=score,
        score_type=ScoreType.RRF,
        generation_id=uuid4(),
        document_id=document_id,
        document_version="1.0",
        section_id=uuid4(),
        section_anchor="totals",
        authority=authority,
        content_hash="a" * 64,
        start_offset=0,
        end_offset=len(text),
        is_exception=exception,
    )
    return hit, text


def _pack(*items: tuple[RankedHit, str]) -> PackedEvidence:
    """Build a production-shaped packed evidence set."""
    generation_id = items[0][0].generation_id if items else uuid4()
    hydrated = tuple(
        HydratedChunk(
            hit=hit,
            text=text,
            token_count=max(1, len(text.split())),
            kind="child",
            document_row_id=uuid4(),
            role="candidate",
        )
        for hit, text in items
    )
    return PackedEvidence(
        generation_id=generation_id,
        collection_name="kb_test",
        mode=SearchMode.HYBRID,
        items=hydrated,
        token_count=sum(item.token_count for item in hydrated),
        discarded=(),
    )


def _trace(question: str, packed: PackedEvidence) -> RetrievalTrace:
    """Wrap packed evidence in a retrieval trace."""
    return RetrievalTrace(
        question=question,
        dense_query=question,
        sparse_query=question,
        mode=SearchMode.HYBRID,
        generation_id=packed.generation_id,
        collection_name=packed.collection_name,
        fused_hits=tuple(item.hit for item in packed.items),
        packed=packed,
        provider_embedding_calls=1,
    )


def _settings_on() -> object:
    """Process-local settings with direct route enabled."""
    base = get_settings()
    return base.model_copy(update={"direct_grounded_route": "on"})


@pytest.fixture
def stub_llm(monkeypatch: pytest.MonkeyPatch) -> StubLlmProvider:
    """Install StubLlmProvider for ask_pipeline."""
    provider = StubLlmProvider()

    async def _close() -> None:
        """No-op close for ask finally."""
        return None

    provider.close = _close  # type: ignore[method-assign]
    monkeypatch.setattr(ask_pipeline, "_llm_provider", lambda _settings: provider)
    return provider


@pytest.mark.asyncio
async def test_ordinary_direct_plus_verify_two_llm_calls(
    monkeypatch: pytest.MonkeyPatch,
    stub_llm: StubLlmProvider,
) -> None:
    """Ordinary factual: direct + verify; no assess/answer; nonempty assessment."""
    question = "What is the CatalogItem period total?"
    packed = _pack(
        _hit(authority="canonical", document_id="doc-a"),
        _hit(authority="guide", document_id="doc-b", score=0.5, text="Guide notes 120."),
    )
    trace = _trace(question, packed)

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Return the stubbed raw-retrieve pack."""
        return trace

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Guard against unexpected FULL retrieval."""
        raise AssertionError("FULL retrieve_parts must not run on direct success")

    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    original_direct = stub_llm._direct

    def _direct_plain(prompt: str, reasoning_effort: object) -> DirectGroundedResult:
        """Keep ordinary answered claims; verify still runs for answered status."""
        result = original_direct(prompt, reasoning_effort)  # type: ignore[arg-type]
        if result.escalate_reason != "none":
            return result
        return result.model_copy(
            update={
                "risk_tags": (),
                "claims": tuple(
                    claim.model_copy(update={"risk_tags": (), "claim_type": "fact"})
                    for claim in result.claims
                ),
            }
        )

    stub_llm._direct = _direct_plain  # type: ignore[method-assign]

    result = await ask(
        question,
        corpus_name="test",
        settings=_settings_on(),  # type: ignore[arg-type]
        database=SimpleNamespace(),  # type: ignore[arg-type]
        index=SimpleNamespace(),  # type: ignore[arg-type]
        embeddings=SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert "direct_grounded" in result.answer.trace_notes
    assert result.answer.llm_calls == 2
    assert stub_llm.calls == 2
    assert result.assessment is not None
    assert result.assessment.parts
    assert result.analysis is not None
    stages = {meta.llm_stage for meta in result.llm_call_metadata}
    stage_values = {s.value if s else None for s in stages}
    assert "direct_grounded" in stage_values
    assert "verification" in stage_values
    assert "assessment" not in stage_values
    assert "answer" not in stage_values


@pytest.mark.asyncio
async def test_numeric_direct_at_most_two_calls(
    monkeypatch: pytest.MonkeyPatch,
    stub_llm: StubLlmProvider,
) -> None:
    """Numeric/unit-sensitive: direct + verify only (≤2 logical calls)."""
    question = "What is the CatalogItem period total in USD?"
    packed = _pack(_hit(text="CatalogItem period total is 120 USD."))
    trace = _trace(question, packed)

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Return the stubbed raw-retrieve pack."""
        return trace

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Guard against unexpected FULL retrieval."""
        raise AssertionError("FULL retrieve_parts must not run on direct success")

    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    result = await ask(
        question,
        corpus_name="test",
        settings=_settings_on(),  # type: ignore[arg-type]
        database=SimpleNamespace(),  # type: ignore[arg-type]
        index=SimpleNamespace(),  # type: ignore[arg-type]
        embeddings=SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert "direct_grounded" in result.answer.trace_notes
    assert result.answer.llm_calls <= 2
    assert stub_llm.calls <= 2
    assert result.answer.status is not AnswerStatus.ERROR


@pytest.mark.asyncio
async def test_multipart_escalates_to_full_without_publishing_candidate(
    monkeypatch: pytest.MonkeyPatch,
    stub_llm: StubLlmProvider,
) -> None:
    """Multipart stub escalates; candidate discarded; FULL analyze runs."""
    question = "What is CatalogItem A and what is CatalogItem B period?"
    packed = _pack(_hit(), _hit(document_id="doc-b", authority="guide"))
    direct_trace = _trace(question, packed)
    full_trace = _trace(question, packed)
    calls = {"retrieve_parts": 0}

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Return the stubbed raw-retrieve pack."""
        return direct_trace

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Count FULL retrieve_parts invocations."""
        calls["retrieve_parts"] += 1
        return full_trace

    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    result = await ask(
        question,
        corpus_name="test",
        settings=_settings_on(),  # type: ignore[arg-type]
        database=SimpleNamespace(),  # type: ignore[arg-type]
        index=SimpleNamespace(),  # type: ignore[arg-type]
        embeddings=SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert any(note.startswith("direct_grounded_fallback:") for note in result.answer.trace_notes)
    assert "direct_grounded" not in result.answer.trace_notes
    assert calls["retrieve_parts"] >= 1
    assert stub_llm.calls >= 2  # direct attempt + FULL analysis (+ more)


@pytest.mark.asyncio
async def test_invalid_citation_discards_candidate(
    monkeypatch: pytest.MonkeyPatch,
    stub_llm: StubLlmProvider,
) -> None:
    """Bad evidence_refs must not publish the direct candidate."""
    question = "What is the CatalogItem period total?"
    packed = _pack(_hit())
    trace = _trace(question, packed)
    calls = {"retrieve_parts": 0}

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Return the stubbed raw-retrieve pack."""
        return trace

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Count FULL retrieve_parts invocations."""
        calls["retrieve_parts"] += 1
        return trace

    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    original = stub_llm._direct

    def _bad_cite(prompt: str, reasoning_effort: object) -> DirectGroundedResult:
        """Force an invalid citation on an otherwise ordinary result."""
        result = original(prompt, reasoning_effort)  # type: ignore[arg-type]
        if not result.claims:
            return result
        bad_claims = tuple(
            claim.model_copy(update={"evidence_refs": ("S99",)}) for claim in result.claims
        )
        return result.model_copy(update={"claims": bad_claims, "escalate_reason": "none"})

    stub_llm._direct = _bad_cite  # type: ignore[method-assign]

    result = await ask(
        question,
        corpus_name="test",
        settings=_settings_on(),  # type: ignore[arg-type]
        database=SimpleNamespace(),  # type: ignore[arg-type]
        index=SimpleNamespace(),  # type: ignore[arg-type]
        embeddings=SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert any("direct_grounded_fallback:validation:" in n for n in result.answer.trace_notes)
    assert "direct_grounded" not in result.answer.trace_notes
    assert calls["retrieve_parts"] >= 1


@pytest.mark.asyncio
async def test_empty_pack_skips_direct_llm(
    monkeypatch: pytest.MonkeyPatch,
    stub_llm: StubLlmProvider,
) -> None:
    """Empty first pack must not call the direct LLM; FULL continues."""
    question = "What is the CatalogItem period total?"
    empty = PackedEvidence(
        generation_id=uuid4(),
        collection_name="kb_test",
        mode=SearchMode.HYBRID,
        items=(),
        token_count=0,
    )
    direct_trace = _trace(question, empty)
    full_pack = _pack(_hit())
    full_trace = _trace(question, full_pack)

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Return the stubbed raw-retrieve pack."""
        return direct_trace

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Return the stubbed multipart retrieval pack."""
        return full_trace

    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    result = await ask(
        question,
        corpus_name="test",
        settings=_settings_on(),  # type: ignore[arg-type]
        database=SimpleNamespace(),  # type: ignore[arg-type]
        index=SimpleNamespace(),  # type: ignore[arg-type]
        embeddings=SimpleNamespace(),  # type: ignore[arg-type]
    )
    assert "direct_grounded_fallback:empty_pack" in result.answer.trace_notes
    # First LLM should be analysis (FULL), not direct_grounded-only success
    assert "direct_grounded" not in result.answer.trace_notes
    stages = [m.llm_stage.value if m.llm_stage else None for m in result.llm_call_metadata]
    assert "direct_grounded" not in stages


@pytest.mark.asyncio
async def test_singular_anaphor_with_user_history_still_runs_direct(
    monkeypatch: pytest.MonkeyPatch,
    stub_llm: StubLlmProvider,
) -> None:
    """EN anaphor + USER history no longer pre-skips DG (typed referent path owns clarify)."""
    question = "What about that one?"
    packed = _pack(_hit())
    direct_trace = _trace(question, packed)
    full_trace = _trace(question, packed)
    retrieve_calls = {"n": 0}

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Speculative DG retrieve must still run without EN-anaphor pre-skip."""
        retrieve_calls["n"] += 1
        return direct_trace

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """FULL path available if DG escalates."""
        return full_trace

    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    history = (
        HistoryLabel(
            label="H1",
            message_id=uuid4(),
            turn_id=uuid4(),
            role=MessageRole.USER.value,
            sequence=1,
            excerpt="Orbit members are Alice and Bob.",
        ),
    )
    result = await ask(
        question,
        corpus_name="test",
        settings=_settings_on(),  # type: ignore[arg-type]
        database=SimpleNamespace(),  # type: ignore[arg-type]
        index=SimpleNamespace(),  # type: ignore[arg-type]
        embeddings=SimpleNamespace(),  # type: ignore[arg-type]
        history_labels=history,
        memory_block="conversation memory present",
    )
    assert retrieve_calls["n"] >= 1
    assert "direct_grounded_skipped:singular_anaphor_user_history" not in result.answer.trace_notes


@pytest.mark.asyncio
async def test_user_history_without_anaphor_still_runs_direct_under_tight_deadline(
    monkeypatch: pytest.MonkeyPatch,
    stub_llm: StubLlmProvider,
) -> None:
    """Regression: former remaining≤3×timeout reserve was a tautology - removed.

    USER history alone must not skip DG when the question has no singular anaphor,
    even when remaining ≤ 3×openai_timeout (defaults REQUEST_DEADLINE≈3×timeout).
    """
    from app.providers.deadline import set_deadline_clock
    from app.providers.retry import DeadlineClock

    question = "What is the CatalogItem period total?"
    packed = _pack(_hit())
    direct_trace = _trace(question, packed)
    full_trace = _trace(question, packed)
    retrieve_calls = {"n": 0}

    async def _retrieve(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """Speculative DG retrieve must still run without anaphor skip."""
        retrieve_calls["n"] += 1
        return direct_trace

    async def _retrieve_parts(self: object, *args: object, **kwargs: object) -> RetrievalTrace:
        """FULL path available if DG escalates."""
        return full_trace

    monkeypatch.setattr(RetrievalService, "retrieve", _retrieve)
    monkeypatch.setattr(RetrievalService, "retrieve_parts", _retrieve_parts)

    history = (
        HistoryLabel(
            label="H1",
            message_id=uuid4(),
            turn_id=uuid4(),
            role=MessageRole.USER.value,
            sequence=1,
            excerpt="Our CRM nickname is ORBIT.",
        ),
    )
    settings = _settings_on()
    timeout = int(getattr(settings, "openai_timeout_seconds", 30))
    ticks = {"t": 0.0}
    clock = DeadlineClock(deadline_seconds=float(timeout * 3), _now=lambda: ticks["t"])
    clock.start()
    ticks["t"] = 0.01  # remaining slightly under 3×timeout (old tautology trigger)
    set_deadline_clock(clock)
    try:
        result = await ask(
            question,
            corpus_name="test",
            settings=settings,  # type: ignore[arg-type]
            database=SimpleNamespace(),  # type: ignore[arg-type]
            index=SimpleNamespace(),  # type: ignore[arg-type]
            embeddings=SimpleNamespace(),  # type: ignore[arg-type]
            history_labels=history,
            memory_block="conversation memory present",
        )
    finally:
        set_deadline_clock(None)

    assert retrieve_calls["n"] >= 1
    assert "direct_grounded_skipped:deadline_reserve_user_history" not in result.answer.trace_notes
    assert "direct_grounded_skipped:singular_anaphor_user_history" not in result.answer.trace_notes
