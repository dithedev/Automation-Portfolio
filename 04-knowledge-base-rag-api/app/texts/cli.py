"""Operator-facing CLI help and diagnostic messages."""

HELP_INGEST = "Build or reuse a knowledge-base generation"
HELP_INDEX = "Inspect and maintain published indexes"
HELP_RETRIEVE = "Search the active knowledge-base generation"
HELP_RETRIEVE_RAW = "Skip query analysis"
HELP_RETRIEVE_ANALYZE = "Run query analysis before retrieval"
HELP_ASK = "Run local grounded ask without HTTP"
HELP_EVAL = "Run evaluation suites"
HELP_EVAL_ALLOW_LIMITATIONS = (
    "Exit 0 even when cost targets are exceeded (record Known Limitations)"
)
HELP_SESSIONS = "Maintain conversation sessions"
HELP_SESSIONS_PURGE = "Delete expired sessions without AI calls"
HELP_SESSIONS_REBUILD_SUMMARY = "Rebuild a typed conversation summary from original user messages"

ERROR_EMPTY_PERFORMANCE_QUESTION = (
    "Performance fixture question is empty after removing the session prefix."
)
MSG_CORPUS_MISSING = "corpus_missing"
MSG_ACTIVE_GENERATION_MISSING = "active_generation_missing"
MSG_UNKNOWN_PROFILE_PREFIX = "unknown_profile="
MSG_FAILED_CASES_PREFIX = "failed_cases="
MSG_KNOWN_LIMITATIONS_PREFIX = "known_limitations="
MSG_REBUILD_FAILED_PREFIX = "rebuild_failed reason="
