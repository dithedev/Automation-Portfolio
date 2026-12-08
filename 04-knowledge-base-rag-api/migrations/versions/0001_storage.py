"""Create the reviewed initial PostgreSQL schema and its invariant guards."""

# ruff: noqa: E501

from alembic import op

revision = "0001_storage"
down_revision = None
branch_labels = None
depends_on = None

# Frozen DDL: this revision must not import the application's evolving metadata.
UPGRADE_STATEMENTS = (
    """
CREATE TABLE corpora (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	name TEXT NOT NULL, 
	active_generation_id UUID, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_corpora PRIMARY KEY (id), 
	CONSTRAINT uq_corpora_name UNIQUE (name)
)
    """,
    """
CREATE TABLE prompt_versions (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	name TEXT NOT NULL, 
	version TEXT NOT NULL, 
	content_hash VARCHAR(64) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_prompt_versions PRIMARY KEY (id), 
	CONSTRAINT uq_prompt_versions_name_version UNIQUE (name, version), 
	CONSTRAINT ck_prompt_versions_content_hash CHECK (length(content_hash) = 64)
)
    """,
    """
CREATE TABLE sessions (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	client_id TEXT NOT NULL, 
	token_hash VARCHAR(64) NOT NULL, 
	revision INTEGER DEFAULT '0' NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	last_activity_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	idle_expires_at TIMESTAMP WITH TIME ZONE DEFAULT now() + interval '24 hours' NOT NULL, 
	absolute_expires_at TIMESTAMP WITH TIME ZONE DEFAULT now() + interval '7 days' NOT NULL, 
	CONSTRAINT pk_sessions PRIMARY KEY (id), 
	CONSTRAINT uq_sessions_id_client_id UNIQUE (id, client_id), 
	CONSTRAINT ck_sessions_revision CHECK (revision >= 0), 
	CONSTRAINT ck_sessions_token_hash CHECK (length(token_hash) = 64), 
	CONSTRAINT ck_sessions_expiry CHECK (idle_expires_at <= absolute_expires_at), 
	CONSTRAINT uq_sessions_token_hash UNIQUE (token_hash)
)
    """,
    """
CREATE TABLE conversation_summaries (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	session_id UUID NOT NULL, 
	version INTEGER NOT NULL, 
	covered_through_sequence INTEGER NOT NULL, 
	schema_version TEXT NOT NULL, 
	content JSONB NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_conversation_summaries PRIMARY KEY (id), 
	CONSTRAINT uq_conversation_summaries_session_id_version UNIQUE (session_id, version), 
	CONSTRAINT ck_conversation_summaries_sequence CHECK (version > 0 AND covered_through_sequence > 0), 
	CONSTRAINT fk_conversation_summaries_session_id_sessions FOREIGN KEY(session_id) REFERENCES sessions (id) ON DELETE CASCADE
)
    """,
    """
CREATE TABLE generations (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	corpus_id UUID NOT NULL, 
	fingerprint VARCHAR(64) NOT NULL, 
	collection_name TEXT NOT NULL, 
	status TEXT DEFAULT 'building' NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	published_at TIMESTAMP WITH TIME ZONE, 
	CONSTRAINT pk_generations PRIMARY KEY (id), 
	CONSTRAINT uq_generations_corpus_id_id UNIQUE (corpus_id, id), 
	CONSTRAINT uq_generations_corpus_id_fingerprint UNIQUE (corpus_id, fingerprint), 
	CONSTRAINT ck_generations_status CHECK (status IN ('building','validated','published','retired','failed')), 
	CONSTRAINT ck_generations_fingerprint CHECK (length(fingerprint) = 64), 
	CONSTRAINT fk_generations_corpus_id_corpora FOREIGN KEY(corpus_id) REFERENCES corpora (id) ON DELETE CASCADE, 
	CONSTRAINT uq_generations_collection_name UNIQUE (collection_name)
)
    """,
    """
CREATE TABLE evaluation_runs (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	corpus_id UUID NOT NULL, 
	generation_id UUID NOT NULL, 
	dataset_hash VARCHAR(64) NOT NULL, 
	configuration JSONB NOT NULL, 
	metrics JSONB NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_evaluation_runs PRIMARY KEY (id), 
	CONSTRAINT fk_evaluation_runs_corpus_id_generation_id_generations FOREIGN KEY(corpus_id, generation_id) REFERENCES generations (corpus_id, id) ON DELETE CASCADE, 
	CONSTRAINT ck_evaluation_runs_dataset_hash CHECK (length(dataset_hash) = 64)
)
    """,
    """
CREATE TABLE generation_documents (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	corpus_id UUID NOT NULL, 
	generation_id UUID NOT NULL, 
	document_id TEXT NOT NULL, 
	version TEXT NOT NULL, 
	title TEXT NOT NULL, 
	status TEXT NOT NULL, 
	authority TEXT NOT NULL, 
	effective_from TIMESTAMP WITH TIME ZONE NOT NULL, 
	effective_to TIMESTAMP WITH TIME ZONE, 
	raw_bytes BYTEA NOT NULL, 
	canonical_text TEXT NOT NULL, 
	content_hash VARCHAR(64) NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_generation_documents PRIMARY KEY (id), 
	CONSTRAINT fk_generation_documents_corpus_id_generation_id_generations FOREIGN KEY(corpus_id, generation_id) REFERENCES generations (corpus_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_generation_documents_corpus_id_generation_id_id UNIQUE (corpus_id, generation_id, id), 
	CONSTRAINT uq_generation_documents_corpus_id_generation_id_documen_db6f UNIQUE (corpus_id, generation_id, document_id, version), 
	CONSTRAINT ck_generation_documents_effective_interval CHECK (effective_to IS NULL OR effective_to > effective_from), 
	CONSTRAINT ck_generation_documents_status CHECK (status IN ('active','archived','draft')), 
	CONSTRAINT ck_generation_documents_authority CHECK (authority IN ('canonical','guide')), 
	CONSTRAINT ck_generation_documents_content_hash CHECK (length(content_hash) = 64), 
	CONSTRAINT ck_generation_documents_source_hash CHECK (content_hash = encode(sha256(raw_bytes), 'hex'))
)
    """,
    """
CREATE TABLE ingestion_runs (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	corpus_id UUID NOT NULL, 
	generation_id UUID, 
	status TEXT NOT NULL, 
	metrics JSONB DEFAULT '{}'::jsonb NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	finished_at TIMESTAMP WITH TIME ZONE, 
	CONSTRAINT pk_ingestion_runs PRIMARY KEY (id), 
	CONSTRAINT fk_ingestion_runs_corpus_id_generation_id_generations FOREIGN KEY(corpus_id, generation_id) REFERENCES generations (corpus_id, id) ON DELETE CASCADE, 
	CONSTRAINT ck_ingestion_runs_status CHECK (status IN ('running','completed','failed','no_op')), 
	CONSTRAINT fk_ingestion_runs_corpus_id_corpora FOREIGN KEY(corpus_id) REFERENCES corpora (id) ON DELETE CASCADE
)
    """,
    """
CREATE TABLE turns (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	session_id UUID NOT NULL, 
	client_turn_id TEXT NOT NULL, 
	request_hash VARCHAR(64) NOT NULL, 
	sequence INTEGER NOT NULL, 
	status TEXT DEFAULT 'pending' NOT NULL, 
	corpus_id UUID, 
	generation_id UUID, 
	response JSONB, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	completed_at TIMESTAMP WITH TIME ZONE, 
	CONSTRAINT pk_turns PRIMARY KEY (id), 
	CONSTRAINT uq_turns_session_id_id UNIQUE (session_id, id), 
	CONSTRAINT uq_turns_session_id_sequence UNIQUE (session_id, sequence), 
	CONSTRAINT uq_turns_session_id_client_turn_id UNIQUE (session_id, client_turn_id), 
	CONSTRAINT fk_turns_corpus_id_generation_id_generations FOREIGN KEY(corpus_id, generation_id) REFERENCES generations (corpus_id, id), 
	CONSTRAINT ck_turns_sequence CHECK (sequence > 0), 
	CONSTRAINT ck_turns_request_hash CHECK (length(request_hash) = 64), 
	CONSTRAINT ck_turns_scope CHECK ((corpus_id IS NULL) = (generation_id IS NULL)), 
	CONSTRAINT ck_turns_status CHECK (status IN ('pending','completed','failed')), 
	CONSTRAINT ck_turns_completion CHECK ((status = 'pending' AND completed_at IS NULL AND response IS NULL) OR (status = 'completed' AND completed_at IS NOT NULL AND response IS NOT NULL) OR (status = 'failed' AND completed_at IS NOT NULL)), 
	CONSTRAINT fk_turns_session_id_sessions FOREIGN KEY(session_id) REFERENCES sessions (id) ON DELETE CASCADE
)
    """,
    """
CREATE TABLE idempotency_records (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	session_id UUID NOT NULL, 
	client_id TEXT NOT NULL, 
	key TEXT NOT NULL, 
	request_hash VARCHAR(64) NOT NULL, 
	turn_id UUID NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_idempotency_records PRIMARY KEY (id), 
	CONSTRAINT fk_idempotency_records_session_id_client_id_sessions FOREIGN KEY(session_id, client_id) REFERENCES sessions (id, client_id) ON DELETE CASCADE, 
	CONSTRAINT fk_idempotency_records_session_id_turn_id_turns FOREIGN KEY(session_id, turn_id) REFERENCES turns (session_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_idempotency_records_session_id_client_id_key UNIQUE (session_id, client_id, key), 
	CONSTRAINT uq_idempotency_records_turn_id UNIQUE (turn_id), 
	CONSTRAINT ck_idempotency_records_request_hash CHECK (length(request_hash) = 64)
)
    """,
    """
CREATE TABLE messages (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	session_id UUID NOT NULL, 
	turn_id UUID NOT NULL, 
	role TEXT NOT NULL, 
	content TEXT NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_messages PRIMARY KEY (id), 
	CONSTRAINT fk_messages_session_id_turn_id_turns FOREIGN KEY(session_id, turn_id) REFERENCES turns (session_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_messages_turn_id_role UNIQUE (turn_id, role), 
	CONSTRAINT ck_messages_role CHECK (role IN ('user','assistant')), 
	CONSTRAINT fk_messages_session_id_sessions FOREIGN KEY(session_id) REFERENCES sessions (id) ON DELETE CASCADE
)
    """,
    """
CREATE TABLE sections (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	corpus_id UUID NOT NULL, 
	generation_id UUID NOT NULL, 
	document_row_id UUID NOT NULL, 
	anchor TEXT NOT NULL, 
	ordinal INTEGER NOT NULL, 
	start_offset INTEGER NOT NULL, 
	end_offset INTEGER NOT NULL, 
	CONSTRAINT pk_sections PRIMARY KEY (id), 
	CONSTRAINT fk_sections_corpus_id_generation_id_generations FOREIGN KEY(corpus_id, generation_id) REFERENCES generations (corpus_id, id) ON DELETE CASCADE, 
	CONSTRAINT fk_sections_corpus_id_generation_id_document_row_id_gen_9dfe FOREIGN KEY(corpus_id, generation_id, document_row_id) REFERENCES generation_documents (corpus_id, generation_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_sections_corpus_id_generation_id_document_row_id_id UNIQUE (corpus_id, generation_id, document_row_id, id), 
	CONSTRAINT uq_sections_document_row_id_anchor UNIQUE (document_row_id, anchor), 
	CONSTRAINT uq_sections_document_row_id_ordinal UNIQUE (document_row_id, ordinal), 
	CONSTRAINT ck_sections_span CHECK (start_offset >= 0 AND end_offset > start_offset AND ordinal >= 0)
)
    """,
    """
CREATE TABLE chunks (
	id UUID DEFAULT gen_random_uuid() NOT NULL, 
	corpus_id UUID NOT NULL, 
	generation_id UUID NOT NULL, 
	document_row_id UUID NOT NULL, 
	section_id UUID NOT NULL, 
	parent_chunk_id UUID, 
	kind TEXT NOT NULL, 
	start_offset INTEGER NOT NULL, 
	end_offset INTEGER NOT NULL, 
	text TEXT NOT NULL, 
	content_hash VARCHAR(64) NOT NULL, 
	token_count INTEGER NOT NULL, 
	created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL, 
	CONSTRAINT pk_chunks PRIMARY KEY (id), 
	CONSTRAINT fk_chunks_corpus_id_generation_id_generations FOREIGN KEY(corpus_id, generation_id) REFERENCES generations (corpus_id, id) ON DELETE CASCADE, 
	CONSTRAINT fk_chunks_corpus_id_generation_id_document_row_id_secti_e3f1 FOREIGN KEY(corpus_id, generation_id, document_row_id, section_id) REFERENCES sections (corpus_id, generation_id, document_row_id, id) ON DELETE CASCADE, 
	CONSTRAINT uq_chunks_corpus_id_generation_id_document_row_id_section_id_id UNIQUE (corpus_id, generation_id, document_row_id, section_id, id), 
	CONSTRAINT ck_chunks_span CHECK (start_offset >= 0 AND end_offset > start_offset AND token_count > 0), 
	CONSTRAINT ck_chunks_kind CHECK (kind IN ('parent','child')), 
	CONSTRAINT ck_chunks_parent CHECK (parent_chunk_id IS NULL OR parent_chunk_id <> id), 
	CONSTRAINT ck_chunks_content_hash CHECK (length(content_hash) = 64), 
	CONSTRAINT fk_chunks_parent_scope FOREIGN KEY(corpus_id, generation_id, document_row_id, section_id, parent_chunk_id) REFERENCES chunks (corpus_id, generation_id, document_row_id, section_id, id) ON DELETE CASCADE, 
	CONSTRAINT ck_chunks_text_hash CHECK (content_hash = encode(sha256(convert_to(text, 'UTF8')), 'hex'))
)
    """,
    """
ALTER TABLE corpora ADD CONSTRAINT fk_corpora_active_generation FOREIGN KEY(id, active_generation_id) REFERENCES generations (corpus_id, id) DEFERRABLE INITIALLY DEFERRED
    """,
    """
CREATE INDEX ix_sessions_absolute_expires_at ON sessions (absolute_expires_at)
    """,
    """
CREATE INDEX ix_sessions_idle_expires_at ON sessions (idle_expires_at)
    """,
    """
CREATE UNIQUE INDEX uq_generations_published ON generations (corpus_id) WHERE status = 'published'
    """,
    """
CREATE UNIQUE INDEX uq_turns_pending_session ON turns (session_id) WHERE status = 'pending'
    """,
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
    """,
    """
CREATE TRIGGER guard_generation BEFORE INSERT OR UPDATE OR DELETE ON generations
FOR EACH ROW EXECUTE FUNCTION guard_generation()
    """,
    """
-- Deferred checks allow retiring the old generation and moving the pointer in one transaction.
CREATE FUNCTION check_publication() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE cid uuid;
BEGIN
  IF TG_TABLE_NAME = 'corpora' THEN cid := NEW.id; ELSE cid := NEW.corpus_id; END IF;
  IF EXISTS (
    SELECT 1 FROM corpora c WHERE c.id = cid AND (
      (c.active_generation_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM generations g WHERE g.corpus_id = cid
          AND g.id = c.active_generation_id AND g.status = 'published'))
      OR EXISTS (SELECT 1 FROM generations g WHERE g.corpus_id = cid
        AND g.status = 'published' AND g.id IS DISTINCT FROM c.active_generation_id)
    )
  ) THEN RAISE EXCEPTION 'publication pointer and status disagree' USING ERRCODE = '23514'; END IF;
  RETURN NULL;
