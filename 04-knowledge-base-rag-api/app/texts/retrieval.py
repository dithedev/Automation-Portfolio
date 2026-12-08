"""Store retrieval and packing messages outside service logic."""

RETRIEVAL_ACTIVE_MISSING = "No published generation is available for retrieval."
RETRIEVAL_QUERY_EMPTY = "Retrieval query must contain non-whitespace text."
RETRIEVAL_SPARSE_EMPTY = "Sparse retrieval query produced no searchable terms."
RETRIEVAL_HYDRATION_MISMATCH = "Hydrated chunk generation or content hash does not match."
RETRIEVAL_SEARCH_FAILED = "Vector search request failed."
RETRIEVAL_MODE_INVALID = "Unsupported retrieval search mode."
