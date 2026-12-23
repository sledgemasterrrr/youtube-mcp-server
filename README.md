# Private YouTube MCP publisher

Run one isolated service per YouTube channel. Each has its own finished media, private state, Google grant, MCP bearer and daily budgets. The [Compose example](compose.yaml) defines three profiles, defaults to offline mode and exposes no host ports. This fork handles YouTube only.

Start with the [Unraid guide](deploy/UNRAID.md), [security model](SECURITY.md) and [breaking changes](CHANGELOG.md). Use a fresh state directory. Do not reuse upstream tokens, configuration or publishing commands.

## Test without Google

On Linux x86-64 with Python 3.12 and [uv](https://docs.astral.sh/uv/), run these commands from a clean checkout.

```sh
uv sync --locked --extra provision
. .venv/bin/activate
ruff check src tests
ruff format --check src tests
mypy
pytest -q
python tests/smoke.py
uv audit --locked
sh deploy/secrets-check.sh
```

Unit tests use disposable files and fake HTTP clients. The smoke script exercises the installed command for three temporary profiles over Streamable HTTP and stdio with an outbound connection guard. [CI](.github/workflows/checks.yml) also runs the container with networking disabled. A successful dry run verifies local behavior only. Verify consent, eligibility, processing and actual visibility separately.

| MCP tool | Available in | Effect |
| --- | --- | --- |
| `profile_status`, `dry_run_schedule` | All modes | Inspect budgets or validate and normalize a future time locally |
| `seo_package` | All modes | Draft and score packaging from supplied text |
| `verify_channel`, `video_status` | Read, stage, schedule | Verify the Google channel or inspect an owned video |
| `seo_research` | Read, stage, schedule | Retrieve public evidence and optional channel history |
| `channel_analytics` | Connected with Analytics enabled | Read traffic, search phrases, top videos and optional retention |
| `preview_upload`, `job_status` | Stage, schedule | Save or inspect a local plan |
| `preview_schedule` | Schedule | Read back an eligible staged video and save a separate release plan |
| `execute_approved` | Stage, schedule | Attempt one exact operation approved by a local human |

## Answer “What’s a good title for this?”

Gather the actual facts, intended viewer and optionally a short transcript excerpt. Call `seo_research` with a topic, two-letter region and numeric YouTube category ID.

```json
{"query":"rail bridges","region":"US","category_id":"27","days":28}
```

Cite the results with links, titles, channel names, dates and raw view counts. Separate the five most relevant recent topic results from the five newest category results. Region limits where a video is viewable. Category results can cover unrelated topics. Public counts are cumulative and sometimes hidden. Compare the owner's top videos by observed views and watch minutes within the requested window. The related subset shares at least one title word of three or more characters with the query. Describe patterns as hypotheses. Include actual YouTube search terms where available. State when history is unavailable. Empty data, disabled access, errors and reporting delays can all cause gaps. For retention, pass one owned `retention_video_id`.

Call `seo_package` separately using creator-supplied facts. Keep YouTube API data out of the rubric. The phrase, detail and extra tags must appear in the brief or transcript excerpt. Use a factual summary suitable for the draft description.

```json
{
  "phrase": "Rail bridges",
  "detail": "Steel spans",
  "audience": "modelers",
  "facts": "Rail bridges carry freight across rivers. Steel spans transfer the load to piers. This scale model shows how the parts fit together.",
  "extra_tags": ["scale model", "freight"],
  "candidates": ["How steel spans support rail bridges"]
}
```

Present the recommended title, its rationale and score, two to four alternatives, description, tags and hashtags. The 100-point editorial checklist measures term overlap with the brief (25), topic placement (15), concrete detail (15), readability (15), explicit audience (10), restrained wording (10) and phrase coverage without repetition (10). It cannot establish factual truth, demand, ranking, click-through rate or predicted views. Review all claims. Refine the draft and rescore it if useful. No paid model, scraping, autocomplete service or stored research statistics are used. Neither SEO tool authorizes a write.

[Search API](https://developers.google.com/youtube/data/reference/rest/v3/search/list) · [Channel reports](https://developers.google.com/youtube/analytics/channel_reports) · [Search terms](https://developers.google.com/youtube/analytics/dimensions#insightTrafficSourceDetail) · [Policy guide](https://developers.google.com/youtube/terms/developer-policies-guide)

## Approve a private upload, then schedule it

1. Verify the channel with `verify_channel`. Inspect the finished video. Place it in the correct staging directory. Use flat ASCII filenames beginning with a letter or digit and containing letters, digits, underscores, spaces or hyphens before the lowercase suffix. Accepted formats are MP4 up to 256 GiB and optional JPEG (.jpg) or PNG up to 2 MiB. Files receive basic signature checks. Validate encoding before staging.
2. Call `preview_upload`. Supply a factual audience decision and realistic altered or synthetic media disclosure for each video. These fictional values illustrate the input shape.

```json
{
  "file":"Bridge cut.mp4",
  "thumbnail":"Bridge cover.jpg",
  "title":"How steel spans support rail bridges",
  "description":"A scale model shows how a steel span transfers weight to piers.",
  "tags":["rail bridges","steel spans"],
  "category_id":"27",
  "made_for_kids":false,
  "synthetic_media":false
}
```

3. Review the entire immutable plan, channel and hashes in a trusted terminal. For Compose, use the appropriate service and full job ID. Never give the assistant terminal or Docker access to approve its own work.

```sh
docker compose exec profile-a youtube-studio-mcp approve --job "$JOB_ID"
```

4. Type the displayed confirmation. Within 15 minutes call `execute_approved` with only `{"job_id":"<full approved ID>"}`. The server uploads privately with subscriber notifications disabled. It verifies the returned owner, disclosure and audience status and optionally applies the thumbnail after checking ownership. Inspect the result in Studio. Wait for processing.
5. For a release, validate the time with `dry_run_schedule`. Call `preview_schedule` with the `stage_job_id` and `publish_at`. Use RFC 3339 seconds with an explicit offset or Z and more than five minutes of lead time. Check daylight saving time and the returned UTC instant. Only a processed, private upload staged here with unchanged metadata is eligible. Confirm in Studio it was never previously public.
6. Approve the **new** job ID separately. Call `execute_approved` for that ID. The service rechecks ownership, metadata, status, ETag and time. It updates the status part only and reads back the schedule before reporting success. YouTube controls the release. Check Studio for restrictions and actual visibility. Use Studio for editing, cancellations or exceptions.

If a request times out, inspect `job_status` and `video_status`. A state of `check_studio` means a write could be in progress or may already have succeeded. Never reset the ledger or retry with a renamed copy. See [recovery](deploy/UNRAID.md#recovery-and-updates).

[Upload protocol](https://developers.google.com/youtube/data/guides/using_resumable_upload_protocol) · [Video publishing rules](https://developers.google.com/youtube/data/reference/rest/v3/videos) · [Status updates](https://developers.google.com/youtube/data/reference/rest/v3/videos/update)
