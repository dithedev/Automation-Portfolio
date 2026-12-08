"""Orchestrate session-scoped ask with summary trigger and recent memory."""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
from dataclasses import dataclass, replace
from uuid import UUID

from pydantic import JsonValue

from app.api.mapping import map_ask_result
from app.api.schemas import AskResponse, HistorySource, SessionInfo
from app.config import Settings
from app.constants import (
    EVENT_REBUILD_SUMMARY_FAILED,
    MEMORY_RECENT_TURNS,
    REBUILD_EMPTY_HISTORY,
    REBUILD_INDEX_VALIDATION_FAILED,
    REBUILD_PROVENANCE_REJECTED,
    REBUILD_STORAGE_CONFLICT,
    REBUILD_UNEXPECTED_ERROR,
    SUMMARY_SCHEMA_VERSION,
)
from app.conversation.memory import pack_recent_memory, parse_summary_content
from app.conversation.reanchor import select_retained_user_pins
from app.conversation.summarization import (
    ConversationSummarizer,
    estimate_unsummarized_tokens,
    needs_rebuild,
    should_summarize,
    summary_has_deadline_reserve,
)
from app.conversation.validation import (
    retain_prior_assertion_slots,
    sanitize_summary_against_user_messages,
    validate_summary_provenance,
)
from app.domain.enums import MessageRole, TurnStatus
from app.domain.errors import ScopeNotFound, StorageConflict
from app.domain.models import Message, Session, Summary
from app.indexing.embeddings import DenseEmbeddingService
from app.indexing.errors import IndexValidationError
from app.ingestion.tokenization import TiktokenTokenizer
from app.observability.ask_request_context import (
    get_ask_side_channel,
    persist_latency_snapshot,
)
from app.observability.latency import (
    LatencyReasonCode,
    LatencyRecorder,
    LatencyTrace,
    StageName,
)
from app.observability.logging import emit_event, sanitize_exception_text
from app.providers.deadline import ensure_deadline, get_deadline_clock
from app.providers.llm import LlmProvider, ParseCallMetadata
from app.providers.openai_llm import OpenAILlmProvider
from app.repositories.database import Database
from app.repositories.qdrant import QdrantIndexRepository
from app.repositories.unit_of_work import UnitOfWork
from app.services.ask_pipeline import QualityTrace, ask
from app.texts.api import ERROR_DEADLINE
from app.texts.conversation import ERROR_ASK_WITHOUT_RESULT


