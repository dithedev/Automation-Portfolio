"""Expose stable domain failures without leaking database exception details."""


class StorageConflict(Exception):
    """Report an incompatible state transition or reused request identity."""


class ScopeNotFound(Exception):
    """Report a missing resource without revealing another client's data."""


class SchemaRevisionError(Exception):
    """Prevent serving application traffic with an incompatible database schema."""
