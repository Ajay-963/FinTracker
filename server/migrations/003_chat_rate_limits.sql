-- Shared per-user request windows for serverless chat rate limiting.
CREATE TABLE chat_rate_limits (
    user_id INTEGER PRIMARY KEY REFERENCES users(user_id) ON DELETE CASCADE,
    window_started_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    request_count INTEGER NOT NULL DEFAULT 1 CHECK (request_count >= 1)
);
