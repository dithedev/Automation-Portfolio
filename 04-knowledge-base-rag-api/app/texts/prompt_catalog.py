"""Load prompt resources used by compatibility checks and application services."""

from importlib.resources import files

_COMPATIBILITY_STRUCTURED_OUTPUT_PROMPT = (
    files("app.prompts")
    .joinpath("compatibility_structured_output.txt")
    .read_text(encoding="utf-8")
    .strip()
)

COMPATIBILITY_EMBEDDING_INPUT = (
    files("app.prompts")
    .joinpath("compatibility_embedding_input.txt")
    .read_text(encoding="utf-8")
    .strip()
)


def format_compatibility_prompt(reasoning_effort: str) -> str:
    """Insert the requested reasoning level into the structured-output smoke prompt."""
    if not reasoning_effort:
        raise ValueError("Reasoning effort must not be empty.")

    return _COMPATIBILITY_STRUCTURED_OUTPUT_PROMPT.format(
        reasoning_effort=reasoning_effort,
    )
