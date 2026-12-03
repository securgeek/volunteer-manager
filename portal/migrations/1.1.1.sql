-- Release 1.1.1. Re-run on every start while in progress, so every statement must be safe to
-- run twice (a column that's already there is skipped). Each change here is also in
-- portal.sql, the schema a fresh install gets.

-- The conference dates, free text, shown in the volunteer pages' header. Pushed with the
-- rest of the branding; NULL when the organizers haven't set them.
ALTER TABLE branding ADD COLUMN conference_dates TEXT;
