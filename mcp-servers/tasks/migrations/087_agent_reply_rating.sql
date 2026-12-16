-- The reply itself and its question remain in the owner's saved transcript.
CREATE TABLE IF NOT EXISTS tasks.agent_reply_rating (
    user_email TEXT NOT NULL,
    chat_id TEXT NOT NULL REFERENCES tasks.agent_chats(id) ON DELETE CASCADE,
    reply_id TEXT NOT NULL,
    agent_id TEXT NOT NULL,
    rating TEXT NOT NULL CHECK (rating IN ('helpful', 'unhelpful')),
    PRIMARY KEY (user_email, chat_id, reply_id, agent_id)
);
