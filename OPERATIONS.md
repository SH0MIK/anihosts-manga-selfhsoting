# Node.js archive operator guide

19 December 2026 · Windows local workspace · offline preview, not a production deployment.

Use the installed Node.js 26 runtime. No npm install or PowerShell policy change needed.

```powershell
Set-Location 'D:\Anihosts-Manga'
npm.cmd run check
npm.cmd start
npm.cmd run audit
npm.cmd run plan
npm.cmd run dashboard
```

Start checks manifest counts and combined size only. The audit hashes all original files and checks each combined record against the index, including position, byte length, file, source, row and key. It assumes UTF-8 LF with a final newline. It does not regenerate JSON from CSV, validate embedded URLs, or establish the authenticity of a supplied manifest. Do not edit the archive or change its line endings. A failure means stop and verify the private original, not regenerate over it.

Plan builds a disposable in-memory review queue. No work is assigned to remote machines. The preview binds only to loopback at http://127.0.0.1:3781/ until Ctrl+C. Search by primary display name or key. Counts are groups, not distinct works. The archive flags and URL checks are preliminary filters, not publication evidence. No image fetches or live reader routes are enabled.

`npm.cmd run compare` makes read-only GETs to the existing public catalog, validates pagination, and compares external IDs in memory. Run only when online. On 403 or 429 stop and check provider instructions. Never assume an ID match alone is sufficient to publish. A match count is not an audit of production D1.

## Remote boundary

The SQLite registry is a single-coordinator library, not replicated storage. Never point four independent workers at four SQLite files and treat those as a shared lease. A coordinator must verify machine assignment, account exclusivity, disk and fresh projected spend before acquiring or renewing any lease. Budget values use integer microdollars and timestamps use milliseconds. No billing integration, forced suspend or guaranteed cost cap exists. Expired chapter work stays blocked for manual reconciliation. Do not mark a title done until independently checking its completion receipt and published reader.

The chapter inspector expects the exact approved JSON serialization and its SHA-256 digest, page hashes calculated independently from local and remote bytes, and explicit inflight state. It does not translate or mutate the existing Python checkpoint. Preserve all historical IDs and the active title. Never run a second uploader. Before connecting production, inventory each account without waking idle VMs, back up the current D1, Worker and VM state privately, test an isolated restore, verify the live schema, permissions, artwork and image readback, and confirm the sole writer. Follow the original handoff for rollback and access controls.