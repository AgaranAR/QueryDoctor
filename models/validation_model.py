from typing import Literal
from pydantic import BaseModel, Field


class ValidationResult(BaseModel):
    """Deterministic validation verdict for an LLM-proposed index candidate."""

    is_valid: bool
    status: Literal["approved_for_sandbox", "rejected"]
    table_name: str | None = None
    columns: list[str] = Field(default_factory=list)
    include_columns: list[str] = Field(default_factory=list)
    index_method: str | None = None
    where_clause: str | None = None
    canonical_index_name: str | None = None
    canonical_sql: str | None = Field(
        default=None,
        description="Deterministically reconstructed CREATE INDEX SQL safe for sandbox execution.",
    )
    rejection_reasons: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    existing_indexes_checked: list[str] = Field(default_factory=list)
