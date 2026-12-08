"""${message}."""

from alembic import op
import sqlalchemy as sa
${imports if imports else ""}

revision = ${repr(up_revision)}
down_revision = ${repr(down_revision)}
branch_labels = ${repr(branch_labels)}
depends_on = ${repr(depends_on)}


def upgrade() -> None:
    """Apply the reviewed forward schema change."""
    ${upgrades if upgrades else "pass"}


def downgrade() -> None:
    """Reverse this schema revision through an explicit operator command."""
    ${downgrades if downgrades else "pass"}
