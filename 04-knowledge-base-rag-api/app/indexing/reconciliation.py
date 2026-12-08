"""Repair interrupted cross-store activation and prune retained generations."""

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from uuid import UUID

from app.domain.enums import GenerationStatus
from app.domain.models import Generation, GenerationScope
from app.indexing.errors import IndexValidationError
from app.indexing.publication import PublicationCoordinator
from app.repositories.qdrant import QdrantIndexRepository
from app.repositories.unit_of_work import UnitOfWork
from app.texts.indexing import INDEX_PRUNE_ACTIVE_PROTECTED


class ReconcileAction(StrEnum):
    """Describe how an interrupted activation was resolved."""

    CONSISTENT = "consistent"
    COMPLETED_PUBLICATION = "completed_publication"
    ROLLED_BACK_ALIAS = "rolled_back_alias"
    CLEARED_ORPHAN_ALIAS = "cleared_orphan_alias"


@dataclass(frozen=True, slots=True)
class ReconcileResult:
    """Report the reconcile decision and the generation that remains active."""

    action: ReconcileAction
    active_generation_id: UUID | None
    alias_target: str | None


@dataclass(frozen=True, slots=True)
class PruneResult:
    """Report collections and generations removed by explicit retention prune."""

    retained_generation_ids: tuple[UUID, ...]
    pruned_generation_ids: tuple[UUID, ...]
    pruned_collections: tuple[str, ...]


class IndexReconciliation:
    """Finish or roll back alias/pointer divergence without inventing XA semantics."""

    def __init__(
        self,
        work_factory: Callable[[], UnitOfWork],
        index: QdrantIndexRepository,
        *,
        active_alias: str,
        retention_previous: int = 2,
    ) -> None:
        """Retain storage factories and the public alias used by publication."""
        self._work_factory = work_factory
        self._index = index
        self._active_alias = active_alias
        self._retention_previous = retention_previous
        self._publisher = PublicationCoordinator(
            work_factory,
            index,
            active_alias=active_alias,
        )

    async def reconcile(self, corpus_id: UUID) -> ReconcileResult:
        """Make the Qdrant alias agree with PostgreSQL or complete a validated candidate."""
        async with self._work_factory() as work:
            active = await work.generations.get_active(corpus_id)
            alias_target = await self._index.get_alias_target(self._active_alias)
            candidate: Generation | None = None
            if alias_target is not None:
                candidate = await work.generations.get_by_collection(
                    corpus_id,
                    alias_target,
                )

        if active is None:
            if alias_target is None:
                return ReconcileResult(
                    action=ReconcileAction.CONSISTENT,
                    active_generation_id=None,
                    alias_target=None,
                )
            await self._index.remove_alias(self._active_alias)
            return ReconcileResult(
                action=ReconcileAction.CLEARED_ORPHAN_ALIAS,
                active_generation_id=None,
                alias_target=None,
            )

        if alias_target == active.collection_name:
            return ReconcileResult(
                action=ReconcileAction.CONSISTENT,
                active_generation_id=active.id,
                alias_target=alias_target,
            )

        if (
            candidate is not None
            and candidate.status is GenerationStatus.VALIDATED
            and alias_target == candidate.collection_name
        ):
            published = await self._publisher.publish(
                GenerationScope(
                    corpus_id=corpus_id,
                    generation_id=candidate.id,
                )
            )
            return ReconcileResult(
                action=ReconcileAction.COMPLETED_PUBLICATION,
                active_generation_id=published.id,
                alias_target=published.collection_name,
            )

        await self._index.switch_alias(self._active_alias, active.collection_name)
        await self._publisher.check_consistency(
            GenerationScope(corpus_id=corpus_id, generation_id=active.id)
        )
        return ReconcileResult(
            action=ReconcileAction.ROLLED_BACK_ALIAS,
            active_generation_id=active.id,
            alias_target=active.collection_name,
        )

    async def prune(self, corpus_id: UUID) -> PruneResult:
        """Keep active plus N prior published/retired generations; delete the rest."""
        async with self._work_factory() as work:
            active = await work.generations.get_active(corpus_id)
            if active is None:
                return PruneResult(
                    retained_generation_ids=(),
                    pruned_generation_ids=(),
                    pruned_collections=(),
                )

            generations = await work.generations.list_for_corpus(corpus_id)
            retained: list[Generation] = [active]
            for generation in generations:
                if generation.id == active.id:
                    continue
                if generation.status not in {
                    GenerationStatus.PUBLISHED,
                    GenerationStatus.RETIRED,
                }:
                    continue
                if len(retained) >= self._retention_previous + 1:
                    break
                retained.append(generation)

            retained_ids = {generation.id for generation in retained}
            pruned = [generation for generation in generations if generation.id not in retained_ids]

            pruned_collections: list[str] = []
            for generation in pruned:
                if generation.id == active.id:
                    raise IndexValidationError(INDEX_PRUNE_ACTIVE_PROTECTED)
                await self._index.delete_generation_collection(generation.collection_name)
                pruned_collections.append(generation.collection_name)
                # PostgreSQL keeps published/retired rows immutable; only failed/building delete.
                if generation.status in {
                    GenerationStatus.FAILED,
                    GenerationStatus.BUILDING,
                }:
                    await work.generations.delete(
                        GenerationScope(
                            corpus_id=corpus_id,
                            generation_id=generation.id,
                        )
                    )

            await work.commit()

        return PruneResult(
            retained_generation_ids=tuple(generation.id for generation in retained),
            pruned_generation_ids=tuple(generation.id for generation in pruned),
            pruned_collections=tuple(pruned_collections),
        )
