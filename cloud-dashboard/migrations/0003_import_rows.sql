-- Raw, resumable CSV staging for the browser-driven import dashboard.
-- This does not publish catalogue records or upload media.
CREATE TABLE IF NOT EXISTS import_rows (
  id TEXT PRIMARY KEY,
  batch_id TEXT NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
  dataset TEXT NOT NULL,
  source_name TEXT,
  row_index INTEGER NOT NULL,
  row_key TEXT NOT NULL,
  payload_json TEXT NOT NULL,
  row_hash TEXT,
  created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
  UNIQUE(batch_id, row_index),
  UNIQUE(batch_id, row_key)
);

CREATE INDEX IF NOT EXISTS idx_import_rows_batch_dataset
  ON import_rows(batch_id, dataset);

CREATE INDEX IF NOT EXISTS idx_import_rows_dataset
  ON import_rows(dataset);

CREATE INDEX IF NOT EXISTS idx_import_batches_created
  ON import_batches(created_at DESC);