def hash_token(token: str) -> str:
    """Hash an opaque session token for server-side storage."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def mint_session_token() -> str:
    """Create a high-entropy opaque session token."""
    return secrets.token_urlsafe(32)


def request_hash(question: str, answer_language: str) -> str:
    """Fingerprint the ask request for idempotent replay."""
    payload = json.dumps(
        {"question": question, "answer_language": answer_language},
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _llm_provider(settings: Settings) -> LlmProvider:
    """Build the OpenAI Responses adapter (API key is required in Settings)."""
    return OpenAILlmProvider(
        api_key=settings.openai_api_key.get_secret_value(),
        timeout_seconds=settings.openai_timeout_seconds,
    )


_FAILED_TURN_RESPONSE: dict[str, JsonValue] = {
    "error": {"code": "REQUEST_DEADLINE", "message": ERROR_DEADLINE},
}


@dataclass(frozen=True, slots=True)
class SessionAskOutcome:
    """Bundle the public response with replay and summary metadata."""

    response: AskResponse
    replayed: bool
    session: Session
    summary_notes: tuple[str, ...] = ()
    latency: LatencyTrace | None = None
    llm_call_metadata: tuple[ParseCallMetadata, ...] = ()
    quality_trace: QualityTrace | None = None
    # Internal soft-ERROR forensics - never copied onto AskResponse.
    failure_stage: str | None = None
    failure_reason_code: str | None = None


@dataclass(frozen=True, slots=True)
class RebuildSummaryOutcome:
    """Maintenance rebuild result with a stable failure reason when unpublished."""

    summary: Summary | None
    reason: str | None = None


class ConversationService:
    """Create sessions and run idempotent conversational asks with optional summary."""

    def __init__(
        self,
        *,
        settings: Settings,
        database: Database,
        index: QdrantIndexRepository,
        embeddings: DenseEmbeddingService,
        llm: LlmProvider | None = None,
    ) -> None:
        """Retain adapters without opening work until a method runs."""
        self._settings = settings
        self._database = database
        self._index = index
        self._embeddings = embeddings
        self._tokenizer = TiktokenTokenizer()
        self._llm = llm

    async def create_session(self, client_id: str) -> tuple[Session, str]:
        """Create a session and return the plaintext token once."""
        token = mint_session_token()
        async with UnitOfWork(self._database.sessions) as work:
            session = await work.sessions.create(client_id, hash_token(token))
            await work.commit()
        return session, token

    async def authenticate(self, client_id: str, token: str) -> Session:
        """Authenticate an owned live session or raise not found."""
        async with UnitOfWork(self._database.sessions) as work:
            session = await work.sessions.authenticate(client_id, hash_token(token))
            await work.commit()
            return session

    async def delete_session(self, client_id: str, session_id: UUID, token: str) -> bool:
        """Delete one owned session after token authentication."""
        await self.authenticate(client_id, token)
        async with UnitOfWork(self._database.sessions) as work:
            deleted = await work.sessions.delete(session_id, client_id)
            await work.commit()
            return deleted

    async def list_messages(
        self,
        client_id: str,
        session_id: UUID,
        token: str,
        *,
        limit_turns: int = MEMORY_RECENT_TURNS,
    ) -> tuple[Session, list[Message]]:
        """Return recent completed-turn messages for an owned session."""
        await self.authenticate(client_id, token)
        async with UnitOfWork(self._database.sessions) as work:
            session = await work.sessions.lock(session_id, client_id)
            messages = await work.messages.list_completed(
                session_id,
                client_id,
                limit_turns=limit_turns,
            )
            await work.commit()
        return session, messages

    async def _fail_reserved_turn(
        self,
        *,
        session_id: UUID,
        client_id: str,
        turn_id: UUID,
    ) -> bool:
        """Mark a reserved turn failed so the session is not left with orphan PENDING.

        Returns True when finish(failed=True) committed successfully.
        """
        try:
            async with UnitOfWork(self._database.sessions) as work:
                await work.idempotency.finish(
                    session_id,
                    client_id,
                    turn_id,
                    dict(_FAILED_TURN_RESPONSE),
                    failed=True,
                )
                await work.commit()
            return True
        except Exception as exc:
            emit_event(
                "ask_deadline_cleanup_failed",
                session_id=str(session_id),
                turn_id=str(turn_id),
                error_type=type(exc).__name__,
                level=40,
            )
            return False

    async def ask(
        self,
        *,
        client_id: str,
        token: str,
        session_id: UUID,
        client_turn_id: str,
        expected_revision: int,
        question: str,
        answer_language: str,
        request_id: str,
    ) -> SessionAskOutcome:
        """Reserve, optionally summarize, answer outside the lock, then persist."""
        recorder = LatencyRecorder()
        conversation_start_ns = recorder.now_ns()
        outcome: SessionAskOutcome | None = None
        reserved_turn_id: UUID | None = None
        turn_finished = False
        cleanup_confirmed = False
        revision_after: int | None = None
        side = get_ask_side_channel()
        if side is not None:
            side.latency_recorder = recorder
            side.session_id = session_id
        try:
            replayed = False
            replay_response: AskResponse | None = None
            fresh_session: Session | None = None
            notes: list[str] = []
            guard_start_ns = recorder.now_ns()
            session = await self.authenticate(client_id, token)
            if session.id != session_id:
                raise ScopeNotFound("session_mismatch")

            digest = request_hash(question, answer_language)
            async with UnitOfWork(self._database.sessions) as work:
                turn = await work.idempotency.reserve(
                    session_id,
                    client_id,
                    client_turn_id,
                    digest,
                    expected_revision,
                )
                if turn.status is TurnStatus.COMPLETED and turn.response is not None:
                    replay = AskResponse.model_validate(turn.response)
                    fresh_session = await work.sessions.lock(session_id, client_id)
                    await work.commit()
                    replayed = True
                    replay_response = replay.model_copy(update={"request_id": request_id})
                    recorder.record_success(
                        StageName.SESSION_GUARD,
                        duration_ms=max(
                            0,
                            (recorder.now_ns() - guard_start_ns) // 1_000_000,
                        ),
                    )
                else:
                    recorder.record_success(
                        StageName.SESSION_GUARD,
                        duration_ms=max(
                            0,
                            (recorder.now_ns() - guard_start_ns) // 1_000_000,
                        ),
                    )
                    with recorder.span(StageName.CONVERSATION_LOAD):
                        latest_summary = await work.summaries.latest(
                            session_id,
                            client_id,
                        )
                        max_sequence = await work.messages.max_completed_sequence(
                            session_id,
                            client_id,
                        )
                        covered = latest_summary.covered_through_sequence if latest_summary else 0
                        unsummarized = await work.messages.list_completed(
                            session_id,
                            client_id,
                            after_sequence=covered,
                            limit_turns=100,
                        )
                        user_all = await work.messages.list_user_messages(
                            session_id,
                            client_id,
                            through_sequence=max_sequence if max_sequence else None,
                        )
                        user_for_summary = await work.messages.list_user_messages(
                            session_id,
                            client_id,
                            after_sequence=covered,
                            through_sequence=max_sequence if max_sequence else None,
                        )
                        reserved_turn_id = turn.id
                        revision_after = turn.sequence
                        if side is not None:
                            side.reserved_turn_id = reserved_turn_id
                            side.session_revision = revision_after
                    await work.commit()

            if replayed:
                assert replay_response is not None and fresh_session is not None
                recorder.skip_conversation_leaves_for_replay()
                outcome = SessionAskOutcome(
                    response=replay_response,
                    replayed=True,
                    session=fresh_session,
                )
            else:
                assert reserved_turn_id is not None
                prior_content = parse_summary_content(
                    latest_summary.content if latest_summary is not None else None
                )
                active_summary = prior_content
                summary_llm_calls = 0
                unsummarized_tokens = estimate_unsummarized_tokens(
                    unsummarized,
                    self._tokenizer,
                )
                # Trigger on the same scale as covered_through_sequence (max
                # completed sequence), not a divergent completed-turn count.
                summary_needed = (
                    should_summarize(
                        completed_turns=max_sequence,
                        unsummarized_tokens=unsummarized_tokens,
                        covered_through=covered,
                        trigger_turns=self._settings.summary_trigger_turns,
                        trigger_tokens=self._settings.summary_trigger_tokens,
                    )
                    and bool(user_for_summary)
                    and max_sequence > covered
                )
                clock = get_deadline_clock()
                summary_deadline_ok = summary_has_deadline_reserve(
                    None if clock is None else clock.remaining()
                )
                if summary_needed and not summary_deadline_ok:
                    notes.append("summary_skipped:deadline_reserve")
                    recorder.record_skipped(
                        StageName.SUMMARY,
                        reason_code=LatencyReasonCode.NOT_APPLICABLE,
                    )
                elif summary_needed:
                    ensure_deadline()
                    notes.append("summary_triggered")
                    llm = self._llm or _llm_provider(self._settings)
                    owns_llm = self._llm is None
                    with recorder.span(StageName.SUMMARY) as summary_span:
                        try:
                            summarizer = ConversationSummarizer(
                                llm,
                                model=self._settings.active_openai_model,
                                max_output_tokens=(self._settings.summary_max_output_tokens),
                            )
                            candidate = await summarizer.summarize(
                                user_messages=user_for_summary,
                                covered_through_sequence=max_sequence,
                                prior_summary=prior_content,
                            )
                            summary_llm_calls = 1
                            summary_span.set_llm_delta(1)
                            candidate = sanitize_summary_against_user_messages(
                                candidate,
                                user_all,
                            )
                            candidate = retain_prior_assertion_slots(
                                candidate,
                                prior_content,
                                user_messages=user_all,
                            )
                            provenance = validate_summary_provenance(
                                candidate,
                                user_messages=user_all,
                                previous_covered=covered,
                                max_completed_sequence=max_sequence,
                                previous_content=prior_content,
                            )
                            if provenance.ok:
                                async with UnitOfWork(self._database.sessions) as work:
                                    published = await work.summaries.add_validated(
                                        session_id,
                                        client_id,
                                        candidate.covered_through_sequence,
                                        SUMMARY_SCHEMA_VERSION,
                                        candidate.model_dump(mode="json"),
                                    )
                                    await work.commit()
                                active_summary = candidate
                                notes.append("summary_published")
                                if needs_rebuild(
                                    summary_version=published.version,
                                    rebuild_after_versions=(
                                        self._settings.summary_rebuild_after_versions
                                    ),
                                ):
                                    notes.append("summary_rebuild_recommended")
                            else:
                                notes.append("summary_rejected")
                                for issue in provenance.issues[:5]:
                                    notes.append(f"summary_rejected:{issue.code}")
                        except IndexValidationError:
                            notes.append("summary_rejected")
                            notes.append("summary_rejected:provider_or_validation")
                        except StorageConflict:
                            notes.append("summary_rejected")
                            notes.append("summary_rejected:storage_conflict")
                        finally:
                            if owns_llm:
                                await llm.close()
                else:
                    recorder.record_skipped(
                        StageName.SUMMARY,
                        reason_code=LatencyReasonCode.NOT_APPLICABLE,
                    )

                recent_after = unsummarized
                if active_summary is not None and "summary_published" in notes:
                    # Keep a full post-cover transcript for pack+pin; the memory
                    # pack clamps the recent window and promotes dropped USERs.
                    async with UnitOfWork(self._database.sessions) as work:
                        recent_after = await work.messages.list_completed(
                            session_id,
                            client_id,
                            after_sequence=active_summary.covered_through_sequence,
                            limit_turns=100,
                        )
                        await work.commit()

                rebuild_flag = "summary_rebuild_recommended" in notes
                pack_messages = recent_after if recent_after else []
                by_id = {message.id: message for message in user_all}
                retained_pins = select_retained_user_pins(
                    summary=active_summary,
                    messages_by_id=by_id,
                )
                # When incremental summary is due but did not publish this turn,
                # keep soft-window overflow USER pins sticky under token pressure.
                protect_unsummarized = summary_needed and "summary_published" not in notes
                if protect_unsummarized:
                    notes.append("memory_protect_unsummarized_user_pins")
                with recorder.span(StageName.MEMORY_PACK):
                    memory = pack_recent_memory(
                        pack_messages,
                        tokenizer=self._tokenizer,
                        token_budget=self._settings.memory_token_budget,
                        current_question=question,
                        summary=active_summary,
                        pending_clarification=(
                            active_summary.pending_clarification
                            if active_summary is not None
                            else None
                        ),
                        rebuild_recommended=rebuild_flag,
                        pinned=retained_pins,
                        protect_unsummarized_user_pins=protect_unsummarized,
                    )
                ensure_deadline()
                result = await ask(
                    question,
                    corpus_name=self._settings.default_corpus_name,
                    settings=self._settings,
                    database=self._database,
                    index=self._index,
                    embeddings=self._embeddings,
                    is_follow_up=memory.is_follow_up,
                    message_count=memory.message_count,
                    memory_block=memory.prompt_block,
                    history_labels=memory.history_labels,
                    answer_language=answer_language,
                    prior_llm_calls=summary_llm_calls,
                    latency=recorder,
                    request_id=request_id,
                )
                if notes or memory.notes:
                    result = replace(
                        result,
                        answer=result.answer.model_copy(
                            update={
                                "trace_notes": tuple(notes)
                                + memory.notes
                                + result.answer.trace_notes
                            }
                        ),
                    )
                history_sources = tuple(
                    HistorySource(
                        source_id=label.label,
                        message_id=label.message_id,
                        turn_id=label.turn_id,
                        role=label.role,
                        sequence=label.sequence,
                        excerpt=label.excerpt,
                    )
                    for label in memory.history_labels
                )
                response = map_ask_result(
                    result,
                    request_id=request_id,
                    history_sources=history_sources,
                    session=SessionInfo(
                        session_id=session_id,
                        revision=revision_after,
                        client_turn_id=client_turn_id,
                    ),
                    answer_language_override=answer_language,
                )

                failed = result.answer.status.value == "error"
                with recorder.span(StageName.PERSISTENCE):
                    async with UnitOfWork(self._database.sessions) as work:
                        await work.messages.append(
                            session_id,
                            client_id,
                            reserved_turn_id,
                            MessageRole.USER,
                            question,
                        )
                        await work.messages.append(
                            session_id,
                            client_id,
                            reserved_turn_id,
                            MessageRole.ASSISTANT,
                            response.answer,
                        )
                        await work.idempotency.finish(
                            session_id,
                            client_id,
                            reserved_turn_id,
                            response.model_dump(mode="json"),
                            failed=failed,
                        )
                        fresh = await work.sessions.lock(session_id, client_id)
                        await work.commit()
                turn_finished = True

                outcome = SessionAskOutcome(
                    response=response,
                    replayed=False,
                    session=fresh,
                    summary_notes=tuple(notes),
                    llm_call_metadata=result.llm_call_metadata,
                    quality_trace=result.quality_trace,
                    failure_stage=result.answer.failure_stage,
                    failure_reason_code=result.answer.failure_reason_code,
                )
        except BaseException:
            if reserved_turn_id is not None and not turn_finished:
                try:
                    cleanup_confirmed = await asyncio.shield(
                        self._fail_reserved_turn(
                            session_id=session_id,
                            client_id=client_id,
                            turn_id=reserved_turn_id,
                        )
                    )
                    turn_finished = bool(cleanup_confirmed)
                    if cleanup_confirmed:
                        emit_event(
                            "ask_deadline_cleanup_ok",
                            request_id=request_id,
                            session_id=str(session_id),
                            turn_id=str(reserved_turn_id),
                            revision=revision_after,
                            level=20,
                        )
                except Exception as exc:
                    cleanup_confirmed = False
                    emit_event(
                        "ask_deadline_cleanup_failed",
                        request_id=request_id,
                        session_id=str(session_id),
                        turn_id=str(reserved_turn_id),
                        error_type=type(exc).__name__,
                        level=40,
                    )
                if side is not None:
                    side.cleanup_confirmed = cleanup_confirmed
                    if cleanup_confirmed and revision_after is not None:
                        side.session_revision = revision_after
            raise
        finally:
            try:
                if not recorder.has_stage(StageName.CONVERSATION_TOTAL):
                    duration_ms = max(
                        0,
                        (recorder.now_ns() - conversation_start_ns) // 1_000_000,
                    )
                    recorder.record_success(
                        StageName.CONVERSATION_TOTAL,
                        duration_ms=duration_ms,
                    )
            except Exception:
                pass
            try:
                trace = recorder.freeze()
                if side is not None:
                    side.last_latency_trace = trace
                    side.cleanup_confirmed = cleanup_confirmed or side.cleanup_confirmed
                    if revision_after is not None:
                        side.session_revision = revision_after
                if outcome is not None:
                    outcome = SessionAskOutcome(
                        response=outcome.response,
                        replayed=outcome.replayed,
                        session=outcome.session,
                        summary_notes=outcome.summary_notes,
                        latency=trace,
                        llm_call_metadata=outcome.llm_call_metadata,
                        quality_trace=outcome.quality_trace,
                        failure_stage=outcome.failure_stage,
                        failure_reason_code=outcome.failure_reason_code,
                    )
                    persist_latency_snapshot(
                        request_id=request_id,
                        trace=trace,
                        reason="ask_completed",
                    )
                else:
                    # Cancel/timeout path: always persist stage evidence.
                    persist_latency_snapshot(
                        request_id=request_id,
                        trace=trace,
                        reason="request_cancelled_or_failed",
                    )
            except Exception:
                pass

        if outcome is None:
            raise RuntimeError(ERROR_ASK_WITHOUT_RESULT)
        return outcome

    async def rebuild_summary(
        self,
        *,
        client_id: str,
        token: str,
        session_id: UUID,
    ) -> RebuildSummaryOutcome:
        """Rebuild a summary from original user messages via a maintenance path."""
        await self.authenticate(client_id, token)
        async with UnitOfWork(self._database.sessions) as work:
            max_sequence = await work.messages.max_completed_sequence(session_id, client_id)
            user_messages = await work.messages.list_user_messages(
                session_id,
                client_id,
                through_sequence=max_sequence if max_sequence else None,
            )
            await work.commit()
        if max_sequence <= 0 or not user_messages:
            emit_event(
                EVENT_REBUILD_SUMMARY_FAILED,
                level=30,
                reason=REBUILD_EMPTY_HISTORY,
                session_id=str(session_id),
            )
            return RebuildSummaryOutcome(summary=None, reason=REBUILD_EMPTY_HISTORY)

        llm = self._llm or _llm_provider(self._settings)
        owns_llm = self._llm is None
        try:
            summarizer = ConversationSummarizer(
                llm,
                model=self._settings.active_openai_model,
                max_output_tokens=self._settings.summary_max_output_tokens,
            )
            candidate = await summarizer.summarize(
                user_messages=user_messages,
                covered_through_sequence=max_sequence,
                prior_summary=None,
            )
            candidate = sanitize_summary_against_user_messages(candidate, user_messages)
            provenance = validate_summary_provenance(
                candidate,
                user_messages=user_messages,
                previous_covered=0,
                max_completed_sequence=max_sequence,
                previous_content=None,
                allow_rebuild=True,
            )
            if not provenance.ok:
                emit_event(
                    EVENT_REBUILD_SUMMARY_FAILED,
                    level=30,
                    reason=REBUILD_PROVENANCE_REJECTED,
                    session_id=str(session_id),
                    provenance_codes=[issue.code for issue in provenance.issues],
                )
                return RebuildSummaryOutcome(summary=None, reason=REBUILD_PROVENANCE_REJECTED)
            async with UnitOfWork(self._database.sessions) as work:
                published = await work.summaries.rebuild_validated(
                    session_id,
                    client_id,
                    candidate.covered_through_sequence,
                    SUMMARY_SCHEMA_VERSION,
                    candidate.model_dump(mode="json"),
                )
                await work.commit()
                return RebuildSummaryOutcome(summary=published, reason=None)
        except IndexValidationError as exc:
            emit_event(
                EVENT_REBUILD_SUMMARY_FAILED,
                level=40,
                reason=REBUILD_INDEX_VALIDATION_FAILED,
                session_id=str(session_id),
                exception_class=type(exc).__name__,
                cause=sanitize_exception_text(str(exc)),
            )
            return RebuildSummaryOutcome(summary=None, reason=REBUILD_INDEX_VALIDATION_FAILED)
        except StorageConflict as exc:
            emit_event(
                EVENT_REBUILD_SUMMARY_FAILED,
                level=40,
                reason=REBUILD_STORAGE_CONFLICT,
                session_id=str(session_id),
                exception_class=type(exc).__name__,
                cause=sanitize_exception_text(str(exc)),
            )
            return RebuildSummaryOutcome(summary=None, reason=REBUILD_STORAGE_CONFLICT)
        except Exception as exc:  # noqa: BLE001 - maintenance path must map unknowns
            emit_event(
                EVENT_REBUILD_SUMMARY_FAILED,
                level=40,
                reason=REBUILD_UNEXPECTED_ERROR,
                session_id=str(session_id),
                exception_class=type(exc).__name__,
                cause=sanitize_exception_text(str(exc)),
            )
            return RebuildSummaryOutcome(summary=None, reason=REBUILD_UNEXPECTED_ERROR)
        finally:
            if owns_llm:
                await llm.close()


async def purge_expired_sessions(database: Database, *, limit: int = 100) -> int:
    """Delete expired sessions without AI calls."""
    async with UnitOfWork(database.sessions) as work:
        deleted = await work.sessions.purge_expired(limit=limit)
        await work.commit()
        return deleted
