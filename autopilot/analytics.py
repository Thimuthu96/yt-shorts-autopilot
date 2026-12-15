"""Category weights from the channel's own numbers (YouTube Analytics API, yt-analytics.readonly).

    category_weights(history, cfg, log) -> {category: weight} | None
        views per published Short (videos at least `settle_days` old, published in the last `window_days`) →
        mean views per category / mean views of all → clamped to [min_weight, max_weight]; a category with fewer
        than `min_videos` Shorts (or none yet) gets 1.0, so it keeps being tried. None when the numbers can't be
        read (no token scope, network, API off): topics are then picked in backlog order, as before.

topics.next_topic uses the weights as target shares of the last RECENT_N videos: the category furthest below its
share goes next (category rotation and duplicate checks still apply). Config: gus.analytics (see config.yaml).
"""
import os
from datetime import date, datetime, timedelta, timezone

from autopilot import topics

SCOPES = ["https://www.googleapis.com/auth/yt-analytics.readonly"]
DEFAULTS = {"enabled": True, "window_days": 90, "settle_days": 3, "min_videos": 2, "min_weight": 0.5,
            "max_weight": 2.0}


def settings(cfg: dict) -> dict:
    return {**DEFAULTS, **((cfg.get("gus") or {}).get("analytics") or {})}


def _client():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build
    missing = [k for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN") if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f"missing secrets: {', '.join(missing)}")
    creds = Credentials(None, refresh_token=os.environ["YT_REFRESH_TOKEN"], token_uri="https://oauth2.googleapis.com/token",
                        client_id=os.environ["YT_CLIENT_ID"], client_secret=os.environ["YT_CLIENT_SECRET"],
                        scopes=SCOPES)
    creds.refresh(Request())
    return build("youtubeAnalytics", "v2", credentials=creds, cache_discovery=False)


def video_views(ids: list[str], start: str, end: str, client=None) -> dict[str, float]:
    """{video id: views between start and end (YYYY-MM-DD)}; ids the API has no row for are left out."""
    yta = client or _client()
    out = {}
    for i in range(0, len(ids), 200):
        chunk = ids[i:i + 200]
        res = yta.reports().query(ids="channel==MINE", startDate=start, endDate=end, metrics="views",
                                  dimensions="video", filters="video==" + ",".join(chunk), maxResults=200,
                                  sort="-views").execute()
        for row in res.get("rows") or []:
            out[str(row[0])] = float(row[1])
    return out


def weights_from(views_by_cat: dict[str, list[float]], s: dict) -> dict[str, float]:
    allv = [v for vs in views_by_cat.values() for v in vs]
    mean = sum(allv) / len(allv) if allv else 0
    out = {}
    for c in topics.CATEGORIES:
        vs = views_by_cat.get(c) or []
        if mean <= 0 or len(vs) < int(s["min_videos"]):
            out[c] = 1.0
        else:
            out[c] = round(min(float(s["max_weight"]), max(float(s["min_weight"]), (sum(vs) / len(vs)) / mean)), 2)
    return out


def category_weights(history, cfg: dict, log=print, client=None, today: date | None = None) -> dict[str, float] | None:
    s = settings(cfg)
    if not s["enabled"]:
        return None
    today = today or datetime.now(timezone.utc).date()
    first = today - timedelta(days=int(s["window_days"]))
    last = today - timedelta(days=int(s["settle_days"]))
    vids = {}
    for e in history.stories():
        d, vid, cat = str(e.get("brief_date") or e.get("date") or ""), e.get("video_id"), e.get("category")
        if vid and cat and first.isoformat() <= d <= last.isoformat():
            vids[str(vid)] = cat
    if not vids:
        log("analytics: no settled Shorts yet; topics in backlog order")
        return None
    try:
        views = video_views(sorted(vids), first.isoformat(), today.isoformat(), client)
    except Exception as e:  # no yt-analytics scope on the token, API disabled, network: never fatal
        log(f"analytics: views unavailable ({str(e)[:160]}); topics in backlog order")
        return None
    by_cat: dict[str, list[float]] = {}
    for vid, cat in vids.items():
        by_cat.setdefault(cat, []).append(views.get(vid, 0.0))
    w = weights_from(by_cat, s)
    summary = ", ".join(f"{c} {w[c]:.2f} ({len(by_cat.get(c, []))})" for c in sorted(w, key=lambda c: -w[c]))
    log(f"analytics: category weights from {len(vids)} Shorts' views: {summary}")
    return w
