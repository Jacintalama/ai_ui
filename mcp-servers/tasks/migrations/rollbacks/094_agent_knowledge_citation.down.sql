ALTER TABLE tasks.agent_knowledge_passage
    DROP COLUMN IF EXISTS page_end,
    DROP COLUMN IF EXISTS page_start,
    DROP COLUMN IF EXISTS excerpt_start,
    DROP COLUMN IF EXISTS page;
ALTER TABLE tasks.agent_knowledge_source DROP COLUMN IF EXISTS pdf;
