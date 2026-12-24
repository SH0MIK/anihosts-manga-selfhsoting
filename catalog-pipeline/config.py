"""
Central path configuration for the unified manga catalog pipeline.
All paths resolve relative to this folder (D:/Anihosts-Manga/catalog-pipeline/),
so the entire setup stays portable in one place.
"""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
# Shared input folder on the same drive as the workspace, outside personal folders.
LOCAL_ROOT = BASE_DIR.parents[1]
STORAGE_DIR = LOCAL_ROOT / "Anihosts-Storage"
INPUT_DIR = STORAGE_DIR / "Downloads"

SCRIPTS_DIR = BASE_DIR / "scripts"
EXTRACTORS_DIR = SCRIPTS_DIR / "extractors"
BACKFILL_DIR = SCRIPTS_DIR / "backfill"
PIPELINE_DIR = SCRIPTS_DIR / "pipeline"
DASHBOARD_DIR = SCRIPTS_DIR / "dashboard"
PROXY_DIR = SCRIPTS_DIR / "proxy"
TOOLS_DIR = SCRIPTS_DIR / "tools"

DATA_DIR = BASE_DIR / "data"
DRIVE_SOURCES_DIR = DATA_DIR / "drive_sources"
SNAP_DIR = DATA_DIR / "_snapshots"

OUTPUT_DIR = BASE_DIR / "output"
CATALOG_DB = OUTPUT_DIR / "catalog_master.db"
INTEGRATION_DIR = OUTPUT_DIR / "anihosts_integration"
STATUS_FILE = OUTPUT_DIR / "_live_sync_status.json"

LOGS_DIR = BASE_DIR / "logs"

# Source SQLite databases (9-source pipeline)
KUROIRU_DB = DATA_DIR / "kuroiru_master.db"
MANGADOT_DB = DATA_DIR / "mangadot.db"
MANGADOT_CH_DB = DATA_DIR / "mangadot_chapters.db"
ANIWORKS_DB = DATA_DIR / "aniworks.db"
WEBTOONS_DB = DATA_DIR / "webtoons.db"
ATSU_DB = DATA_DIR / "atsu.db"
ANIMEPLANET_DB = DATA_DIR / "animeplanet.db"
MD_IMG_PATCH_DB = DATA_DIR / "mangadex_images_patch.db"
MD_CH_PATCH_DB = DATA_DIR / "mangadex_chapters_patch.db"

# Static reference source dumps
KITSU_JSON = DRIVE_SOURCES_DIR / "kitsu.json"
COMICK_JSONL = DRIVE_SOURCES_DIR / "comick.jsonl"
MANGABAKA_CSV = DRIVE_SOURCES_DIR / "mangabaka.csv"