END $$
    """,
    """
CREATE CONSTRAINT TRIGGER check_corpus_publication AFTER INSERT OR UPDATE ON corpora
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_publication()
    """,
    """
CREATE CONSTRAINT TRIGGER check_generation_publication AFTER INSERT OR UPDATE ON generations
DEFERRABLE INITIALLY DEFERRED FOR EACH ROW EXECUTE FUNCTION check_publication()
    """,
    """
CREATE FUNCTION guard_source() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE cid uuid; gid uuid; lifecycle text;
BEGIN
  IF TG_OP = 'DELETE' THEN cid := OLD.corpus_id; gid := OLD.generation_id;
  ELSE cid := NEW.corpus_id; gid := NEW.generation_id; END IF;
  IF TG_OP = 'UPDATE' THEN
    RAISE EXCEPTION 'source scope is immutable' USING ERRCODE = '23514';
  END IF;
  SELECT status INTO lifecycle FROM generations WHERE corpus_id = cid AND id = gid FOR SHARE;
  IF lifecycle IS NOT NULL AND lifecycle <> 'building' THEN
    RAISE EXCEPTION 'retained source is immutable' USING ERRCODE = '23514';
  END IF;
  IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
  RETURN NEW;
END $$
    """,
    """
CREATE TRIGGER guard_documents BEFORE INSERT OR UPDATE OR DELETE ON generation_documents
FOR EACH ROW EXECUTE FUNCTION guard_source()
    """,
    """
