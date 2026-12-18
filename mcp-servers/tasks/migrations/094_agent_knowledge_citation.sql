ALTER TABLE tasks.agent_knowledge_source ADD COLUMN IF NOT EXISTS pdf bytea;
-- Existing sources retain adjacent-passage context without a physical page.
ALTER TABLE tasks.agent_knowledge_passage
    ADD COLUMN IF NOT EXISTS page integer,
    ADD COLUMN IF NOT EXISTS excerpt_start integer,
    ADD COLUMN IF NOT EXISTS page_start integer,
    ADD COLUMN IF NOT EXISTS page_end integer;
