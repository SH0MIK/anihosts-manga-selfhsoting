# Manga self-hosting plan

**Updated 24 December 2026.** This plan describes the local collector and what remains before a new title is served from permanent storage.

## Current stage

The local tracker checks 19 configured sources. Atsu, FanFox and MangaKatana are the live collectors. Thirteen other providers load from saved catalogue snapshots. Chikari, LinkManga and MangaGo are listing checks. A source can have a row without a complete release or usable page URLs.

The dashboard matches shared IDs and title names. Shared IDs plus a title agreement allow source records to link. Conflicting IDs stop automatic matching. A name-only match is shown for manual review. Art URLs from linked records are fallback candidates. Image files and dimensions are checked before a fallback can support Main.

Main is a session preview. As checked on 24 December it had 41 titles, 171 volumes, 1,437 chapters and 31,553 source page URLs. Each title must have a mapped identity, a passing portrait poster, at least one independently indexed complete volume and ordered page URLs with passing image checks. A wide banner is optional. The Main storage readback check is still pending.

The collector currently reads existing local catalogue files and stores new session rows in RAM. A stopped process loses the new rows and Main additions. The new Ubuntu VM is not part of this run.

## Target architecture

| Part | Responsibility |
|---|---|
| GitHub code repository | Version scripts, tests, schemas and operating documents. Do not use the code repository as the chapter media store. |
| Collectors | Read public provider listings and details using the configured provider logic. Keep source IDs, edition, language and original page order. |
| Matching layer | Link records by consistent IDs and title names. Hold uncertain mappings and ID conflicts for review. |
| Staging catalogue | Keep proposed titles, artwork, IDs, chapters, releases and verification evidence separate from Main. |
| Artwork source | Use valid portrait and wide image candidates. Preserve the provider and selected URL as metadata. The selected image needs a byte-level check. |
| ImgDB chapter storage | Store approved chapter image files. Record the returned permanent reference and a checksum for every ordered page. Verify the public readback before a chapter is ready. The account's quota and permanent-link behavior need confirmation. |
| D1 | Store title metadata, external mappings, volume/chapter order, chapter page references, status and upload/readback evidence. A mapping layer must match the existing API schema. |
| Existing API and R2 | Continue serving existing records and objects. Preserve existing IDs, R2 keys and reader behavior during a future integration. |
| Worker proxy | Route supported source image hosts through the configured proxy where required. The proxy does not persist images. |
| Worker host | Run a future long-running collector or uploader only after the job has a defined restart, rate-limit, logging and credential design. The VM is not currently used. |

## Chapter page flow

1. Find a title through a configured source and link it to other records only when IDs and names agree.
2. Confirm chapter number, volume, language, source release and the independent volume boundaries.
3. Read the source release's expected page count and ordered page list. Keep the entire release attached to one source.
4. Fetch each page through the permitted source route and check its image format, dimensions, content hash and sequence.
5. Upload each approved page to ImgDB through its supported partner API. Do not treat a proxy URL or source URL as a stored file.
6. Save the ImgDB returned reference, page number, checksum, chapter ID, volume, release ID and upload receipt in staging.
7. Read every stored image back through the route used by the reader. A missing or changed page keeps the chapter and volume out of the ready set.
8. Export the tested record and map it to the existing API schema. Preserve its existing R2 values. Add only verified missing fields.

If one upload or readback fails, keep the incomplete volume private and retry only the failed work with an idempotency key. Never join pages from different editions or releases.

## Artwork and mappings

- MAL is the primary external mapping. Record AniList, Kitsu, MangaDex and other provider IDs only when the title and edition agree.
- Preserve each provider's original row and ID. Store cross-source suggestions with provenance.
- Keep Manga, Manhwa and Manhua type, status, authors, genres and aliases when available.
- Require a valid portrait poster. Try linked fallback URLs when the primary image fails.
- A wide banner is optional in the current Main policy. Never use a portrait poster as a wide banner.
- Preserve old metadata and artwork values. A backfill proposes only a confirmed missing field.
- Keep One Piece, Dragon Ball, Detective Conan and JoJo titles excluded from Main.
- Rank eligible discoveries by popularity, trend and ratings where the source provides reliable signals.

## Source coverage limits

The 19 source labels describe configured adapters, snapshots and listing checks. They do not mean 19 independent crawlers are continuously discovering every chapter. Saved providers need a current snapshot. Metadata-only rows cannot supply pages. Listing-only providers do not automatically provide a full reader chapter. HTTP access denials are surfaced without bypass attempts.

## Rollout

### 1. Keep collection and Main checks observable

The dashboard shows collector state, source counts, link provenance, art candidates, release options and page URLs. Recheck any provider with no usable rows before claiming full source coverage. Keep automatic joins disabled where IDs conflict.

### 2. Prove one storage round trip

Confirm ImgDB partner terms, quota, upload request, response, stable public URL, rate limits and deletion behavior using current official documentation. Use one permitted chapter as the pilot. Verify every upload by reading it back. Do not estimate capacity from a guessed 15 TB limit.

### 3. Prove the D1/API mapping

Use an isolated database. Inspect the current D1 schema and the current API's expected page reference format. Build and test an explicit mapping from staged fields to the API fields. Check title-ID stability, chapter ordering, idempotent retries and preservation of existing R2 references.

### 4. Prepare a private promotion job

The job should accept only records with verified identity, artwork, volume order, all pages and successful storage readback. Make retries safe, keep an audit log and provide a preview report of new, updated, unchanged and conflicting records. Do not allow raw source rows to write directly to production.

### 5. Decide where it runs

Keep this decision after the storage pilot. Compare the current VM, other approved compute and a scheduled worker against required disk, RAM, network, runtime limits and operating effort. Do not place the local dataset on a host until there is an explicit data-retention and backup plan.

## Current resource boundary

- The code repository is public and should contain code/docs only.
- Current source snapshots and historic data stay in their existing ignored local paths.
- The dashboard's newly discovered rows and Main additions are in RAM until a durable staging/promotion flow is built.
- Existing Cloudflare production resources are not modified by this collector.
- ImgDB uploads, API changes and production deployment are still pending.

These are the completion gates before calling the new catalogue self-hosted: stable image storage, verified readback, durable D1 records, correct API mapping, restart-safe retries and a tested reader path.

