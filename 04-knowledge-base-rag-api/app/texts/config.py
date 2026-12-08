"""Human-readable configuration validation diagnostics."""

ERROR_OPENAI_API_KEY_REQUIRED = "OPENAI_API_KEY is required"
ERROR_DEBUG_TRACE_DIR_PUBLIC = "debug_trace_dir is forbidden when public_mode is true"
ERROR_RETRIEVAL_FUSED_LIMIT = "retrieval_fused_limit must be >= max_query_parts ({fused} < {parts})"
