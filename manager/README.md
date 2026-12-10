# Channel manager

A dependency-free Python web interface for Tube Archivist 0.6.1 archives. Select a
channel, video type, and optional strict minimum duration, review matching titles
and recorded media sizes, then delete and ignore selected videos. Previews expire
after one hour. Changing filters invalidates the current selection.

Every deletion first writes and reads back a native `ta_download` entry with
`status=ignore` and `auto_start=false`, using existing archived metadata without
contacting YouTube. It then uses Tube Archivist's video DELETE API, which removes
media, subtitle files and related index records and updates playlists. Finally it
verifies video absence and the retained ignore status. Failure stops the batch.

Ignored IDs are skipped by Tube Archivist channel discovery. Removing ignored
entries, manually changing their status, or forcing downloads can undo that
protection. This is an action on selected archived IDs, not a duration/type rule
for future uploads. Shorts use Tube Archivist's classification, not a duration
heuristic.

The persistent data directory retains preview metadata and job manifests with
completed IDs. It contains no media backup: deletion is permanent. Interrupted
jobs are marked at startup; preview the remaining videos to continue. A reload
of the same browser reconnects to its saved active job. Run only one manager
instance against each archive. Avoid running concurrent Tube Archivist download
jobs for videos selected for removal.

## Configuration

Build the repository Dockerfile and mount a writable directory at `/data`, owned
by UID 1000. The container needs network access to Tube Archivist and Elasticsearch,
not Docker socket access or a live archive mount. Import helpers additionally need
explicit writable mounts for the working directories listed in `IMPORT_ROOTS`. Environment variables:

- `TA_URL`: Tube Archivist base URL, e.g. `http://tubearchivist:8000`
- `TA_TOKEN`: administrator API token
- `ES_URL`: Elasticsearch base URL
- `ELASTIC_USER`, `ELASTIC_PASSWORD`: Elasticsearch credentials (user defaults to `elastic`)
- `MANAGER_USER`, `MANAGER_PASSWORD`: web login credentials
- `DATA_DIR`: optional override for `/data`

Credentials stay server-side. Set explicit credentials; startup refuses missing
values. Keep environment files and job data private and out of version control.
The deployment currently binds to the server LAN address. Use HTTPS through an
authenticated reverse proxy if exposing it beyond the trusted LAN.

The only direct Elasticsearch mutation is the native ignore record. This is needed
to persist ignore metadata synchronously before deleting media: Tube Archivist's
`ignore-force` API schedules asynchronous YouTube extraction instead. Archive list
queries use complete `search_after` pagination. Estimated reclaimed size is the
stored media size, not a filesystem free-space measurement.

## Validation

From the repository root: `python3 -m unittest discover -s tests -v`.
Tests cover scope, strict duration, full pagination and refusing deletion when
ignore verification fails. Live acceptance should additionally check authenticated
preview, rejected unauthenticated and CSRF requests, and post-delete archive/ignore
state. Existing Bash import helpers remain independent of the manager.

## Archive dashboard

The landing page includes native Tube Archivist archive totals, active/inactive
breakdowns, video/stream/Shorts totals, channel and playlist counts, pending and
ignored queue counts, watch progress and recent download history. Statistics are
read through authenticated Tube Archivist stats APIs. A failed section reports
unavailability without preventing the other sections from loading.

Channel rankings and the searchable channel table use exact per-channel size,
duration and video counts from paginated Elasticsearch composite aggregations.
Channels without archived videos remain in the directory. Search by channel name,
filter by subscription, and sort by media size, duration, video count or name.
Click a ranked channel or directory entry to open its complete video preview;
this action does not delete anything. All metrics use archived metadata, not a
filesystem scan. Media sizes use binary units (GiB/TiB) to match Tube Archivist.
Use Refresh archive to update the dashboard; deletion jobs refresh it on completion.

### Find unexpected streams and Shorts

The channel directory opens with **Contains: Streams or Shorts**, sorted by their
combined count, highest first. Each row shows separate stream and Shorts counts
and sizes, plus their combined percentage of the channel's archived videos.
Click either type count to open a preview limited to that channel and type.

