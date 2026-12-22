-- Schema version 7: processing time of an upload. `created_at` is when the file was queued,
-- `started_at` when the worker began processing it, `finished_at` when it ended (any status).
ALTER TABLE uploads ADD COLUMN started_at TIMESTAMP;
