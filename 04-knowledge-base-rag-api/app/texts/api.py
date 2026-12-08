"""Define API descriptions and stable user-facing error messages."""

API_TITLE = "Knowledge Base RAG API"

API_DESCRIPTION = (
    "An evidence-grounded assistant for a versioned synthetic SaaS knowledge base. "
    "English is the only evaluated language; other languages are best effort."
)

HEALTH_ROUTE_SUMMARY = "Check whether the API process is running"

HEALTH_ROUTE_DESCRIPTION = (
    "Return process liveness without contacting PostgreSQL, Qdrant, or OpenAI. "
    "A successful response does not indicate that the knowledge base is ready."
)

READY_ROUTE_SUMMARY = "Check whether the knowledge base can serve asks"

READY_ROUTE_DESCRIPTION = (
    "Verify database schema revision, active generation, and Qdrant alias agreement "
    "without spending AI tokens or scrolling the full index."
)

ASK_ROUTE_SUMMARY = "Answer a grounded knowledge-base question"
ASK_ROUTE_DESCRIPTION = (
    "Run retrieve-first Direct Grounded answering with deterministic validation. "
    "Optional session fields continue an authenticated conversation."
)

SOURCES_LIST_SUMMARY = "List documents in the active generation"
SOURCES_LIST_DESCRIPTION = (
    "Return keyset-paginated document metadata for the published corpus generation."
)

SOURCES_GET_SUMMARY = "Fetch one retained source document"
SOURCES_GET_DESCRIPTION = (
    "Return sanitized canonical Markdown for a document in the active or requested generation."
)

SESSIONS_CREATE_SUMMARY = "Create a conversation session"
SESSIONS_CREATE_DESCRIPTION = "Issue an opaque session token and revision for follow-up asks."

SESSIONS_MESSAGES_SUMMARY = "List session messages"
SESSIONS_MESSAGES_DESCRIPTION = (
    "Return recent completed messages for a session owned by the caller."
)

SESSIONS_DELETE_SUMMARY = "Delete a conversation session"
SESSIONS_DELETE_DESCRIPTION = "Revoke an owned session and discard its conversation memory."

UI_INDEX_SUMMARY = "Serve the standalone ask UI"
UI_INDEX_DESCRIPTION = "Return the browser ask interface when static web assets are present."

ERROR_VALIDATION = "The request body or parameters failed validation."
ERROR_INVALID_DOCUMENT_ID = "Invalid document_id."
ERROR_DEADLINE_EXHAUSTED = "request deadline exhausted"
ERROR_CONCURRENCY = "Too many concurrent asks; retry after a short delay."
ERROR_BODY_TOO_LARGE = "The request body exceeds the configured size limit."
ERROR_DEADLINE = "The request exceeded the configured deadline."
ERROR_INDEX_UNAVAILABLE = "The knowledge base index is not ready."
ERROR_INTERNAL = "An unexpected error occurred."
ERROR_PROVIDER = "The model provider returned an invalid or failed response."
ERROR_REVISION_CONFLICT = "The session revision or idempotency key conflicts."
ERROR_SESSION_FORBIDDEN = "The session token does not authorize this resource."
ERROR_SESSION_UNAUTHORIZED = "A valid session token is required."
ERROR_CLIENT_ID_REQUIRED = "X-Client-Id is required when public_mode is enabled."
ERROR_SOURCE_EXPIRED = "The cited generation is no longer retained."
ERROR_SOURCE_NOT_FOUND = "The requested document was not found in the active generation."
ERROR_NOT_READY = "Required storage or index dependencies are unavailable."
ERROR_SPEND_CAP = "The configured demo or monthly spend cap has been reached."
ERROR_DATABASE_UNAVAILABLE = "The database is temporarily unavailable."
ERROR_INVALID_UUID = "Invalid UUID."
ERROR_SESSION_FIELDS_REQUIRED = (
    "session_id, client_turn_id, and expected_revision are required together."
)

ANSWER_INTERACTION = "How can I help with the knowledge base?"
ANSWER_ABSTAINED = "I could not find supporting evidence in the knowledge base."
ANSWER_CONFLICT = "Equal-authority sources conflict; see cited sources."
ANSWER_TECHNICAL_ERROR = "A technical error prevented answering."
CLARIFICATION_FALLBACK = "Could you clarify?"
