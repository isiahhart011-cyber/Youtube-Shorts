"""Pull per-Short numbers from the YouTube Analytics API (v2, reports.query)."""
from __future__ import annotations

from typing import Any

#: API metric name -> our column name
METRICS = {
    "views": "views",
    "averageViewDuration": "avg_view_duration_s",
    "averageViewPercentage": "avg_view_pct",
    "likes": "likes",
    "comments": "comments",
    "subscribersGained": "subs_gained",
}
#: reports.query allows at most 200 rows when the dimension is `video`
BATCH = 200


def analytics_client(settings):
    """A youtubeAnalytics v2 client signed in with the Poster's token (needs the yt-analytics.readonly scope)."""
    from googleapiclient.discovery import build
    from shorts.stages.poster import ANALYTICS_SCOPE, authorize
    creds = authorize(settings, required=[ANALYTICS_SCOPE], stage="analyst")
    return build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)


def parse_report(response: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """{video_id: {views, avg_view_duration_s, ...}} from a reports.query response, using its columnHeaders."""
    names = [h["name"] for h in response.get("columnHeaders", [])]
    out: dict[str, dict[str, Any]] = {}
    for row in response.get("rows") or []:
        values = dict(zip(names, row))
        video_id = values.pop("video", None)
        if not video_id:
            continue
        out[video_id] = {METRICS[k]: v for k, v in values.items() if k in METRICS}
    return out


def fetch_metrics(client, video_ids: list[str], start_date: str, end_date: str) -> dict[str, dict[str, Any]]:
    """Lifetime-to-date numbers for each video between two dates (YYYY-MM-DD).

    Videos with no views yet are left out of the API's answer, so they come back as zeros.
    """
    out: dict[str, dict[str, Any]] = {}
    for b in range(0, len(video_ids), BATCH):
        batch = video_ids[b:b + BATCH]
        response = client.reports().query(
            ids="channel==MINE", startDate=start_date, endDate=end_date,
            metrics=",".join(METRICS), dimensions="video", filters="video==" + ",".join(batch),
            sort="-views", maxResults=len(batch)).execute()
        out.update(parse_report(response))
    zero = {col: 0 for col in METRICS.values()}
    return {v: {**zero, **out.get(v, {})} for v in video_ids}