Filter for streams, Shorts, both types, neither type, or all channels. Combine
these filters with name search and subscription status. Sort ascending or descending
by individual or combined counts, individual percentages or combined percentage,
individual or combined sizes, stream or Shorts duration, total count/size/duration,
or channel name. Column headings select a sort field and reverse its direction.
Sorting and filters apply to the full channel inventory before pagination.
The matching-channel summary includes stream/Shorts counts and combined size.

The video preview also supports **Streams + Shorts** together. These controls
inspect and clean existing archived videos; they do not change channel download
preferences or create an automatic deletion rule.

## Run offline import helpers in the GUI

Open **Import helpers** from the archive navigation (`/imports`). Choose an
available folder, browse to a subdirectory or enter its relative path and click
**Open directory**. Choose naming and metadata steps, preview their changes, then
apply the reviewed plan. Progress and recently completed filenames remain visible
on the page. Reloading reconnects to an active job in the same browser.

The GUI implements the operations of the original Bash helpers in Python so it
can preview exactly what it will change. It does not execute arbitrary shell
commands. Existing scripts remain independent and unchanged.

| Original helpers | GUI operation |
| --- | --- |
| `convert-()-to-[].bash`, `move-[id]-to-end-filename.bash` | Move an 11-character ID in parentheses/brackets to trailing `[ID]`, preserving other parentheses |
| `move-find-id-to-end-filename.bash` | Convert `date - number - ID - title` to `date - number - title [ID]` |
| `create-json-alongside-each-file.bash` | Create missing metadata from an editable JSON template; preserve existing sidecars |
| `insert-id-into-json.bash` | Set `id` from trailing `[ID]` |
| `insert-title-into-json.bash` | Set `title` from the basename without trailing ID |
| `insert-date-into-json.bash` | Set `upload_date` from a valid YYYYMMDD prefix |
| `insert-channel-id-into-json.bash` | Derive `channel_id` from `uploader_url`, or use entered channel ID and uploader fields |

The template applies only to new JSON files. Selected field helpers update existing
JSON while preserving unrelated fields. Missing IDs/dates produce notices instead
of invented metadata. Recognized video extensions are MP4, MKV, MOV, AVI, WebM and
M4V (case insensitive); standalone `.info.json` files can also be updated.
Matching `.info.json` files follow video renames. Other sidecars, including subtitles
and thumbnails, remain in place. Each run is limited to one directory, not recursive.

Configure `IMPORT_ROOTS` as a JSON object of display names to container directories
and bind those directories in Compose. No filesystem outside those roots is browsable
through the helpers. Symlink directories and linked source files are rejected.
Do not mount the live archive as an import root. Use completed downloads and stop
processes writing to the selected directory before applying changes.

Previews expire after one hour. Runs recheck source identity and modification time,
refuse destination collisions and preserve original JSON plus the complete run plan
under `/data/import-backups/<job-id>/`. Media is renamed using no-overwrite link/unlink
operations on the same filesystem; media bytes are not copied or transcoded. JSON is
written through a temporary file and replaced after the backup. An error stops the
run: earlier completed files remain changed. Review the backup plan and job record
before retrying an interrupted run. Metadata backups are not media backups or an
automatic rollback. Previewing again is safe and skips already-completed metadata.
Preparation does not automatically trigger Tube Archivist's manual import task.

## Channel customizations

Video management shows current channel overrides, global defaults and effective
settings for download format, watched-video auto-delete, channel playlist indexing,
SponsorBlock and video/stream/Shorts subscription scan limits. Values are fetched
from Tube Archivist's channel and application-settings APIs whenever the selected
channel changes. Refresh settings reloads them without changing a video selection.
Responses from older channel selections are discarded if they arrive late.

Explicit zero and false overrides are retained. A scan limit of zero disables that
type's subscription discovery; an empty download-format override inherits the global
format, matching Tube Archivist. Playlist indexing defaults off when not customized
and has no corresponding global setting. If global settings cannot be read, channel
overrides still appear and inherited values are marked unavailable. Only the supported
settings are returned, not the complete application configuration.

This panel displays settings. The native-channel link opens Tube Archivist for edits;
set optional `TA_PUBLIC_URL` to its browser-accessible base URL to enable that link.
Scan limits do not delete existing videos or prevent manually requested downloads.

The customization panel starts collapsed with a compact video/stream/Shorts scan
summary. Expand it to inspect detailed overrides. Channel and type-count links
collapse the panel and scroll to the video results after the preview finishes,
rather than stopping at the management heading above the settings.
