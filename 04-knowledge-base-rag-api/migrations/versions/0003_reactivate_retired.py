"""Allow retired generations to be republished when corpus fingerprint returns."""

from alembic import op

revision = "0003_reactivate_retired"
down_revision = "0002_embedding_cache"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Permit retired → published for fingerprint reactivation without rebuild."""
    op.execute("DROP TRIGGER IF EXISTS guard_generation ON generations")
    op.execute("DROP FUNCTION IF EXISTS guard_generation()")
    op.execute(
        """
CREATE FUNCTION guard_generation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'building' OR NEW.published_at IS NOT NULL THEN
      RAISE EXCEPTION 'generation must start building' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'building' AND OLD.status <> 'failed' THEN
      RAISE EXCEPTION 'retained generation is immutable' USING ERRCODE = '23514';
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.corpus_id IS DISTINCT FROM OLD.corpus_id
     OR NEW.fingerprint IS DISTINCT FROM OLD.fingerprint
     OR NEW.collection_name IS DISTINCT FROM OLD.collection_name
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'generation identity is immutable' USING ERRCODE = '23514';
  END IF;
  IF NOT ((OLD.status = 'building' AND NEW.status IN ('validated','failed'))
       OR (OLD.status = 'validated' AND NEW.status = 'published')
       OR (OLD.status = 'published' AND NEW.status = 'retired')
       OR (OLD.status = 'retired' AND NEW.status = 'published')) THEN
    RAISE EXCEPTION 'invalid generation transition' USING ERRCODE = '23514';
  END IF;
  IF OLD.status = 'validated' THEN
    IF NEW.published_at IS NULL THEN
      RAISE EXCEPTION 'publication timestamp is required' USING ERRCODE = '23514';
    END IF;
  ELSIF NEW.published_at IS DISTINCT FROM OLD.published_at THEN
    RAISE EXCEPTION 'publication timestamp is immutable' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$
"""
    )
    op.execute(
        """
CREATE TRIGGER guard_generation BEFORE INSERT OR UPDATE OR DELETE ON generations
FOR EACH ROW EXECUTE FUNCTION guard_generation()
"""
    )


def downgrade() -> None:
    """Restore the original generation transition guard without reactivation."""
    op.execute("DROP TRIGGER IF EXISTS guard_generation ON generations")
    op.execute("DROP FUNCTION IF EXISTS guard_generation()")
    op.execute(
        """
CREATE FUNCTION guard_generation() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF TG_OP = 'INSERT' THEN
    IF NEW.status <> 'building' OR NEW.published_at IS NOT NULL THEN
      RAISE EXCEPTION 'generation must start building' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
  END IF;
  IF TG_OP = 'DELETE' THEN
    IF OLD.status <> 'building' AND OLD.status <> 'failed' THEN
      RAISE EXCEPTION 'retained generation is immutable' USING ERRCODE = '23514';
    END IF;
    RETURN OLD;
  END IF;
  IF NEW.id IS DISTINCT FROM OLD.id OR NEW.corpus_id IS DISTINCT FROM OLD.corpus_id
     OR NEW.fingerprint IS DISTINCT FROM OLD.fingerprint
     OR NEW.collection_name IS DISTINCT FROM OLD.collection_name
     OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
    RAISE EXCEPTION 'generation identity is immutable' USING ERRCODE = '23514';
  END IF;
  IF NOT ((OLD.status = 'building' AND NEW.status IN ('validated','failed'))
       OR (OLD.status = 'validated' AND NEW.status = 'published')
       OR (OLD.status = 'published' AND NEW.status = 'retired')) THEN
    RAISE EXCEPTION 'invalid generation transition' USING ERRCODE = '23514';
  END IF;
  IF OLD.status = 'validated' THEN
    IF NEW.published_at IS NULL THEN
      RAISE EXCEPTION 'publication timestamp is required' USING ERRCODE = '23514';
    END IF;
  ELSIF NEW.published_at IS DISTINCT FROM OLD.published_at THEN
    RAISE EXCEPTION 'publication timestamp is immutable' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$
"""
    )
    op.execute(
        """
CREATE TRIGGER guard_generation BEFORE INSERT OR UPDATE OR DELETE ON generations
FOR EACH ROW EXECUTE FUNCTION guard_generation()
"""
    )
