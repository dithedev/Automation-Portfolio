"""Share typed row mapping internally without exposing arbitrary SQL to services."""

from collections.abc import Mapping
from typing import Any

from sqlalchemy import RowMapping
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.errors import ScopeNotFound
from app.domain.models import Record
from app.texts.storage import RESOURCE_NOT_FOUND


class Repository:
    """Use the caller's transaction and leave commit decisions to its unit of work."""

    def __init__(self, session: AsyncSession) -> None:
        """Bind a repository to one transaction-local asynchronous session."""
        self._session = session


def mapped[T: Record](model: type[T], row: RowMapping | Mapping[str, Any] | None) -> T:
    """Convert one storage row into an immutable DTO or a scoped missing error."""
    if row is None:
        raise ScopeNotFound(RESOURCE_NOT_FOUND)
    return model.model_validate(dict(row))
