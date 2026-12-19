import copy
import json
import os
from contextlib import chdir, redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from food_discovery.cli import main
from food_discovery.database.freshness import mapping_state
from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.discovery.review_duplicates import inspect_reviews
from food_discovery.enrichment.associations import active_providers, projection, result
from food_discovery.extraction.comparison import difference
from food_discovery.extraction.observations import attribute_evidence, locate_excerpt, normalized_rating, per_unit_price
from food_discovery.mapping.inventory_mapper import map_food
from food_discovery.pipelines.extraction_pipeline import run_extraction_pipeline
from food_discovery.pipelines.transcription_pipeline import auto_native, transcribe
from food_discovery.resolution.seller_candidates import candidates, handle_evidence
from food_discovery.validation.extraction_validator import RecordValidationError, validate_video

ROOT = Path(__file__).resolve().parents[1]


def dish(name="Confetti cookie"):
    quote = [dict(source="transcript",excerpt="cookie is delicious")]
    return dict(name=name,description=None,quantity="4",unit="cookies",quantity_basis="explicit",
                uncertainty=None,evidence=quote, ratings=[
                    dict(score=8.5,scale=10,reviewer="guest",label="Reviewer 1",evidence=[]),
                    dict(score=7.8,scale=10,reviewer="unidentified",label="Reviewer 2",evidence=[])],
                prices=[dict(amount="30.00",kind="bundle",context="advertised",currency=None,
                             quantity="4",unit="cookies",evidence=[])],
                claims=[dict(kind="nutrition",statement="17 g protein per cookie",evidence=[])])


def record():
    return dict(source_id="a",schema_version=2,sellers=[],unassigned_food_items=[dish()],events=[],
                needs_more_information=False,summary="Two reviewers.")


def save(path, doc):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(doc))


