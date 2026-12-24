# Dashboard inventory schedule evidence

Read the optional `inventory.videos[].schedule` in an identity-verified channel_sync response. Match both channel and video ID. The [synthetic contract fixture](../tests/fixtures/sync_schedule.json) contains the two emitted shapes.

* `scheduled` requires an owned, processed, private video with an explicit future [status.publishAt](https://developers.google.com/youtube/data/reference/rest/v3/videos#status.publishAt). Both timestamps are UTC with millisecond precision. Each videos.list batch shares one checkedAt captured immediately after that response.
* `unknown` carries only checkedAt. Missing publishAt does not prove absence. Reserve private_unscheduled until positive evidence is available. Missing schedule objects from earlier publishers, stale data and elapsed targets are also unknown. Never use absence as permission to submit or retry.
* Invalid privacy data omits the video and leaves incomplete coverage. No inference about unseen videos, external queues, processing completion after the check or actual publication. Existing inventory limits, quota, scopes and storage are unchanged.
