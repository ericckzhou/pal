-- Background upkeep: memory cleanup, tasks found in ended chats, suggested project summaries.

-- When the owner last said "keep" to a memory flagged as unused; the unused clock restarts from here.
ALTER TABLE memories ADD COLUMN reviewed_at timestamptz;

-- Messages up to this timestamp have already been read for things the owner said they'd do.
-- Existing chats count as read, so upgrading doesn't send the whole history through the local model.
ALTER TABLE conversations ADD COLUMN tasks_scanned_upto timestamptz;
UPDATE conversations c SET tasks_scanned_upto = (SELECT max(created_at) FROM messages m WHERE m.conversation_id = c.id);

-- A summary the local model drafted from recent activity. It never replaces `summary` on its own.
ALTER TABLE projects ADD COLUMN summary_suggestion text CHECK (length(summary_suggestion) <= 2000);
ALTER TABLE projects ADD COLUMN summary_suggested_at timestamptz;
ALTER TABLE projects ADD COLUMN summary_dismissed_at timestamptz;
ALTER TABLE projects ADD COLUMN summary_set_at timestamptz;  -- when the owner last wrote or accepted the summary
UPDATE projects SET summary_set_at = updated_at WHERE summary <> '';