CREATE TRIGGER guard_sections BEFORE INSERT OR UPDATE OR DELETE ON sections
FOR EACH ROW EXECUTE FUNCTION guard_source()
    """,
    """
CREATE TRIGGER guard_chunks BEFORE INSERT OR UPDATE OR DELETE ON chunks
FOR EACH ROW EXECUTE FUNCTION guard_source()
    """,
    """
CREATE FUNCTION check_source_span() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE source_text text; section_start integer; section_end integer; parent_record record;
BEGIN
  SELECT canonical_text INTO source_text FROM generation_documents
  WHERE corpus_id = NEW.corpus_id AND generation_id = NEW.generation_id AND id = NEW.document_row_id;
  IF source_text IS NULL OR NEW.end_offset > char_length(source_text) THEN
    RAISE EXCEPTION 'source span is outside the document' USING ERRCODE = '23514';
  END IF;
  IF TG_TABLE_NAME = 'chunks' THEN
    SELECT start_offset, end_offset INTO section_start, section_end FROM sections
    WHERE corpus_id = NEW.corpus_id AND generation_id = NEW.generation_id
      AND document_row_id = NEW.document_row_id AND id = NEW.section_id;
    IF section_start IS NULL OR NEW.start_offset < section_start OR NEW.end_offset > section_end
       OR NEW.text IS DISTINCT FROM substring(source_text FROM NEW.start_offset + 1 FOR NEW.end_offset - NEW.start_offset) THEN
      RAISE EXCEPTION 'chunk does not match canonical span' USING ERRCODE = '23514';
    END IF;
    IF NEW.parent_chunk_id IS NOT NULL THEN
      SELECT * INTO parent_record FROM chunks WHERE id = NEW.parent_chunk_id;
      IF parent_record.kind <> 'parent' OR NEW.kind <> 'child'
         OR NEW.start_offset < parent_record.start_offset OR NEW.end_offset > parent_record.end_offset THEN
        RAISE EXCEPTION 'invalid chunk parent span' USING ERRCODE = '23514';
      END IF;
    END IF;
  END IF;
  RETURN NEW;
