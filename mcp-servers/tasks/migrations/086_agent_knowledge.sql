CREATE TABLE IF NOT EXISTS tasks.agent_knowledge_source (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    user_email text NOT NULL,
    agent_id text NOT NULL,
    title text NOT NULL,
    kind text NOT NULL CHECK (kind IN ('note','file','correction')),
    text text NOT NULL,
    version integer NOT NULL DEFAULT 1,
    reply_id text,
    question text NOT NULL DEFAULT '',
    scope text NOT NULL DEFAULT '',
    updated_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (user_email,agent_id,reply_id)
);
CREATE TABLE IF NOT EXISTS tasks.agent_knowledge_passage (
    source_id uuid REFERENCES tasks.agent_knowledge_source(id) ON DELETE CASCADE,
    ordinal integer NOT NULL,
    excerpt text NOT NULL,
    terms tsvector NOT NULL,
    PRIMARY KEY (source_id,ordinal)
);
CREATE INDEX IF NOT EXISTS agent_knowledge_terms ON tasks.agent_knowledge_passage USING gin (terms);
-- Keep the digest after deletion so a delayed upload retry cannot restore it.
CREATE TABLE IF NOT EXISTS tasks.agent_knowledge_request (
    user_email text NOT NULL,
    agent_id text NOT NULL,
    request_key text NOT NULL,
    digest text NOT NULL,
    source_id uuid NOT NULL,
    PRIMARY KEY (user_email,agent_id,request_key)
);
