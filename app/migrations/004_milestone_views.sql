-- Milestones reached by a play up to the highest of these are no longer shown on Home.
CREATE TABLE milestone_views (
    through_play_id bigint PRIMARY KEY,
    opened_at       timestamptz NOT NULL DEFAULT now()
);
-- Everything counted before this feature existed is history, not news.
INSERT INTO milestone_views (through_play_id)
SELECT max(play_id) FROM plays HAVING max(play_id) IS NOT NULL;