END $$
    """,
    """
CREATE TRIGGER check_section_span BEFORE INSERT OR UPDATE ON sections
FOR EACH ROW EXECUTE FUNCTION check_source_span()
    """,
    """
CREATE TRIGGER check_chunk_span BEFORE INSERT OR UPDATE ON chunks
FOR EACH ROW EXECUTE FUNCTION check_source_span()
    """,
    """
CREATE FUNCTION guard_transcript() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE turn_state text;
BEGIN
  IF TG_OP = 'DELETE' THEN
    IF EXISTS (SELECT 1 FROM sessions WHERE id = OLD.session_id) THEN
      RAISE EXCEPTION 'transcript may only be deleted with its session' USING ERRCODE = '23514';
    END IF;
    RETURN OLD;
  END IF;
  IF TG_OP = 'UPDATE' THEN
    RAISE EXCEPTION 'transcript is append only' USING ERRCODE = '23514';
  END IF;
  SELECT status INTO turn_state FROM turns WHERE session_id = NEW.session_id AND id = NEW.turn_id FOR SHARE;
  IF turn_state IS DISTINCT FROM 'pending' THEN
    RAISE EXCEPTION 'messages require an owned pending turn' USING ERRCODE = '23514';
  END IF;
  RETURN NEW;
END $$
    """,
    """
