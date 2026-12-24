# Standalone script review copies

These files are copies of standalone tools from the workspace. The active local dashboard uses the code under `catalog-pipeline/scripts/dashboard/` and `catalog-pipeline/scripts/tools/`.

- `fanfox_mangakatana.py` collects from Atsu, FanFox and MangaKatana and writes separate JSON/CSV output. Its short-lived source page URLs are not permanent storage.
- `atsu-console-live.js` runs in an Atsu browser tab and exports title, chapter and page URL data.
- `manga_pipeline.py` is an experimental uploader that can send files to ImgDB and write to a configured D1. Its example schema, cross-account route and image-readback flow have not been verified against the current production API. Keep it for code review. Do not run it with production credentials.

No credentials are included in these copies. Supply of environment variables is not approval to write to a production database or storage account.

