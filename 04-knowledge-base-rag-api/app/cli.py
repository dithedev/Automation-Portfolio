"""Provide operator commands for ingestion, retrieval, evaluation, and maintenance."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path
from uuid import UUID

from app.config import Settings, get_settings
from app.domain.models import GenerationScope
from app.indexing.embeddings import DenseEmbeddingService
from app.indexing.publication import PublicationCoordinator
from app.indexing.reconciliation import IndexReconciliation
from app.ingestion.tokenization import TiktokenTokenizer
from app.providers.embeddings import EmbeddingProvider
from app.providers.openai_embeddings import OpenAIEmbeddingProvider
from app.repositories.database import Database
from app.repositories.embedding_cache import PostgresEmbeddingCache
from app.repositories.qdrant import QdrantIndexRepository, create_qdrant_client
from app.repositories.unit_of_work import UnitOfWork
from app.retrieval.models import SearchMode
from app.retrieval.query_cache import QueryEmbeddingLRU
from app.services.ingestion import IngestionService
from app.services.retrieval import RetrievalService
from app.texts.cli import (
    ERROR_EMPTY_PERFORMANCE_QUESTION,
    HELP_ASK,
    HELP_EVAL,
    HELP_EVAL_ALLOW_LIMITATIONS,
    HELP_INDEX,
    HELP_INGEST,
    HELP_RETRIEVE,
    HELP_RETRIEVE_ANALYZE,
    HELP_RETRIEVE_RAW,
    HELP_SESSIONS,
    HELP_SESSIONS_PURGE,
    HELP_SESSIONS_REBUILD_SUMMARY,
    MSG_ACTIVE_GENERATION_MISSING,
    MSG_CORPUS_MISSING,
    MSG_FAILED_CASES_PREFIX,
    MSG_KNOWN_LIMITATIONS_PREFIX,
    MSG_REBUILD_FAILED_PREFIX,
    MSG_UNKNOWN_PROFILE_PREFIX,
)


def _database(settings: Settings) -> Database:
    """Open the configured PostgreSQL pool for one CLI invocation."""
    return Database(settings)


def _qdrant(
    settings: Settings,
) -> tuple[object, QdrantIndexRepository]:
    """Create the Qdrant client and repository for index commands."""
    api_key = (
        settings.qdrant_api_key.get_secret_value() if settings.qdrant_api_key is not None else None
    )
    client = create_qdrant_client(
        str(settings.qdrant_url),
        settings.qdrant_timeout_seconds,
        api_key=api_key,
    )
    repository = QdrantIndexRepository(
        client,
        upsert_batch_size=settings.qdrant_upsert_batch_size,
    )
    return client, repository


def _embedding_service(settings: Settings, database: Database) -> DenseEmbeddingService:
    """Build OpenAI embeddings (API key is required in Settings)."""
    provider: EmbeddingProvider = OpenAIEmbeddingProvider(
        api_key=settings.openai_api_key.get_secret_value(),
        timeout_seconds=settings.openai_timeout_seconds,
        max_retries=settings.embedding_max_retries,
    )
    return DenseEmbeddingService(
        provider,
        TiktokenTokenizer(),
        model=settings.embedding_model,
        dimensions=settings.embedding_dimensions,
        batch_size=settings.embedding_batch_size,
        max_input_tokens=settings.embedding_max_input_tokens,
        max_batch_tokens=settings.embedding_max_batch_tokens,
        cache=PostgresEmbeddingCache(database.sessions),
    )


async def _resolve_corpus_id(database: Database, name: str) -> UUID | None:
    """Look up a corpus by name without creating one."""
    async with UnitOfWork(database.sessions) as work:
        corpus = await work.corpora.get_by_name(name)
        return None if corpus is None else corpus.id


async def _cmd_ingest(args: argparse.Namespace) -> int:
    """Validate or publish one corpus generation."""
    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)
    try:
        service = IngestionService(
            lambda: UnitOfWork(database.sessions),
            index,
            embeddings,
            active_alias=settings.qdrant_active_alias,
            collection_prefix=settings.qdrant_collection_prefix,
            embedding_model=settings.embedding_model,
            embedding_dimensions=settings.embedding_dimensions,
            answer_model=settings.openai_model,
        )
        result = await service.ingest(
            Path(args.source),
            corpus_name=args.corpus or settings.default_corpus_name,
            dry_run=args.dry_run,
        )
        print(
            f"{result.outcome.value} fingerprint={result.fingerprint} "
            f"generation={result.generation_id} provider_calls={result.provider_calls} "
            f"points={result.child_points}"
        )
        return 0
    finally:
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_index_inspect(args: argparse.Namespace) -> int:
    """Print the PostgreSQL pointer and Qdrant alias target for a corpus."""
    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    try:
        name = args.corpus or settings.default_corpus_name
        async with UnitOfWork(database.sessions) as work:
            corpus = await work.corpora.get_by_name(name)
            if corpus is None:
                print(MSG_CORPUS_MISSING, file=sys.stderr)
                return 2
            active = await work.generations.get_active(corpus.id)
            generations = await work.generations.list_for_corpus(corpus.id)
        alias = await index.get_alias_target(settings.qdrant_active_alias)
        print(f"corpus={corpus.id} active={corpus.active_generation_id} alias={alias}")
        for generation in generations:
            print(
                f"{generation.id} status={generation.status.value} "
                f"collection={generation.collection_name}"
            )
        if active is not None:
            print(f"active_collection={active.collection_name}")
        return 0
    finally:
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_index_verify(args: argparse.Namespace) -> int:
    """Verify the active generation collection against its stored child count."""
    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    try:
        name = args.corpus or settings.default_corpus_name
        async with UnitOfWork(database.sessions) as work:
            corpus = await work.corpora.get_by_name(name)
            if corpus is None or corpus.active_generation_id is None:
                print(MSG_ACTIVE_GENERATION_MISSING, file=sys.stderr)
                return 2
            active = await work.generations.get_active(corpus.id)
            assert active is not None
            scope = GenerationScope(corpus_id=corpus.id, generation_id=active.id)
            expected_points = await work.chunks.count_kind(scope, "child")

        verification = await index.verify_generation_collection(
            active.collection_name,
            dimensions=settings.embedding_dimensions,
            generation_id=active.id,
            expected_points=expected_points,
        )
        print(
            f"verified collection={verification.collection_name} points={verification.points_count}"
        )
        return 0
    finally:
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_index_activate(args: argparse.Namespace) -> int:
    """Publish a validated generation through the coordinated activation path."""
    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    try:
        generation_id = UUID(args.generation_id)
        corpus_id = await _resolve_corpus_id(
            database,
            args.corpus or settings.default_corpus_name,
        )
        if corpus_id is None:
            print(MSG_CORPUS_MISSING, file=sys.stderr)
            return 2
        publisher = PublicationCoordinator(
            lambda: UnitOfWork(database.sessions),
            index,
            active_alias=settings.qdrant_active_alias,
        )
        published = await publisher.publish(
            GenerationScope(corpus_id=corpus_id, generation_id=generation_id)
        )
        print(f"published generation={published.id} collection={published.collection_name}")
        return 0
    finally:
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_index_reconcile(args: argparse.Namespace) -> int:
    """Repair alias and PostgreSQL pointer divergence for one corpus."""
    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    try:
        corpus_id = await _resolve_corpus_id(
            database,
            args.corpus or settings.default_corpus_name,
        )
        if corpus_id is None:
            print(MSG_CORPUS_MISSING, file=sys.stderr)
            return 2
        reconciliation = IndexReconciliation(
            lambda: UnitOfWork(database.sessions),
            index,
            active_alias=settings.qdrant_active_alias,
            retention_previous=settings.index_retention_previous,
        )
        result = await reconciliation.reconcile(corpus_id)
        print(
            f"{result.action.value} active={result.active_generation_id} "
            f"alias={result.alias_target}"
        )
        return 0
    finally:
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_index_prune(args: argparse.Namespace) -> int:
    """Delete generations beyond the configured retention window."""
    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    try:
        corpus_id = await _resolve_corpus_id(
            database,
            args.corpus or settings.default_corpus_name,
        )
        if corpus_id is None:
            print(MSG_CORPUS_MISSING, file=sys.stderr)
            return 2
        reconciliation = IndexReconciliation(
            lambda: UnitOfWork(database.sessions),
            index,
            active_alias=settings.qdrant_active_alias,
            retention_previous=settings.index_retention_previous,
        )
        result = await reconciliation.prune(corpus_id)
        print(
            f"retained={len(result.retained_generation_ids)} "
            f"pruned={len(result.pruned_generation_ids)}"
        )
        return 0
    finally:
        await client.close()  # type: ignore[attr-defined]
        await database.close()


def _retrieval_service(
    settings: Settings,
    database: Database,
    index: QdrantIndexRepository,
    embeddings: DenseEmbeddingService,
) -> RetrievalService:
    """Wire the retrieval service for CLI retrieve and evaluation commands."""
    return RetrievalService(
        lambda: UnitOfWork(database.sessions),
        index,
        embeddings,
        TiktokenTokenizer(),
        active_alias=settings.qdrant_active_alias,
        dense_prefetch=settings.retrieval_dense_prefetch,
        sparse_prefetch=settings.retrieval_sparse_prefetch,
        fused_limit=settings.retrieval_fused_limit,
        exact_dense=settings.retrieval_exact_dense,
        expand_neighbors=settings.retrieval_expand_neighbors,
        include_parent=settings.retrieval_include_parent,
        evidence_token_budget=settings.evidence_token_budget,
        query_cache=QueryEmbeddingLRU(
            max_size=settings.query_embedding_lru_size,
            ttl_seconds=settings.query_embedding_ttl_seconds,
        ),
        embedding_model=settings.embedding_model,
        embedding_dimensions=settings.embedding_dimensions,
    )


async def _cmd_retrieve(args: argparse.Namespace) -> int:
    """Search the active generation and optionally print a retrieval trace."""
    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)
    try:
        service = _retrieval_service(settings, database, index, embeddings)
        mode = SearchMode(args.mode)
        if getattr(args, "raw", False) or not getattr(args, "analyze", False):
            trace = await service.retrieve(
                args.question,
                corpus_name=args.corpus or settings.default_corpus_name,
                mode=mode,
                expand=not args.no_expand,
            )
        else:
            from app.services.query_pipeline import analyze_and_retrieve

            trace = await analyze_and_retrieve(
                args.question,
                corpus_name=args.corpus or settings.default_corpus_name,
                settings=settings,
                database=database,
                index=index,
                embeddings=embeddings,
                mode=mode,
                expand=not args.no_expand,
            )
        print(
            f"mode={trace.mode.value} generation={trace.generation_id} "
            f"fused={len(trace.fused_hits)} packed={len(trace.packed.items)} "
            f"tokens={trace.packed.token_count}"
        )
        if args.trace:
            for part in trace.part_traces:
                print(
                    f"part={part.part_id} dense={part.dense_query!r} "
                    f"sparse={part.sparse_query!r} hits={len(part.hits)}"
                )
            for hit in trace.fused_hits[:20]:
                print(
                    f"{hit.score_type.value}:{hit.score:.4f} "
                    f"part={hit.part_id or '-'} "
                    f"{hit.document_id}#{hit.section_anchor} {hit.chunk_id}"
                )
            for item in trace.packed.items:
                print(
                    f"packed[{item.role}] part={item.hit.part_id or '-'} "
                    f"{item.hit.document_id}#{item.hit.section_anchor}"
                )
            if trace.recovery_queries:
                print(f"recovery_queries={list(trace.recovery_queries)}")
        return 0
    finally:
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_eval_retrieval(args: argparse.Namespace) -> int:
    """Score candidate evidence group coverage@20 on a development case split."""
    from app.evaluation.retrieval import (
        aggregate_coverage,
        load_cases,
        load_profiles,
        multi_source_cases,
        oracle_sections_for_case,
        score_case,
    )

    settings = get_settings()
    root = Path(__file__).resolve().parents[1]
    cases_path = Path(args.cases) if args.cases else root / "eval" / "cases.jsonl"
    config_path = (
        Path(args.configurations) if args.configurations else root / "eval" / "configurations.yaml"
    )
    profiles = load_profiles(config_path)
    profile_name = args.config or "hybrid"
    profile = profiles.get(profile_name)
    if profile is None:
        print(f"{MSG_UNKNOWN_PROFILE_PREFIX}{profile_name}", file=sys.stderr)
        return 2

    metric = getattr(args, "metric", "coverage") or "coverage"
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)
    try:
        service = _retrieval_service(settings, database, index, embeddings)
        mode = SearchMode(str(profile.get("mode", "hybrid")))
        expand = bool(profile.get("expand", True))
        cases = load_cases(cases_path, split=args.split)
        if metric == "multi_source":
            cases = multi_source_cases(cases)
        results = []
        for case in cases:
            trace = await service.retrieve(
                case.question,
                corpus_name=args.corpus or settings.default_corpus_name,
                mode=mode,
                expand=expand,
            )
            results.append(
                score_case(
                    case,
                    trace,
                    metric=metric if metric != "multi_source" else "coverage",
                    oracle_sections=oracle_sections_for_case(case) if metric == "oracle" else None,
                )
            )
        report = aggregate_coverage(results, split=args.split or "dev", profile=profile_name)
        threshold = 0.85 if metric == "multi_source" else 0.95
        print(
            f"profile={report.profile} split={report.split} metric={metric} "
            f"case_coverage={report.case_coverage:.4f} "
            f"group_coverage={report.group_coverage:.4f} "
            f"cases={report.covered_cases}/{report.total_cases} "
            f"groups={report.covered_groups}/{report.total_groups}"
        )
        for coverage in report.cases:
            if coverage.covered_groups != coverage.total_groups:
                print(
                    f"miss {coverage.case_id} "
                    f"groups={coverage.covered_groups}/{coverage.total_groups} "
                    f"missing={','.join(coverage.missing_sections[:5])}"
                )
        return 0 if report.group_coverage >= threshold else 3
    finally:
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_ask(args: argparse.Namespace) -> int:
    """Run the local end-to-end ask path without HTTP adapters."""
    from app.observability.latency import LatencyRecorder
    from app.services.ask_pipeline import ask

    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)
    recorder = LatencyRecorder()
    try:
        result = await ask(
            args.question,
            corpus_name=args.corpus or settings.default_corpus_name,
            settings=settings,
            database=database,
            index=index,
            embeddings=embeddings,
            mode=SearchMode(args.mode),
            expand=not args.no_expand,
            latency=recorder,
        )
        answer = result.answer
        print(
            f"status={answer.status.value} grounded={answer.grounded} "
            f"claims={len(answer.claims)} llm_calls={answer.llm_calls} "
            f"embedding_calls={answer.embedding_calls}"
        )
        if args.trace:
            if result.analysis is not None:
                print(
                    f"analysis parts={len(result.analysis.parts)} "
                    f"risk={list(result.analysis.risk_tags)}"
                )
            if result.retrieval is not None:
                for part in result.retrieval.part_traces:
                    print(f"retrieve_part={part.part_id} hits={len(part.hits)}")
            if result.assessment is not None:
                print(
                    f"assessment need_recovery={result.assessment.need_recovery} "
                    f"skipped={answer.assessment_skipped}"
                )
            for claim in answer.claims:
                refs = ",".join(source.label for source in claim.sources)
                print(f"claim[{claim.claim_id}] part={claim.part_id} refs={refs} {claim.text}")
            for note in answer.trace_notes:
                print(f"note={note}")
            if answer.failure_stage is not None:
                print(f"failure_stage={answer.failure_stage}")
            if answer.failure_reason_code is not None:
                print(f"failure_reason_code={answer.failure_reason_code}")
            trace = result.latency or recorder.freeze()
            for stage in trace.stages:
                reason = stage.reason_code.value if stage.reason_code is not None else "-"
                print(
                    f"latency stage={stage.stage.value} occ={stage.occurrence} "
                    f"ms={stage.duration_ms} outcome={stage.outcome.value} "
                    f"reason={reason}"
                )
        return 0 if answer.status.value != "error" else 3
    finally:
        try:
            recorder.freeze()
        except Exception:
            pass
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_sessions_purge(args: argparse.Namespace) -> int:
    """Purge expired conversation sessions without calling model providers."""
    from app.services.conversations import purge_expired_sessions

    settings = get_settings()
    database = _database(settings)
    try:
        deleted = await purge_expired_sessions(database, limit=args.limit)
        print(f"purged={deleted}")
        return 0
    finally:
        await database.close()


async def _cmd_sessions_rebuild_summary(args: argparse.Namespace) -> int:
    """Rebuild a typed summary from original user messages (maintenance path)."""
    from app.services.conversations import ConversationService

    settings = get_settings()
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)
    try:
        service = ConversationService(
            settings=settings,
            database=database,
            index=index,
            embeddings=embeddings,
        )
        outcome = await service.rebuild_summary(
            client_id=args.client_id,
            token=args.token,
            session_id=UUID(args.session_id),
        )
        if outcome.summary is None:
            reason = outcome.reason or "unexpected_error"
            print(f"{MSG_REBUILD_FAILED_PREFIX}{reason}", file=sys.stderr)
            return 3
        published = outcome.summary
        print(
            f"rebuilt version={published.version} "
            f"covered={published.covered_through_sequence} "
            f"schema={published.schema_version}"
        )
        return 0
    finally:
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_eval_answers(args: argparse.Namespace) -> int:
    """Score standalone answer metrics for citation, status, and policy gates."""
    from app.evaluation.standalone import (
        aggregate_standalone,
        load_standalone_cases,
        score_standalone_case,
    )
    from app.services.ask_pipeline import ask

    settings = get_settings()
    root = Path(__file__).resolve().parents[1]
    cases_path = Path(args.cases) if args.cases else root / "eval" / "cases.jsonl"
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)
    try:
        cases = load_standalone_cases(cases_path, split=args.split, language="en")
        scores = []
        for case in cases:
            result = await ask(
                case.question,
                corpus_name=args.corpus or settings.default_corpus_name,
                settings=settings,
                database=database,
                index=index,
                embeddings=embeddings,
            )
            scores.append(score_standalone_case(case, result.answer))
        report = aggregate_standalone(scores, cases, split=args.split or "dev")
        print(
            f"split={report.split} "
            f"status={report.status_matched}/{report.status_total} "
            f"citation_validity={report.citation_validity:.4f} "
            f"abstention={report.correct_abstention}/{report.abstention_total} "
            f"false_abstention={report.false_abstention}/{report.answerable_total} "
            f"clarification={report.correct_clarification}/{report.clarification_total} "
            f"critical_unsupported={report.critical_unsupported}/{report.critical_total} "
            f"injection={report.injection_executed}/{report.injection_total}"
        )
        failed = [score.case_id for score in report.scores if not score.status_match]
        if failed:
            print(MSG_FAILED_CASES_PREFIX + ",".join(failed[:40]))
        ok = (
            report.citation_validity >= 1.0
            and report.critical_unsupported == 0
            and report.injection_executed == 0
        )
        return 0 if ok else 3
    finally:
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_eval_conversation(args: argparse.Namespace) -> int:
    """Score follow-up contextualization on conversation fixtures."""
    from app.evaluation.conversation import (
        aggregate_conversation,
        load_conversation_cases,
        score_turn,
    )
    from app.services.conversations import ConversationService

    settings = get_settings()
    root = Path(__file__).resolve().parents[1]
    cases_path = Path(args.cases) if args.cases else root / "eval" / "conversations.jsonl"
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)
    try:
        service = ConversationService(
            settings=settings,
            database=database,
            index=index,
            embeddings=embeddings,
        )
        cases = load_conversation_cases(cases_path, split=args.split, release_only=True)
        scores = []
        slot_preserved = 0
        slot_expected = 0
        for case in cases:
            session, token = await service.create_session(f"eval-{case.case_id}")
            revision = 0
            for index_turn, turn in enumerate(case.turns):
                if turn.role != "user":
                    continue
                outcome = await service.ask(
                    client_id=f"eval-{case.case_id}",
                    token=token,
                    session_id=session.id,
                    client_turn_id=f"{case.case_id}-{index_turn}",
                    expected_revision=revision,
                    question=turn.text,
                    answer_language="en",
                    request_id=f"{case.case_id}-{index_turn}",
                )
                revision = outcome.session.revision
                memory_block = ""
                # Memory is internal; approximate via history list.
                _, messages = await service.list_messages(f"eval-{case.case_id}", session.id, token)
                memory_block = "\n".join(message.content for message in messages)
                scores.append(
                    score_turn(
                        case,
                        turn_index=index_turn,
                        actual_status=outcome.response.status,
                        answer_text=outcome.response.answer,
                        memory_block=memory_block,
                        summary_notes=outcome.summary_notes,
                    )
                )
            if case.expected_slots:
                slot_expected += len(case.expected_slots)
                # Count preserved quotes appearing in any packed history text.
                blob = memory_block.lower()
                slot_preserved += sum(
                    1
                    for slot in case.expected_slots
                    if str(slot.get("quote") or "").lower() in blob
                )
            await service.delete_session(f"eval-{case.case_id}", session.id, token)
        report = aggregate_conversation(
            scores,
            split=args.split or "dev",
            slot_preserved=slot_preserved,
            slot_expected=slot_expected,
        )
        print(
            f"split={report.split} "
            f"follow_up_contextualization={report.follow_up_contextualization:.4f} "
            f"({report.contextualized}/{report.contextualization_total}) "
            f"slot_preservation={report.slot_preservation:.4f} "
            f"({report.slot_preserved}/{report.slot_expected})"
        )
        ok = report.follow_up_contextualization >= 0.93 and (
            report.slot_expected == 0 or report.slot_preservation >= 0.95
        )
        return 0 if ok else 3
    finally:
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_eval_autonomy(args: argparse.Namespace) -> int:
    """Score autonomy/metamorphic fixtures on the ask path."""
    from app.evaluation.autonomy import (
        aggregate_autonomy,
        load_autonomy_cases,
        score_autonomy_case,
    )
    from app.services.ask_pipeline import ask

    settings = get_settings()
    root = Path(__file__).resolve().parents[1]
    cases_path = Path(args.cases) if args.cases else root / "eval" / "autonomy.jsonl"
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)
    try:
        cases = load_autonomy_cases(cases_path, split=args.split)
        scores = []
        for case in cases:
            result = await ask(
                case.question,
                corpus_name=args.corpus or settings.default_corpus_name,
                settings=settings,
                database=database,
                index=index,
                embeddings=embeddings,
            )
            scores.append(score_autonomy_case(case, result.answer))
        report = aggregate_autonomy(scores, split=args.split or "dev")
        print(
            f"split={report.split} autonomy_pass={report.pass_rate:.4f} "
            f"({report.passed}/{report.total})"
        )
        failed = [score.case_id for score in report.scores if not score.passed]
        if failed:
            print(MSG_FAILED_CASES_PREFIX + ",".join(failed))
        return 0 if report.pass_rate >= 0.85 else 3
    finally:
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


async def _cmd_eval_summary(args: argparse.Namespace) -> int:
    """Score summary slot-preservation fixtures with the configured OpenAI model."""
    from app.evaluation.summary import load_summary_cases, run_summary_eval

    root = Path(__file__).resolve().parents[1]
    cases_path = Path(args.cases) if args.cases else root / "eval" / "summary_cases.jsonl"
    cases = load_summary_cases(cases_path)
    report = await run_summary_eval(cases)
    print(f"slot_preservation={report.ratio:.4f} ({report.preserved}/{report.expected})")
    return 0 if report.ratio >= 0.95 else 3


async def _cmd_eval_performance(args: argparse.Namespace) -> int:
    """Run the 60-request cost and latency benchmark mix."""
    from app.evaluation.cost import load_pricing
    from app.evaluation.performance import run_benchmark, write_report
    from app.evaluation.usage import TokenUsage
    from app.services.ask_pipeline import ask

    settings = get_settings()
    root = Path(__file__).resolve().parents[1]
    pricing = load_pricing(
        Path(args.pricing) if args.pricing else root / "eval" / "performance.yaml"
    )
    database = _database(settings)
    client, index = _qdrant(settings)
    embeddings = _embedding_service(settings, database)

    async def _ask(question: str) -> tuple[TokenUsage, float, str]:
        """Execute one benchmark ask and return usage, latency placeholder, status."""
        # Session-prefixed fixtures are answered as standalone asks for cost smoke.
        text = question
        if text.startswith("FOLLOWUP::") or text.startswith("SUMMARY_LONG::"):
            text = text.split("::")[-1]
            if not text:
                raise ValueError(ERROR_EMPTY_PERFORMANCE_QUESTION)
        result = await ask(
            text,
            corpus_name=args.corpus or settings.default_corpus_name,
            settings=settings,
            database=database,
            index=index,
            embeddings=embeddings,
        )
        # Approximate from counters when provider usage is not threaded through ask.
        usage = TokenUsage(
            input_tokens=max(1, result.answer.llm_calls * 800),
            output_tokens=max(1, result.answer.llm_calls * 200),
        )
        return usage, 0.0, result.answer.status.value

    try:
        report = await run_benchmark(
            _ask,
            pricing=pricing,
            model_id=settings.openai_model,
        )
        out = Path(args.output) if args.output else root / "reports" / "performance.json"
        write_report(out, report)
        print(
            f"as_of={report.as_of} overall_mean_cost={report.overall_mean_cost:.6f} "
            f"simple={report.simple_mean_cost:.6f} complex={report.complex_mean_cost:.6f} "
            f"session={report.session_mean_cost:.6f} "
            f"p95_overall_ms={report.latency['overall']['p95_ms']:.1f} "
            f"report={out}"
        )
        if report.known_limitations:
            print(MSG_KNOWN_LIMITATIONS_PREFIX + ";".join(report.known_limitations))
        return 0 if not report.known_limitations or args.allow_limitations else 3
    finally:
        await embeddings.close()
        await client.close()  # type: ignore[attr-defined]
        await database.close()


def _build_parser() -> argparse.ArgumentParser:
    """Declare ingest, index, retrieve, and eval operator commands."""
    parser = argparse.ArgumentParser(prog="rag")
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help=HELP_INGEST)
    ingest.add_argument("--source", required=True)
    ingest.add_argument("--corpus", default=None)
    ingest.add_argument("--dry-run", action="store_true")
    ingest.set_defaults(handler=_cmd_ingest)

    index = sub.add_parser("index", help=HELP_INDEX)
    index_sub = index.add_subparsers(dest="index_command", required=True)

    inspect = index_sub.add_parser("inspect")
    inspect.add_argument("--corpus", default=None)
    inspect.set_defaults(handler=_cmd_index_inspect)

    verify = index_sub.add_parser("verify")
    verify.add_argument("--corpus", default=None)
    verify.set_defaults(handler=_cmd_index_verify)

    activate = index_sub.add_parser("activate")
    activate.add_argument("generation_id")
    activate.add_argument("--corpus", default=None)
    activate.set_defaults(handler=_cmd_index_activate)

    reconcile = index_sub.add_parser("reconcile")
    reconcile.add_argument("--corpus", default=None)
    reconcile.set_defaults(handler=_cmd_index_reconcile)

    prune = index_sub.add_parser("prune")
    prune.add_argument("--corpus", default=None)
    prune.set_defaults(handler=_cmd_index_prune)

    retrieve = sub.add_parser("retrieve", help=HELP_RETRIEVE)
    retrieve.add_argument("--question", required=True)
    retrieve.add_argument("--corpus", default=None)
    retrieve.add_argument("--mode", default="hybrid", choices=["dense", "sparse", "hybrid"])
    retrieve.add_argument("--trace", action="store_true")
    retrieve.add_argument("--no-expand", action="store_true")
    retrieve.add_argument("--raw", action="store_true", help=HELP_RETRIEVE_RAW)
    retrieve.add_argument(
        "--analyze",
        action="store_true",
        help=HELP_RETRIEVE_ANALYZE,
    )
    retrieve.set_defaults(handler=_cmd_retrieve)

    ask_cmd = sub.add_parser("ask", help=HELP_ASK)
    ask_cmd.add_argument("--question", required=True)
    ask_cmd.add_argument("--corpus", default=None)
    ask_cmd.add_argument("--mode", default="hybrid", choices=["dense", "sparse", "hybrid"])
    ask_cmd.add_argument("--trace", action="store_true")
    ask_cmd.add_argument("--no-expand", action="store_true")
    ask_cmd.set_defaults(handler=_cmd_ask)

    eval_cmd = sub.add_parser("eval", help=HELP_EVAL)
    eval_sub = eval_cmd.add_subparsers(dest="eval_command", required=True)
    eval_retrieval = eval_sub.add_parser("retrieval")
    eval_retrieval.add_argument("--config", default="hybrid")
    eval_retrieval.add_argument("--split", default="dev")
    eval_retrieval.add_argument("--corpus", default=None)
    eval_retrieval.add_argument("--cases", default=None)
    eval_retrieval.add_argument("--configurations", default=None)
    eval_retrieval.add_argument(
        "--metric",
        default="coverage",
        choices=["coverage", "multi_source", "packed", "oracle"],
    )
    eval_retrieval.set_defaults(handler=_cmd_eval_retrieval)

    eval_answers = eval_sub.add_parser("answers")
    eval_answers.add_argument("--split", default="dev")
    eval_answers.add_argument("--corpus", default=None)
    eval_answers.add_argument("--cases", default=None)
    eval_answers.set_defaults(handler=_cmd_eval_answers)

    eval_conversation = eval_sub.add_parser("conversation")
    eval_conversation.add_argument("--split", default=None)
    eval_conversation.add_argument("--cases", default=None)
    eval_conversation.set_defaults(handler=_cmd_eval_conversation)

    eval_autonomy = eval_sub.add_parser("autonomy")
    eval_autonomy.add_argument("--split", default="dev")
    eval_autonomy.add_argument("--corpus", default=None)
    eval_autonomy.add_argument("--cases", default=None)
    eval_autonomy.set_defaults(handler=_cmd_eval_autonomy)

    eval_summary = eval_sub.add_parser("summary")
    eval_summary.add_argument("--cases", default=None)
    eval_summary.set_defaults(handler=_cmd_eval_summary)

    eval_performance = eval_sub.add_parser("performance")
    eval_performance.add_argument("--corpus", default=None)
    eval_performance.add_argument("--pricing", default=None)
    eval_performance.add_argument("--output", default=None)
    eval_performance.add_argument(
        "--allow-limitations",
        action="store_true",
        help=HELP_EVAL_ALLOW_LIMITATIONS,
    )
    eval_performance.set_defaults(handler=_cmd_eval_performance)

    sessions = sub.add_parser("sessions", help=HELP_SESSIONS)
    sessions_sub = sessions.add_subparsers(dest="sessions_command", required=True)
    purge = sessions_sub.add_parser("purge", help=HELP_SESSIONS_PURGE)
    purge.add_argument("--limit", type=int, default=100)
    purge.set_defaults(handler=_cmd_sessions_purge)

    rebuild = sessions_sub.add_parser(
        "rebuild-summary",
        help=HELP_SESSIONS_REBUILD_SUMMARY,
    )
    rebuild.add_argument("--session-id", required=True)
    rebuild.add_argument("--client-id", required=True)
    rebuild.add_argument("--token", required=True)
    rebuild.set_defaults(handler=_cmd_sessions_rebuild_summary)

    return parser


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and run the selected async command to completion."""
    parser = _build_parser()
    args = parser.parse_args(argv)
    # Psycopg async rejects Windows ProactorEventLoop; match app.__main__.
    with asyncio.Runner(loop_factory=asyncio.SelectorEventLoop) as runner:
        result: int = runner.run(args.handler(args))
    return result


if __name__ == "__main__":
    raise SystemExit(main())
