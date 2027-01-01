-- Recorded outcome of a forecasting question (Superforecasting).
-- 'unresolved' until the user says what actually happened; 'yes' or 'no'
-- afterwards.  Scored in Python (methods/phases/_forecast_helpers.py), which
-- also owns the allowed values -- ALTER TABLE ADD COLUMN takes no CHECK here,
-- matching 017's fidelity column.
ALTER TABLE discussions ADD COLUMN outcome TEXT NOT NULL DEFAULT 'unresolved';
