-- The verdict of a review (spec 2026-11-28-analysis-in-the-browser §7); NULL for reviews made
-- before it, and for an answer without a valid one.
ALTER TABLE reviews ADD COLUMN verdict_efficient INTEGER CHECK (verdict_efficient IN (0, 1));
ALTER TABLE reviews ADD COLUMN verdict_summary TEXT;
