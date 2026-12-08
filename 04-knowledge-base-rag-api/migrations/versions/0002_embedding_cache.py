"""Add a reusable exact-input dense embedding cache."""

from alembic import op

revision = "0002_embedding_cache"
down_revision = "0001_storage"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Create a generation-independent cache with strict key and shape guards."""
    op.execute(
        """
CREATE TABLE embedding_cache (
    model TEXT NOT NULL,
    dimensions INTEGER NOT NULL,
    input_hash VARCHAR(64) NOT NULL,
    vector DOUBLE PRECISION[] NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    CONSTRAINT pk_embedding_cache PRIMARY KEY (model, dimensions, input_hash),
    CONSTRAINT ck_embedding_cache_model CHECK (length(model) > 0),
    CONSTRAINT ck_embedding_cache_dimensions CHECK (dimensions > 0),
    CONSTRAINT ck_embedding_cache_input_hash
        CHECK (input_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT ck_embedding_cache_vector_dimensions
        CHECK (cardinality(vector) = dimensions)
)
        """
    )


def downgrade() -> None:
    """Remove only the embedding cache introduced by this revision."""
    op.execute("DROP TABLE embedding_cache")