class ObservationTests(unittest.TestCase):
    def test_evidence_location(self):
        segments = [dict(text="the cookie",start_seconds=1,end_seconds=2),
                    dict(text="is delicious",start_seconds=2,end_seconds=4)]
        self.assertEqual(locate_excerpt("the cookie",segments), dict(start_seconds=1,end_seconds=2))
        self.assertEqual(locate_excerpt("cookie is delicious",segments), dict(start_seconds=1,end_seconds=4))
        self.assertEqual(locate_excerpt("the cookie",segments*2), {})
        self.assertEqual(locate_excerpt("delicious",[]), {})
        self.assertEqual(locate_excerpt("cookie",[dict(text="cookie",start_seconds=4,end_seconds=1)]), {})
        video = record()
        validate_video(video)
        fake = copy.deepcopy(video)
        fake["unassigned_food_items"][0]["evidence"][0]["start_seconds"] = 1000
        with self.assertRaises(RecordValidationError):
            validate_video(fake)
        with self.assertRaisesRegex(ValueError,"absent"):
            attribute_evidence(video,{}, {})
        claim = video["unassigned_food_items"][0]["evidence"][0]
        claim["source"] = "caption"
        attribute_evidence(video,dict(description="My cookie is delicious."),{})
        self.assertNotIn("start_seconds",claim)

    def test_recovered_dish_rating_keeps_reviewers_and_preserves_previous_scores(self):
        from food_discovery.validation.extraction_validator import validate_extraction
        video = record()
        video["unassigned_food_items"][0]["ratings"][1]["score"] = 99
        values = [dict(source_id="a")]
        good, failures, recovered = validate_extraction(values,dict(videos=[video]),"tiktok",previous={})
        self.assertFalse(failures)
        self.assertEqual(len(good[0]["unassigned_food_items"][0]["ratings"]),1)
        self.assertEqual(recovered["a"]["rating_issues"][0]["field"],"food.rating")
        good, failures, _ = validate_extraction(values,dict(videos=[video]),"tiktok",previous={"a":record()})
        self.assertFalse(good)
        self.assertIn("previous rating",failures["a"]["reason"])

    def test_decimal_scales_and_observation_scopes(self):
        v = record()
        food = v["unassigned_food_items"][0]
        food["ratings"].append(dict(score=4.8,scale=None,reviewer="public_aggregate",label=None,evidence=[]))
        validate_video(v)
        self.assertIsNone(normalized_rating(4.8,None))
        self.assertEqual(str(normalized_rating(8.5,10)), "0.85")
        self.assertEqual(str(per_unit_price(food["prices"][0])), "7.50")
        for kind,amount in [("sale","9.99"),("regular","13.99"),("discount_amount","4.00"),("item","0")]:
            food["prices"].append(dict(food["prices"][0],kind=kind,amount=amount,quantity=None))
        validate_video(v)
        food["prices"][-1]["amount"] = "-1"
        with self.assertRaises(RecordValidationError):
            validate_video(v)

    def test_aliases_disjoint_variants_and_comparison(self):
        inv = load_inventories()["master_food_inventory.json"]
        for name, expected in [("Charcoal chicken shawarma","chicken_shawarma"), ("mixed beef and chicken shawarma plate","mixed_shawarma_plate"),
                               ("S’mores brownies","brownie"),("protein chocolate chip cookies","chocolate_chip_cookie"),
                               ("pistachio tiramisù","tiramisu"),("cannolis","cannoli"),
                               ("Nutella Biscoff hot chocolate","hot_chocolate"),("jalapeño cheddar grilled cheese","grilled_cheese"),
                               ("cookiesheet",None),("brownie recipe book",None)]:
            with self.subTest(name=name):
                self.assertEqual(map_food(dish(name),inv)["food_id"],expected)
        before,after=record(),record()
        after["unassigned_food_items"][0]["ratings"].pop()
        after["unassigned_food_items"].append(dish("Sandwich"))
        self.assertEqual([r["status"] for r in difference(before,after)],["modified","added"])

    def test_projection_and_handles(self):
        results = {p: result(p) for p in ("google_places","geoapify","foursquare")}
        results["google_places"] = result("google_places","matched","g",confidence="high")
        results["geoapify"] = result("geoapify","ambiguous",candidate_ids=["a","b"])
        with patch.dict(os.environ,GEOAPIFY_ENABLED="false",FOURSQUARE_ENABLED="false"):
            self.assertEqual(projection(results,active_providers())["external_id"],"g")
        handle = handle_evidence(dict(name="@shawarma.almouna"), "instagram")
        self.assertEqual(handle[0]["platform"],"instagram")
        a=dict(name="@shawarma.almouna",seller_id="a",location_id="ottawa",reported_handles=handle)
        self.assertEqual(len(candidates([a,dict(a,name="Shawarma AL MOUNA",seller_id="b",reported_handles=[])])),1)


class OfflineTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        self.enterContext(patch.dict(os.environ, FOOD_DISCOVERY_INVENTORY_DIR=str(ROOT/"inventory")))
        self.out = self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch("httpx.request", side_effect=AssertionError("provider call")))
        self.enterContext(patch("psycopg.connect", side_effect=AssertionError("DB call")))

    def test_snapshot_upgrade_and_staleness(self):
        v = record()
        legacy = dict(v,unassigned_food_items=["cookie"])
        del legacy["schema_version"]
        save(Path("data/extracted/tiktok.json"), dict(source="tiktok",videos=[legacy]))
        save(Path("data/processed/tiktok.json"),dict(source="tiktok",videos=[dict(source_id="a",title=None,description=None,
                                                                                relevance=dict(status="relevant"))]))
        save(Path("data/transcripts/tiktok.json"),dict(source="tiktok",videos=[dict(source_id="a",transcript="cookie is delicious",
                                                                                  method="native_subtitles")]))
        with patch("food_discovery.pipelines.extraction_pipeline.extract_food_data",return_value=({"videos":[v]},{})) as model:
            run_extraction_pipeline("tiktok",dry_run=True,upgrade_schema=True)
            model.assert_not_called()
            self.assertFalse(Path("data/baselines").exists())
            run_extraction_pipeline("tiktok",upgrade_schema=True)
            run_extraction_pipeline("tiktok",upgrade_schema=True)
            self.assertEqual(model.call_count,1)
        for path in ("data/baselines/extraction/tiktok.json","data/baselines/extraction/v1/tiktok.json"):
            self.assertEqual(json.loads(Path(path).read_text())["videos"],[legacy])
        main(["map","--source","tiktok"])
        path = Path("data/extracted/tiktok.json")
        mapped = Path("data/mapped/tiktok.json")
        self.assertEqual(mapping_state(path,mapped),"current")
        save(path,dict(videos=[legacy]))
        self.assertEqual(mapping_state(path,mapped),"stale")

    def test_manual_review_decisions_and_conflicts(self):
        from food_discovery.discovery.review_duplicates import manual_groups
        folder = Path("inventory")
        pairs = [dict(source="instagram",source_id="one"),dict(source="tiktok",source_id="two")]
        group = dict(id="review-1",members=pairs,evidence="Compared the full clips")
        for ref in pairs:
            save(Path("data/processed") / (ref["source"]+".json"),dict(videos=[dict(source_id=ref["source_id"])]))
        with patch("food_discovery.discovery.review_duplicates.inventory_directory",return_value=folder):
            save(folder/"review_groups.json",[group])
            self.assertEqual(inspect_reviews()["pairs"][0]["status"],"confirmed")
            save(folder/"independent_reviews.json",[group])
            with self.assertRaisesRegex(ValueError,"contradictory"):
                inspect_reviews()
            save(folder/"review_groups.json",[])
            self.assertEqual(inspect_reviews()["pairs"][0]["status"],"independent")
            save(folder/"review_groups.json",[group,group])
            with self.assertRaisesRegex(ValueError,"contradictory"):
                manual_groups()

    def test_local_whisper_and_incremental_selection(self):
        save(Path("data/raw/tiktok.json"),dict(source="tiktok",videos=[dict(source_id="a")]))
        media = Path("data/media/tiktok/a.wav")
        media.parent.mkdir(parents=True)
        media.write_bytes(b"synthetic placeholder")
        config = dict(enabled=True,model="fixture",model_available=True,whisper_cli=True,ffmpeg=True)
        def command(argv, **kwargs):
            if argv[0]=="ffmpeg":
                Path(argv[-1]).touch()
            else:
                save(Path(argv[-1]+".json"),dict(result=dict(language="fr"),
                      transcription=[dict(text="bonjour",offsets={"from":100,"to":1200})]))
            from subprocess import CompletedProcess
            return CompletedProcess(argv,0)
        with patch("food_discovery.preprocessing.local_whisper.settings",return_value=config), patch("subprocess.run",side_effect=command) as run:
            self.assertEqual(transcribe("tiktok",method="auto"),0)
            self.assertEqual(run.call_count,2)
            self.assertEqual(transcribe("tiktok",method="auto"),0)
            self.assertEqual(run.call_count,2)
            path=Path("data/transcripts/tiktok.json")
            original=path.read_bytes()
            self.assertEqual(json.loads(original)["videos"][0]["segments"][0]["end_seconds"],1.2)
            config["whisper_cli"]=False
            self.assertEqual(transcribe("tiktok",method="whisper",force=True),1)
            self.assertEqual(path.read_bytes(),original)
            media.unlink()
            transcribe("tiktok",method="whisper",force=True)
            self.assertIn("pending_local_media",self.out.getvalue())
        with patch.dict(os.environ,AUTO_NATIVE_SUBTITLES="true"),patch("food_discovery.pipelines.transcription_pipeline.transcribe",side_effect=ValueError("expired")) as native:
            auto_native("tiktok",["a"])
            native.assert_called_once_with("tiktok",source_ids=["a"])

    def test_plans_duplicate_review_and_missing_data(self):
        from food_discovery.pipelines.quality import quality
        self.assertIsNone(quality("tiktok")["sources"]["tiktok"]["collection"])
        for s in ("instagram","tiktok"):
            save(Path(f"data/processed/{s}.json"),dict(videos=[dict(source_id=s,description=" ".join(["fresh cookie review"]*5))]))
            save(Path(f"data/extracted/{s}.json"),dict(videos=[dict(source_id=s,sellers=[dict(name="Bakery")])]))
        reviews=inspect_reviews()
        self.assertEqual(reviews["pairs"][0]["status"],"potential")
        self.assertEqual(reviews["confirmed_groups"],0)
        self.assertEqual(main(["run","--source","tiktok","--dry-run"]),0)
        self.assertIn("requires --collect",self.out.getvalue())
        self.assertFalse(Path("data/batches").exists())
