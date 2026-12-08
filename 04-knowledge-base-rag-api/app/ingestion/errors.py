"""Define controlled failures raised for invalid corpus input."""


class CorpusValidationError(ValueError):
    """Report invalid source content without exposing parser internals."""
