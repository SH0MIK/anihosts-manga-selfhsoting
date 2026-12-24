# Main Catalogue verification

The acquisition library is `catalog-pipeline/output/catalog_master.db`. Its legacy tiers are coverage estimates. Dashboard provider tabs, raw CSVs and /api/staging are for research and repair. Only main_verified.db feeds /api/catalog/list, /api/catalog/item and the verified integration exporter. Empty results mean no reviewed work qualifies. Main results are withheld after 24 hours until refreshed.

## Local workflow

Run from the project root with Python, Node and the dependencies in catalog-pipeline/scripts/live.

1. Run `python -B catalog-pipeline/scripts/tools/verify_main.py` to scan local structure. The numeric argument limits unreviewed image probes and defaults to zero. Existing approvals are always rechecked.
2. Run `python -B catalog-pipeline/scripts/tools/main_source_checks.py` for current public safe-rated source declarations. Missing declarations, unsupported types and conflicts remain in staging.
3. Run `python -B catalog-pipeline/scripts/tools/verify_main.py 14 --retry` to probe up to 14 eligible records. Run one validator at a time. Monitor output/main_check_progress.jsonl. The finished report is output/main_validation.json. URLs are checked again before promotion. These checks require network access.
4. Review each successful candidate against independent title records, edition, volume boundaries, artwork, image legibility, content and page order. A matching count alone is insufficient. Record only confirmed results in output/catalog_reviews.json, keyed by the existing mal_ ID. Copy the reviewed fingerprint, image_check and additional_ids from the report. Set ids_checked, volumes_checked and art_and_pages_checked true only when the corresponding review passed. An independently supported AniCore ID may be recorded as anicore_id with anicore_source and the same value in additional_ids.anicore. Never derive an ID from another provider.
5. Rerun the verifier, then `python -B catalog-pipeline/scripts/pipeline/export_anihosts_bundle.py --skip-live-match`. Only output/verified_integration is the new local export. Legacy exports are historical and not cleared. No production writes.

## Filling partial series in Main

The dashboard shows published chapters and pages from the verified database. The two queue counters cover the current run. Checks can pass before publication. Duplicate content or an occupied chapter number can prevent a release from appearing.

Run these commands from the workspace root. Each worker has a separate Windows lock.

- `python -B -u catalog-pipeline/scripts/tools/refresh_main.py` refreshes public safe-rated MangaDex declarations for existing Main IDs and rechecks older staged chapter proofs. It replaces the focused metadata snapshot after the full fetch. It leaves the broader source file intact.
- `python -B -u catalog-pipeline/scripts/tools/fill_main.py` checks remaining English chapters with complete saved page lists, prioritizing titles with fewer candidates. It rebuilds Main and the local verified export in batches.
- `python -B -u catalog-pipeline/scripts/tools/collect_missing.py` resolves missing page lists from public source declarations. It checks the original title, exact chapter ID, volume, chapter number, English language, page count and returned filenames. It records successful checks in `output/main_extra_pages.jsonl`. This worker can run alongside the previous one.

When a worker reports `source refresh needed`, refresh the declarations and restart that worker. Check `output/main_backfill_status.json`, `output/missing_pages_status.json`, `output/renew_status.json` and `/api/catalog/stats`. Launching the scripts runs one pass. There is no scheduled service. Acquisition databases stay read-only. The workers store URLs and validation records on D. They do not upload or mirror image files.

Each partial chapter must have a positive source volume and a numbered chapter, its own full ordered page set, matching metadata and checked artwork. A verified fractional chapter is permitted. A gap stays visible in the numbering. A title stays `VERIFIED_PARTIAL` until independently reviewed as a complete series.

## Conservative holds for complete series

The current validator requires positive declared totals, numbered volumes, sequential chapters from 1 and a consistent language and provider. Specials, unnumbered works, fractional numbering and volume restarts remain in staging. Cover and banner thresholds are 240×340 and 640×180 with width/height of 0.45–0.85 and 1.75–5. Unknown image hosts and redirects are held. Page images must decode and be at least 240×100. Low variance, low edge detail and repeated decoded pages are held for investigation. These heuristics can reject deliberately sparse pages. The local Worker handles restricted image hosts. No missing chapters or page numbers are synthesized.
