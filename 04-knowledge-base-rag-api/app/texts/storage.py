"""Keep operational storage error messages outside repository implementations."""

RESOURCE_NOT_FOUND = "The requested resource is unavailable in this scope."
STATE_CONFLICT = "The requested operation conflicts with the stored state."
SCHEMA_MISMATCH = "Database revision does not match this application. Run explicit migrations."
INVALID_SOURCE = "The source hash or source span does not match the retained canonical source."
UOW_REUSED = "A unit of work cannot be entered more than once."
