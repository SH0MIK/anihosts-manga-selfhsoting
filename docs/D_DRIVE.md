# Local workspace on D

Open `D:\Anihosts-Manga\Anihosts-D.code-workspace` for the two local projects. Double-click `D:\Anihosts-Manga\Start-Dashboard.cmd` to run the dashboard after a restart. The dashboard listens only on [localhost](http://127.0.0.1:8787/).

| Purpose | Location |
|---|---|
| Active catalogue, scripts, staging and verified outputs | `D:\Anihosts-Manga\catalog-pipeline` |
| Separate historic project, outputs, tracker and local caches | `D:\Anihosts-Projects\Default-Project` |
| Tapas, BaeToon, MangaFire and other local inputs | `D:\Anihosts-Storage\Downloads` |
| Artwork and chapter storage reserved for future use | `D:\Anihosts-Storage\Posters`, `Banners`, `Chapter-Images` |
| Workspace terminal and launcher temporary files | `D:\Anihosts-Storage\Cache` |
| Pipeline logs and background dashboard logs | `D:\Anihosts-Manga\catalog-pipeline\logs` and `D:\Anihosts-Logs` |
| SQLite snapshots, script and config backups | `D:\Anihosts-Backups` |
| Migration file and hash inventories | `D:\Anihosts-Backups\Migration-2026-12-24` |

## Migration record

The 1,498 files in Default Project and 24 selected input files were copied and checked by SHA-256. Keep historic code relative to its own folder. Its original setup notes refer to the old Documents location. The current working directory for those commands is `D:\Anihosts-Projects\Default-Project`. Saved relative asset paths continue to resolve from the copied catalogue. Historical archives and online services remain unchanged.

All 11 titles from the separate catalogue matched one staging record per MAL ID. Shared MangaDex and AniList IDs showed no conflicts. These records stay in staging until they meet the verified catalogue rules. Copying project files does not publish data.

For provider refreshes place new files in the D drive inputs folder with the filenames used by the importer. Existing collector and pipeline caches remain in their D drive project folders. Run `npm.cmd run check` from the active project. Run `python -B -m unittest test_main_catalogue` from Default Project for the offline legacy tests.

The OneDrive copy is preserved and can still sync. Continuing to use an old shortcut or opening the original folder will still write there. Windows, OneDrive settings, browser download preferences, installed runtimes and global app settings were not migrated. The local backups are on the same drive as the project.