CREATE TRIGGER guard_messages BEFORE INSERT OR UPDATE OR DELETE ON messages
FOR EACH ROW EXECUTE FUNCTION guard_transcript()
    """,
)


def upgrade() -> None:
    """Create all storage tables, indexes, and reviewed PostgreSQL guards."""
    for statement in UPGRADE_STATEMENTS:
        op.execute(statement)


def downgrade() -> None:
    """Explicitly remove this schema's objects without touching other schemas."""
    op.execute("ALTER TABLE corpora DROP CONSTRAINT fk_corpora_active_generation")
    op.execute("DROP TABLE chunks")
    op.execute("DROP TABLE sections")
    op.execute("DROP TABLE messages")
    op.execute("DROP TABLE idempotency_records")
    op.execute("DROP TABLE turns")
    op.execute("DROP TABLE ingestion_runs")
    op.execute("DROP TABLE generation_documents")
    op.execute("DROP TABLE evaluation_runs")
    op.execute("DROP TABLE generations")
    op.execute("DROP TABLE conversation_summaries")
    op.execute("DROP TABLE sessions")
    op.execute("DROP TABLE prompt_versions")
    op.execute("DROP TABLE corpora")
    op.execute("DROP FUNCTION guard_transcript()")
    op.execute("DROP FUNCTION check_source_span()")
    op.execute("DROP FUNCTION guard_source()")
    op.execute("DROP FUNCTION check_publication()")
    op.execute("DROP FUNCTION guard_generation()")
