def to_int(value):
    if value is None:
        return None

    return int(value)

def standardize_youtube(video):

    snippet = video["snippet"]
    statistics = video.get("statistics", {})
    content_details = video.get("contentDetails", {})

    video_id = video["id"]

    if isinstance(video_id, dict):
        video_id = video_id["videoId"]

    return {
        "source": "youtube",
        "source_id": video_id,
        "content_type": "video",
        "url": f"https://www.youtube.com/watch?v={video_id}",
        "title": snippet["title"],
        "description": snippet["description"],
        "author": snippet["channelTitle"],
        "author_id": snippet["channelId"],
        "published_at": snippet["publishedAt"],
        "thumbnail_url": snippet["thumbnails"]["high"]["url"],
        "tags": snippet.get("tags", []),
        "duration": content_details.get("duration"),
        "view_count": to_int(statistics.get("viewCount")),
        "like_count": to_int(statistics.get("likeCount")),
        "comment_count": to_int(statistics.get("commentCount")),
        "caption_available": content_details.get("caption")
    }