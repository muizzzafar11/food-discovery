from food_discovery.collectors import apify
from food_discovery.collectors.social_media import instagram, tiktok
from food_discovery.collectors.social_config import source_provider

from food_discovery.collectors.social_media.youtube import (
    search_youtube,
    get_video_details, merge_videos
)


def collect_youtube(queries):
    source_provider("youtube")
    videos = {}

    for query in queries:
        print(f"Searching: {query}")

        results = search_youtube(query)

        for video in results:
            video_id = video["id"]["videoId"]
            videos[video_id] = video

    print(f"Unique videos: {len(videos)}")

    details = get_video_details(list(videos.keys()))

    print(f"Retrieved details for {len(details)} videos")

    return details


def save_results(videos):
    counts = merge_videos(videos)
    print(f"Saved {counts['new']} new videos to data/raw/youtube.json")


def collect_reels(inputs=None, *, reservation=None, run_id=None):
    return collect_apify("instagram", inputs, reservation=reservation, run_id=run_id)


def collect_apify(source, inputs=None, *, reservation=None, run_id=None):
    adapter = instagram if source == "instagram" else tiktok
    omit = instagram.COMMENT_FIELDS if source == "instagram" else tiktok.OMIT
    merge = instagram.merge_reels if source == "instagram" else tiktok.merge_videos
    if reservation is None:
        reservation = apify.start_run(source, adapter.ACTOR, inputs)
    try:
        row, run_id, status, charge, records = apify.finish_run(
            reservation, source, adapter.ACTOR, run_id=run_id, omit=omit
        )
        inputs = row["input"]
        counts = merge(records, run_id, inputs)
        apify.reconcile(reservation, status=status, run_id=run_id, charge=charge,
                        results=len(records), collected=True)
    except (ValueError, OSError) as exc:
        raise ValueError(f"{exc}. Recover the existing run with --resume {reservation}") from None
    print(f"Source {source} | provider apify | Actor {adapter.ACTOR} | run {run_id} | status {status}")
    _, query, limit = adapter.query_details(inputs)
    print(f"Query {query} | requested {limit} | returned {len(records)}")
    label = "Reels" if source == "instagram" else "videos"
    print((f"Valid {label} {{valid}} | new {{new}} | existing {{existing}} | duplicate {{duplicates}} | "
           "invalid {invalid} | total stored {total}").format(**counts))
    print(f"Reserved USD {row['reserved']} | " +
          ("charge unresolved" if charge is None else f"confirmed charge USD {charge}"))
    print(f"Raw output path {adapter.RAW_PATH}")
    if source == "tiktok" and status == "SUCCEEDED":
        from food_discovery.pipelines.transcription_pipeline import auto_native
        auto_native(source, [v["source_id"] for r in records if (v := tiktok.standardize_video(r))])
    apify.display_remaining()
    return int(status != "SUCCEEDED" or bool(records and not counts["valid"]))
