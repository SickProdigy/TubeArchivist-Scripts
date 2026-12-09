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
not Docker socket access or a media mount. Environment variables:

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
