import io
import json
import os
from contextlib import chdir, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from food_discovery.collectors.social_media import instagram, tiktok
from food_discovery.database.current_batch import build_current_batch, describe_batch
from food_discovery.database.import_artifacts import load_batch
from food_discovery.pipelines.extraction_pipeline import run_extraction_pipeline
from food_discovery.pipelines.mapping_pipeline import run_mapping_pipeline
from food_discovery.pipelines.processing_pipeline import process_source
from food_discovery.pipelines.resolution_pipeline import run_resolution_pipeline

INVENTORY = Path(__file__).resolve().parents[1] / "inventory"


class SocialIntegrationTests(unittest.TestCase):
    def test_three_platforms_share_resolution_without_colliding_content(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ, {"FOOD_DISCOVERY_INVENTORY_DIR": str(INVENTORY),
                                                  "CODEX_EXTRACTION_MODEL": "gpt-6.2-sol",
                                                  "CODEX_EXTRACTION_REASONING_EFFORT": "medium"}))
        source_id = "7533731959172861206"
        description = "Shawarma at Cedar Lunch Room in Ottawa"
        instagram.merge_reels([dict(id=source_id, url="https://www.instagram.com/reel/TestReel/",
                                    type="Video", caption=description)], "InstagramActor",
                              instagram.actor_input(hashtag="food"))
        tiktok.merge_videos([dict(id=source_id, webVideoUrl=f"https://www.tiktok.com/@creator/video/{source_id}",
                                  text=description)], "TikTokActor", tiktok.actor_input(hashtag="food"))
        data = dict(source="youtube", collected_at="2026-01-01T00:00:00Z", videos=[
            dict(id=source_id, snippet=dict(title="", description=description, channelTitle="creator",
                                            channelId="channel", publishedAt="2026-01-01T00:00:00Z",
                                            thumbnails={"high": {"url": "https://test.invalid/thumb"}}))
        ])
        Path("data/raw/youtube.json").write_text(json.dumps(data))
        seller = dict(name="Cedar Lunch Room", type="restaurant", address="10 Example Street", city="Ottawa",
                      food_items=["shawarma"], rating=None, rating_scale=None, price=None, currency=None,
                      dietary_attributes=[], cuisine=None)
        video = dict(source_id=source_id, sellers=[seller], events=[], unassigned_food_items=[],
                     needs_more_information=False, summary=description)
        with patch("food_discovery.pipelines.extraction_pipeline.extract_food_data",
                   return_value=({"videos": [video]}, {})) as extract:
            for source in ("youtube", "instagram", "tiktok"):
                process_source(source)
                run_extraction_pipeline(source)
                run_extraction_pipeline(source)
                run_mapping_pipeline(source)
        self.assertEqual(extract.call_count, 3)
        for call in extract.call_args_list:
            self.assertIn("gpt-6.2-sol", call.kwargs["command"])
            self.assertIn('model_reasoning_effort="medium"', call.kwargs["command"])
        result = run_resolution_pipeline()
        self.assertEqual((result["total_resolved_sellers"], result["total_seller_mentions"]), (1, 3))
        batch = load_batch(build_current_batch())
        self.assertEqual(set(batch[1]), {(source, source_id) for source in ("youtube", "instagram", "tiktok")})
        content, _, counts, _ = describe_batch(batch)
        self.assertEqual(dict(content), {"instagram": 1, "tiktok": 1, "youtube": 1})
        self.assertEqual(counts["cross_platform_sellers"], 1)
