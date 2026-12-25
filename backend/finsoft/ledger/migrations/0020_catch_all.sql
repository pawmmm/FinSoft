-- A catch-all category (e.g. Misc): where spending lands when nobody chose a category. Filing a charge there is not
-- the owner's choice, so a submitted order's items re-file it without asking (purchases/matching.py).
ALTER TABLE accounts ADD COLUMN catch_all INTEGER NOT NULL DEFAULT 0;
