import json
import os
from concurrent.futures import ThreadPoolExecutor
from contextlib import chdir, redirect_stdout
from decimal import Decimal
from io import StringIO
from pathlib import Path
from shutil import copytree
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest
from unittest.mock import patch
from uuid import uuid4

import httpx
import psycopg
from psycopg import sql

from food_discovery.cli import main
from food_discovery.database.current_batch import build_current_batch, describe_batch
from food_discovery.database.import_artifacts import InvalidBatch, load_batch
from food_discovery.database.importer import google_outcome, import_batch
from food_discovery.resolution.seller_resolver import resolve_sellers

ROOT = Path(__file__).resolve().parents[1]
TEST_DSN = os.getenv("TEST_DATABASE_URL")


def make_current_artifacts(data, platforms=("instagram", "youtube")):
    """Copy Phase 12 evidence into the current pipeline's source-scoped formats."""
    fixture = ROOT / "tests/fixtures/database"
    metadata = json.loads((fixture / "processed.json").read_text())["videos"][0]
    mentions = []
    for platform in platforms:
        mapped = json.loads((fixture / "mapped.json").read_text())["videos"][0]
        if platform == "instagram":
            mapped["unassigned_food_items"].append("Unmapped seasonal dish")
            mapped["mapped_unassigned_food_items"].append(
                {"raw_name": "Unmapped seasonal dish", "food_id": None, "category_id": None}
            )
        for kind, video in (
            ("processed", dict(metadata, source=platform, title=None, published_at=None)),
            ("mapped", mapped),
        ):
            path = data / kind / f"{platform}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(source=platform, videos=[video])))
        mentions.extend(
            dict(source=platform, source_id=mapped["source_id"], seller_index=position, seller=seller)
            for position, seller in enumerate(mapped["sellers"])
        )
    sellers, unresolved = resolve_sellers(mentions)
    resolved = dict(sources=sorted(platforms), resolved_at="2026-10-04T12:00:00+00:00",
                    sellers=sellers, unresolved_sellers=unresolved)
    old = json.loads((fixture / "enriched.json").read_text())
    lookups = {seller["seller_id"]: seller["provider_results"] for seller in old["sellers"]}
    enriched = dict(resolved, sellers=[dict(seller, provider_results=lookups[seller["seller_id"]])
                                      for seller in sellers])
    for kind, rows in (("resolved", resolved), ("enriched", enriched)):
        path = data / kind / "sellers.json"
        path.parent.mkdir()
        path.write_text(json.dumps(rows))


class CurrentBatchTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(chdir(self.enterContext(TemporaryDirectory())))
        make_current_artifacts(Path("data"))

    def test_current_builder_and_preview_are_offline(self):
        output = self.enterContext(redirect_stdout(StringIO()))
        with patch("psycopg.connect", side_effect=AssertionError("database connection")):
            self.assertEqual(main(["build-batch"]), 0)
            path = Path("data/batches/current.json")
            manifest = json.loads(path.read_text())
            self.assertEqual(manifest["processed"], ["../processed/instagram.json", "../processed/youtube.json"])
            self.assertEqual(manifest["resolved"], "../resolved/sellers.json")
            self.assertEqual(manifest["enriched"], "../enriched/sellers.json")
            self.assertEqual(main(["import-db", "--input", str(path), "--dry-run"]), 0)
        self.assertIn("instagram: 1 content records, 1 creators", output.getvalue())
        self.assertIn("explicitly unresolved: 2", output.getvalue())
        self.assertIn("cross-platform groups: 2", output.getvalue())

    def test_missing_processed_artifact_preserves_previous_manifest(self):
        path = build_current_batch()
        before = path.read_bytes()
        (Path("data/processed/instagram.json")).unlink()
        with self.assertRaisesRegex(InvalidBatch, "Cannot read processed JSON"):
            build_current_batch()
        self.assertEqual(path.read_bytes(), before)

    def test_stale_enrichment_or_incomplete_resolution_is_rejected(self):
        path = build_current_batch()
        enriched = Path("data/enriched/sellers.json")
        payload = json.loads(enriched.read_text())
        payload["sellers"][0]["name"] = "Stale enrichment"
        enriched.write_text(json.dumps(payload))
        with self.assertRaisesRegex(InvalidBatch, "Enrichment does not match"):
            load_batch(path)
        enriched.unlink()
        resolved = Path("data/resolved/sellers.json")
        payload = json.loads(resolved.read_text())
        payload["unresolved_sellers"].pop()
        resolved.write_text(json.dumps(payload))
        with self.assertRaisesRegex(InvalidBatch, "missing outcomes"):
            build_current_batch()

    def test_resolution_without_optional_enrichment(self):
        Path("data/enriched/sellers.json").unlink()
        path = build_current_batch()
        self.assertNotIn("enriched", json.loads(path.read_text()))
        counts = describe_batch(load_batch(path))
        self.assertEqual(counts[2]["resolved_sellers"], 2)
        self.assertFalse(counts[3])

    def test_bad_optional_field_is_reported_before_import(self):
        path = build_current_batch()
        processed = Path("data/processed/instagram.json")
        data = json.loads(processed.read_text())
        data["videos"][0]["published_at"] = "2026-12-14T19:00:00"
        processed.write_text(json.dumps(data))
        with self.assertRaisesRegex(InvalidBatch, "Batch input changed"):
            load_batch(path)
        with self.assertRaisesRegex(InvalidBatch, "instagram content failed validation"):
            build_current_batch()


class ProviderInputTests(unittest.TestCase):
    def test_google_namespace_and_legacy_shape(self):
        google = dict(provider="google_places", status="probable_match", external_id="google-id",
                      candidate_ids=[], checked_at="2026-10-04T12:00:00+00:00", raw_response="never copy")
        self.assertEqual(google_outcome({"enrichment": google})[1]["external_id"], "google-id")
        self.assertNotIn("raw_response", google_outcome({"enrichment": google})[1])
        self.assertIsNone(google_outcome({"enrichment": dict(google, provider="foursquare")}))
        self.assertIsNone(google_outcome({"enrichment": dict(google, status="ambiguous")}))
        self.assertIsNone(google_outcome({"enrichment": google, "provider_results": {}}))
        provider = dict(google, status="ambiguous", external_id=None, candidate_ids=["a", "a", "b"])
        outcome = google_outcome({"enrichment": google, "provider_results": {"google_places": provider}})[1]
        self.assertEqual((outcome["outcome"], outcome["candidate_ids"]), ("ambiguous", ["a", "b"]))


@unittest.skipUnless(TEST_DSN, "set TEST_DATABASE_URL to a disposable PostgreSQL database")
class DatabaseImportTests(unittest.TestCase):
    def setUp(self):
        self.files = Path(self.enterContext(TemporaryDirectory())) / "fixture"
        copytree(ROOT / "tests/fixtures/database", self.files)
        schema = "phase12_" + uuid4().hex
        admin = self.enterContext(psycopg.connect(TEST_DSN, autocommit=True))
        admin.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        self.addCleanup(self.drop_schema, schema)
        self.dsn = psycopg.conninfo.make_conninfo(TEST_DSN, options=f"-c search_path={schema}")
        self.db = self.enterContext(psycopg.connect(self.dsn, autocommit=True))
        self.db.execute((ROOT / "migrations/001_food_discovery.sql").read_text())
        self.enterContext(patch.dict(os.environ, DATABASE_URL=self.dsn))
        self.enterContext(patch("httpx.request", side_effect=AssertionError("unexpected provider call")))

    def drop_schema(self, schema):
        with psycopg.connect(TEST_DSN, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))

    def read(self, name):
        return json.loads((self.files / f"{name}.json").read_text())

    def write(self, name, data):
        (self.files / f"{name}.json").write_text(json.dumps(data))

    def run_batch(self):
        return import_batch(self.files / "batch.json")

    def resolve(self, mapped, *, decorate=None):
        platform = mapped["source"]
        sellers, unresolved = resolve_sellers([
            dict(source=platform, source_id=video["source_id"], seller_index=index, seller=seller)
            for video in mapped["videos"] for index, seller in enumerate(video["sellers"])
        ])
        for seller in sellers:
            if decorate:
                decorate(seller)
        self.write("mapped", mapped)
        self.write("enriched", {"sellers": sellers, "unresolved_sellers": unresolved})
        return sellers

    def all_sellers(self):
        return dict(self.db.execute("SELECT name, id FROM sellers").fetchall())

    def test_repeat_and_query_reported_evidence(self):
        first = self.run_batch()
        sellers = self.all_sellers()
        second = self.run_batch()
        self.assertGreater(first["imported"], 0)
        self.assertEqual(second["imported"], 0)
        self.assertEqual(first["active"], second["active"])
        self.assertEqual(sellers, self.all_sellers())
        self.assertEqual(self.db.execute("SELECT count(*) FROM provider_lookups").fetchone()[0], 2)
        result = self.db.execute((ROOT / "sql/ottawa_shawarma.sql").read_text()).fetchall()
        self.assertEqual(result, [
            ("Chicken shawarma", "Cedar Lunch Room", "10 Example Street", "https://example.test/ottawa-menu"),
            ("Beef shawarma", "Lantern Grill", None, "https://example.test/ottawa-menu"),
        ])
        self.assertEqual(self.db.execute("""
            SELECT reported_name, price, currency, seller_id FROM seller_mentions WHERE reported_name IS NULL
        """).fetchall(), [(None, 12.50, None, None)])
        self.assertEqual(self.db.execute("""
            SELECT reported_name FROM food_observations WHERE seller_mention_id IS NULL
        """).fetchall(), [("Baklava",)])
        self.assertEqual(self.db.execute("""
            SELECT occurred_on::text, occurred_at, rating, rating_scale FROM content_events
        """).fetchone(), ("2026-10-02", None, 4.5, 5))
        self.assertEqual(self.db.execute("SELECT published_on::text, published_at FROM source_content").fetchone(),
                         ("2026-10-03", None))

    def test_clean_phase13_installation(self):
        for filename in ("002_creator_identity.sql","003_food_evidence.sql"):
            self.db.execute((ROOT / "migrations" / filename).read_text())
        self.assertGreater(self.run_batch()["imported"],0)
        self.assertEqual(self.run_batch()["imported"],0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM food_ratings").fetchone()[0],0)

    def test_structured_upgrade_reorder_and_preservation(self):
        from test_phase13 import dish
        self.run_batch()
        self.db.execute((ROOT / "migrations/002_creator_identity.sql").read_text())
        self.db.execute((ROOT / "sql/phase13_preflight.sql").read_text())
        self.db.execute((ROOT / "migrations/003_food_evidence.sql").read_text())
        initial = dict(self.db.execute("SELECT reported_name,observation_id FROM food_observations"))
        mapped = self.read("mapped")
        v = mapped["videos"][0]
        manifest = self.read("batch")
        manifest["transcripts"] = ["transcripts.json"]
        self.write("batch",manifest)
        self.write("transcripts",dict(source=mapped["source"],videos=[dict(source_id=v["source_id"],transcript="cookie is delicious",segments=[])]))
        v["schema_version"] = 2
        for row, key, mapped_key in [(v,"unassigned_food_items","mapped_unassigned_food_items"),
                                     *((s,"food_items","mapped_food_items") for s in v["sellers"])]:
            row[key] = [dish(name) for name in row[key]]
            for food, mapping in zip(row[key],row[mapped_key],strict=True):
                mapping.update(food)
        s = v["sellers"][0]
        s["food_items"].append(dish("Lentil soup"))
        s["mapped_food_items"].append(dict(dish("Lentil soup"),raw_name="Lentil soup",food_id=None,category_id=None))
        self.resolve(mapped)
        path = self.files / "batch.json"
        import_batch(path,preserve_existing=True)
        ids = dict(self.db.execute("SELECT reported_name,observation_id FROM food_observations"))
        self.assertEqual(initial, {n:ids[n] for n in initial})
        s["food_items"].reverse()
        s["mapped_food_items"].reverse()
        self.resolve(mapped)
        self.assertEqual(import_batch(path,preserve_existing=True)["imported"],0)
        self.assertEqual(ids,dict(self.db.execute("SELECT reported_name,observation_id FROM food_observations")))
        count = self.db.execute("SELECT count(*) FROM food_ratings").fetchone()[0]
        self.assertEqual(count,len(ids)*2)
        s["food_items"][0]["ratings"].pop()
        s["mapped_food_items"][0]["ratings"] = s["food_items"][0]["ratings"]
        self.resolve(mapped)
        with self.assertRaisesRegex(InvalidBatch,"remove existing food_ratings"):
            import_batch(path,preserve_existing=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM food_ratings").fetchone()[0],count)
        with self.assertRaisesRegex(InvalidBatch, "Unreviewed reconciliation is disabled"):
            import_batch(path,reconcile_food=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM food_ratings").fetchone()[0],count)
        for filename in ("verify_phase13.sql","phase13_queries.sql"):
            self.db.execute((ROOT / "sql" / filename).read_text())

    def test_reviewed_split_is_atomic_and_retains_legacy_identity(self):
        from food_discovery.database.reconciliation import preview

        self.run_batch()
        for migration in ("002_creator_identity.sql", "003_food_evidence.sql", "004_food_history.sql"):
            self.db.execute((ROOT / "migrations" / migration).read_text())
        self.db.execute("INSERT INTO food_ratings SELECT observation_id,'legacy-1',8,10,'creator',NULL,'[]' "
                        "FROM food_observations WHERE reported_name='Chicken shawarma'")
        old = self.db.execute("SELECT observation_id FROM food_observations "
                              "WHERE reported_name='Chicken shawarma'").fetchone()[0]
        mapped = self.read("mapped")
        seller = next(s for s in mapped["videos"][0]["sellers"] if "Chicken shawarma" in s["food_items"])
        i = seller["food_items"].index("Chicken shawarma")
        seller["food_items"][i:i+1] = ["Chicken shawarma plate", "Chicken shawarma sandwich"]
        seller["mapped_food_items"][i:i+1] = [
            dict(raw_name=name, food_id=None, category_id=None) for name in seller["food_items"][i:i+2]
        ]
        self.resolve(mapped)
        path = self.files / "batch.json"
        report = next(row for row in preview(path) if row.get("observation_id") == old)
        key = report["platform"], report["source_id"], old
        decision = {field: report[field] for field in ("platform", "source_id", "observation_id",
                                                       "existing_fingerprint", "source_fingerprint")}
        decision.update(operation="split", reason="Reviewed fixture: two distinct serving styles",
                        proposed_fingerprints=[r["fingerprint"] for r in report["candidates"]])
        with self.assertRaisesRegex(InvalidBatch, "Decision required"):
            import_batch(path, preserve_existing=True)
        with self.assertRaisesRegex(InvalidBatch, "Stale reconciliation decision"):
            import_batch(path, preserve_existing=True, decisions={key: dict(decision, source_fingerprint="old")})
        self.assertEqual(self.db.execute("SELECT count(*) FROM food_observations WHERE retired_at IS NOT NULL").fetchone()[0], 0)
        result = import_batch(path, preserve_existing=True, decisions={key: decision})
        self.assertEqual(result["retired"], 1)
        self.assertEqual(result["removed"], 0)
        replacement_ids = self.db.execute("SELECT reconciliation->'replacement_observation_ids' FROM food_observations "
                                          "WHERE observation_id=%s", (old,)).fetchone()[0]
        self.assertEqual(len(replacement_ids), 2)
        self.assertEqual(self.db.execute("SELECT observation_id FROM food_ratings").fetchall(), [(old,)])
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.db.execute("DELETE FROM food_observations WHERE observation_id=%s", (old,))
        self.assertEqual(import_batch(path, preserve_existing=True)["imported"], 0)
        with self.assertRaisesRegex(InvalidBatch, "unused decisions"):
            import_batch(path, preserve_existing=True, decisions={key: decision})

    def test_mention_projection_tracks_reorder_and_preserves_original_evidence(self):
        from food_discovery.database.reconciliation import preview

        self.run_batch()
        for migration in ("002_creator_identity.sql", "003_food_evidence.sql", "004_food_history.sql"):
            self.db.execute((ROOT / "migrations" / migration).read_text())
        path = self.files / "batch.json"
        before = preview(path)
        self.db.execute((ROOT / "migrations/005_seller_mention_current.sql").read_text())
        self.assertEqual(preview(path), before)
        self.assertEqual(self.db.execute("SELECT count(*) FROM current_seller_mentions").fetchone(), (0,))
        self.run_batch()
        original = self.db.execute("""
            SELECT id, reported_name, seller_id FROM current_seller_mentions ORDER BY id
        """).fetchall()
        mapped = self.read("mapped")
        mapped["videos"][0]["sellers"].reverse()
        self.resolve(mapped)
        self.assertEqual(self.run_batch()["imported"], 0)
        self.assertEqual(self.db.execute("""
            SELECT id, reported_name, seller_id FROM current_seller_mentions ORDER BY id
        """).fetchall(), original)

        # A seller-only mention can age out independently of the food projection.
        sellers = mapped["videos"][0]["sellers"]
        foodless = dict(sellers[0], name="Phase 14B fixture recommendation", food_items=[], mapped_food_items=[])
        sellers.append(foodless)
        self.resolve(mapped)
        self.run_batch()
        mention_id = self.db.execute("""
            SELECT id FROM current_seller_mentions WHERE reported_name='Phase 14B fixture recommendation'
        """).fetchone()[0]
        sellers.pop()
        self.resolve(mapped)
        self.run_batch()
        self.assertEqual(self.db.execute(
            "SELECT is_current FROM seller_mentions WHERE id=%s", (mention_id,),
        ).fetchone(), (False,))
        self.assertEqual(self.run_batch()["imported"], 0)
        self.assertEqual(self.db.execute("""
            SELECT id, reported_name, seller_id FROM current_seller_mentions ORDER BY id
        """).fetchall(), original)

    def test_reported_and_inferred_currency_are_separate(self):
        from test_phase13 import dish

        for migration in ("002_creator_identity.sql", "003_food_evidence.sql", "004_food_history.sql"):
            self.db.execute((ROOT / "migrations" / migration).read_text())
        mapped = self.read("mapped")
        video = mapped["videos"][0]
        video["schema_version"] = 2
        for owner, raw_key, mapped_key in [
            (video, "unassigned_food_items", "mapped_unassigned_food_items"),
            *((seller, "food_items", "mapped_food_items") for seller in video["sellers"]),
        ]:
            owner[raw_key] = [dict(dish(name), prices=[], evidence=[]) for name in owner[raw_key]]
            for food, mapping in zip(owner[raw_key], owner[mapped_key], strict=True):
                mapping.update(food)
        seller = video["sellers"][0]
        food = seller["food_items"][0]
        food["prices"] = [
            dict(amount="13.99", kind="item", context="reported", currency=None,
                 quantity=None, unit=None, evidence=[]),
            dict(amount="9.50", kind="sale", context="advertised", currency="USD",
                 quantity=None, unit=None, evidence=[]),
            dict(amount="20", kind="discount_percent", context="reported", currency=None,
                 quantity=None, unit=None, evidence=[]),
        ]
        seller["food_items"][0] = food
        seller["mapped_food_items"][0].update(food)
        self.resolve(mapped)
        self.run_batch()
        self.assertEqual(self.db.execute("""
            SELECT kind,currency,inferred_currency,amount_basis FROM food_prices ORDER BY kind
        """).fetchall(), [("discount_percent", None, None, "reported"),
                          ("item", None, "CAD", "reported"),
                          ("sale", "USD", None, "advertised")])
        self.assertEqual(self.run_batch()["imported"], 0)

    def test_failed_history_migration_leaves_no_partial_objects(self):
        self.db.execute((ROOT / "migrations/002_creator_identity.sql").read_text())
        self.db.execute((ROOT / "migrations/003_food_evidence.sql").read_text())
        migration = (ROOT / "migrations/004_food_history.sql").read_text()
        with self.assertRaises(psycopg.errors.DivisionByZero):
            self.db.execute(migration.replace("COMMIT;", "SELECT 1/0; COMMIT;"))
        self.db.execute("ROLLBACK")
        self.assertIsNone(self.db.execute("SELECT to_regclass('active_food_observations')").fetchone()[0])
        self.db.execute(migration)
        self.assertIsNotNone(self.db.execute("SELECT to_regclass('active_food_observations')").fetchone()[0])

    def test_verified_creator_migration_and_batch_compatibility(self):
        data = self.files.parent / "creator-application"
        make_current_artifacts(data)
        path = build_current_batch(data)
        import_batch(path)
        original = self.db.execute("SELECT id, platform_id, author_external_id FROM source_content ORDER BY id").fetchall()
        manifest = json.loads(path.read_text())
        creator = dict(id="verified", display_name="Verified fixture", classification="food_media",
                       profiles=[dict(source=source, author_id="synthetic-author")
                                 for source in ("instagram", "youtube", "tiktok")])
        path.write_text(json.dumps(dict(manifest, verified_creators=[creator])))
        with self.assertRaisesRegex(InvalidBatch, "Apply migrations/002_creator_identity"):
            import_batch(path, preserve_existing=True)
        self.db.execute((ROOT / "migrations/002_creator_identity.sql").read_text())
        self.assertEqual(self.db.execute("SELECT count(*) FROM creator_profiles").fetchone()[0], 0)
        first = import_batch(path, preserve_existing=True)
        self.assertEqual(first["missing_creator_profiles"], 1)
        self.assertEqual(import_batch(path)["imported"], 0)
        self.assertEqual(self.db.execute("SELECT platform_id, creator_id FROM creator_profiles ORDER BY platform_id").fetchall(),
                         [("instagram", "verified"), ("youtube", "verified")])
        path.write_text(json.dumps(dict(manifest, verified_creators=[dict(creator, id="conflict")])))
        with self.assertRaisesRegex(InvalidBatch, "Creator identity conflict"):
            import_batch(path)
        self.assertEqual(self.db.execute("SELECT id FROM creators").fetchall(), [("verified",)])
        path.write_text(json.dumps(manifest))
        self.assertEqual(import_batch(path)["imported"], 0)
        self.assertEqual(self.db.execute("SELECT count(*) FROM creator_profiles").fetchone()[0], 2)
        self.assertEqual(self.db.execute("SELECT id, platform_id, author_external_id FROM source_content ORDER BY id").fetchall(),
                         original)
        self.db.execute((ROOT / "sql/verify_creators.sql").read_text())

    def test_preserve_existing_keeps_platform_author_when_input_is_sparse(self):
        self.run_batch()
        metadata = self.read("processed")
        original = self.db.execute("SELECT author_external_id FROM source_content").fetchone()
        self.assertIsNotNone(original[0])
        metadata["videos"][0]["author_id"] = None
        self.write("processed", metadata)
        self.assertEqual(import_batch(self.files / "batch.json", preserve_existing=True)["imported"], 0)
        self.assertEqual(self.db.execute("SELECT author_external_id FROM source_content").fetchone(), original)
        metadata["videos"][0]["author_id"] = "some-other-author"
        self.write("processed", metadata)
        with self.assertRaisesRegex(InvalidBatch, "Content author identity conflict"):
            import_batch(self.files / "batch.json", preserve_existing=True)
        self.assertEqual(self.db.execute("SELECT author_external_id FROM source_content").fetchone(), original)

    def test_creator_collection_through_incremental_import(self):
        from food_discovery.collectors import apify

        scratch = self.files.parent
        copytree(ROOT / "inventory", scratch / "inventory")
        self.enterContext(chdir(scratch))
        self.enterContext(redirect_stdout(StringIO()))
        self.enterContext(patch.dict(os.environ, FOOD_DISCOVERY_INVENTORY_DIR=str(scratch / "inventory"),
                                     INSTAGRAM_PROVIDER="apify", TIKTOK_PROVIDER="apify", APIFY_ENABLED="true",
                                     INSTAGRAM_ENABLED="true", TIKTOK_ENABLED="true",
                                     APIFY_INSTAGRAM_CREATOR_ACTOR=apify.INSTAGRAM_GENERAL_ACTOR,
                                     GOOGLE_PLACES_API_KEY="mock-key", CODEX_EXTRACTION_MODEL="gpt-6.2-sol",
                                     CODEX_EXTRACTION_REASONING_EFFORT="medium"))

        def reel(id_, code):
            return dict(id=id_, shortCode=code, type="Video", productType="clips", ownerId="123",
                        ownerUsername="samplefood", url=f"https://www.instagram.com/p/{code}/",
                        caption="Ottawa shawarma at Cedar Lunch Room")
        def video(id_):
            return dict(id=id_, webVideoUrl=f"https://www.tiktok.com/@samplefood/video/{id_}",
                        authorMeta=dict(name="samplefood", id="456"), text="Ottawa shawarma at Cedar Lunch Room")
        def collect(source, rows, *, creator=False):
            options = ["--creator", "samplefood"] if creator else ["--hashtag", "ottawafood"]
            with patch.object(apify, "start_run", return_value="FixtureReservation") as start, \
                    patch.object(apify, "finish_run") as finish, patch.object(apify, "reconcile"), \
                    patch.object(apify, "display_remaining"):
                finish.side_effect = lambda *args, **kwargs: (
                    {"input": start.call_args.args[2], "reserved": "0.25"},
                    "FixtureRun", "SUCCEEDED", Decimal("0.01"), rows,
                )
                self.assertEqual(main(["collect", "--source", source, *options]), 0)
            return start.call_args.args[1]

        def extract(items, *, command):
            results = []
            for item in items:
                id_ = item["source_id"]
                if id_ == "102":
                    self.assertEqual(item["transcript"], "The shawarma was at Cedar Lunch Room.")
                shops = [("Cedar Lunch Room", "10 Example Street, Ottawa, ON K1A 0B1")]
                if id_ == "202":
                    shops.append(("Lantern Grill", "20 Example Street, Ottawa, ON K1A 0B1"))
                sellers = [dict(name=name, type="restaurant", address=address, city="Ottawa", cuisine=None,
                                food_items=["shawarma"], rating=None, rating_scale=None, price=None,
                                currency=None, dietary_attributes=[]) for name, address in shops]
                results.append(dict(source_id=id_, sellers=sellers, events=[], unassigned_food_items=[],
                                    needs_more_information=False, summary=item["description"]))
            return {"videos": results}, {}

        def google(method, url, **kwargs):
            self.assertEqual((method, url), ("POST", "https://places.googleapis.com/v1/places:searchText"))
            cedar = "Cedar" in kwargs["json"]["textQuery"]
            name, number, id_ = ("Cedar Lunch Room", "10", "fixture-cedar") if cedar else (
                "Lantern Grill", "20", "fixture-lantern",
            )
            components = {"street_number": number, "route": "Example Street", "locality": "Ottawa",
                          "administrative_area_level_1": "Ontario", "country": "Canada", "postal_code": "K1A 0B1"}
            place = dict(id=id_, displayName={"text": name}, formattedAddress=f"{number} Example Street, Ottawa",
                         addressComponents=[{"types": [key], "longText": value}
                                            for key, value in components.items()])
            return httpx.Response(200, json={"places": [place]})

        def build_wave():
            for source in ("instagram", "tiktok"):
                for verb in ("process", "extract", "map"):
                    self.assertEqual(main([verb, "--source", source]), 0)
            for args in (["resolve"], ["enrich", "--provider", "google_places"], ["discover-creators"],
                         ["resolve-creators"], ["build-batch"]):
                self.assertEqual(main(args), 0)
            return import_batch(Path("data/batches/current.json"), preserve_existing=True)

        self.db.execute((ROOT / "migrations/002_creator_identity.sql").read_text())
        self.assertEqual(collect("instagram", [reel("101", "Old")]), apify.INSTAGRAM_HASHTAG_ACTOR)
        self.assertEqual(collect("tiktok", [video("201")]), apify.TIKTOK_ACTOR)
        with patch("food_discovery.pipelines.extraction_pipeline.extract_food_data", side_effect=extract) as ai, \
                patch("httpx.request", side_effect=google) as places:
            first = build_wave()
            self.assertEqual(first["active"], 1)
            content_before = self.db.execute(
                "SELECT id, platform_id, external_id, author_external_id FROM source_content ORDER BY id"
            ).fetchall()
            cedar_before = self.all_sellers()["Cedar Lunch Room"]
            links_before = self.db.execute(
                "SELECT seller_location_id, external_id FROM location_provider_links"
            ).fetchall()
            first_extractions = {s: json.loads(Path(f"data/extracted/{s}.json").read_text())["videos"][0]
                                 for s in ("instagram", "tiktok")}
            self.assertEqual(collect("instagram", [reel("101", "Old"), reel("102", "New")], creator=True),
                             apify.INSTAGRAM_GENERAL_ACTOR)
            self.assertEqual(collect("tiktok", [video("201"), video("202")], creator=True), apify.TIKTOK_ACTOR)
            transcript_path = Path("data/transcripts/instagram.json")
            transcript_path.parent.mkdir(parents=True)
            transcript_path.write_text(json.dumps({"source": "instagram", "videos": [
                dict(source_id="102", method="native_subtitles", language="en",
                     transcript="The shawarma was at Cedar Lunch Room.")
            ]}))
            second = build_wave()
        self.assertEqual([[item["source_id"] for item in call.args[0]] for call in ai.call_args_list],
                         [["101"], ["201"], ["102"], ["202"]])
        self.assertEqual(places.call_count, 2)
        self.assertEqual(second["active"], 2)
        mapped = json.loads(Path("data/mapped/instagram.json").read_text())
        self.assertTrue(mapped["provenance"]["102"]["transcript_used"])
        self.assertNotIn("The shawarma was at Cedar Lunch Room.", json.dumps(mapped))
        for source, first_extraction in first_extractions.items():
            self.assertEqual(json.loads(Path(f"data/extracted/{source}.json").read_text())["videos"][0],
                             first_extraction)
        content_after = self.db.execute(
            "SELECT id, platform_id, external_id, author_external_id FROM source_content ORDER BY id"
        ).fetchall()
        self.assertEqual(content_after[:2], content_before)
        self.assertEqual({row[1:] for row in content_after},
                         {("instagram", "101", "123"), ("instagram", "102", "123"),
                          ("tiktok", "201", "456"), ("tiktok", "202", "456")})
        self.assertEqual(self.all_sellers()["Cedar Lunch Room"], cedar_before)
        self.assertEqual(self.db.execute("SELECT count(*) FROM seller_mentions WHERE seller_id = %s",
                                         (cedar_before,)).fetchone()[0], 4)
        self.assertIn(links_before[0], self.db.execute(
            "SELECT seller_location_id, external_id FROM location_provider_links"
        ).fetchall())
        candidates = json.loads(Path("data/creators/candidates.json").read_text())["candidates"]
        self.assertEqual(len(candidates), 1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM creator_profiles").fetchone()[0], 0)
        repeated = import_batch(Path("data/batches/current.json"), preserve_existing=True)
        self.assertEqual((repeated["imported"], repeated["removed"]), (0, 0))
        self.db.execute((ROOT / "sql/verify_creators.sql").read_text())

    def test_current_batch_import_is_scoped_and_idempotent(self):
        self.run_batch()
        existing_sellers = self.all_sellers()
        data = self.files.parent / "application"
        make_current_artifacts(data)
        path = build_current_batch(data)
        first = import_batch(path, preserve_existing=True)
        self.assertGreater(first["imported"], 0)
        self.assertEqual(first["removed"], 0)
        self.assertEqual(first["unresolved"], 2)
        self.assertEqual(self.all_sellers(), existing_sellers)
        self.assertEqual(self.db.execute("""
            SELECT platform_id, count(*) FROM source_content
            WHERE external_id = 'synthetic-ottawa-menu' GROUP BY platform_id ORDER BY platform_id
        """).fetchall(), [("instagram", 1), ("local_food_blog", 1), ("youtube", 1)])
        self.assertEqual(self.db.execute("""
            SELECT count(*) FROM content_authors WHERE external_id = 'synthetic-author'
        """).fetchone()[0], 3)
        self.assertEqual(
            {platform: seller for platform, seller in self.db.execute("""
                SELECT c.platform_id, m.seller_id FROM seller_mentions m
                JOIN source_content c ON c.id = m.source_content_id
                WHERE m.reported_name = 'Cedar Lunch Room'
            """)}, {platform: existing_sellers["Cedar Lunch Room"]
                     for platform in ("instagram", "local_food_blog", "youtube")}
        )
        self.assertEqual(self.db.execute("""
            SELECT c.platform_id, f.food_id, f.category_id, f.seller_mention_id FROM food_observations f
            JOIN source_content c ON c.id = f.source_content_id
            WHERE reported_name = 'Unmapped seasonal dish'
        """).fetchall(), [("instagram", None, None, None)])
        second = import_batch(path, preserve_existing=True)
        self.assertEqual((second["imported"], second["removed"]), (0, 0))

    def test_three_platforms_import_with_shared_seller_and_separate_identities(self):
        self.run_batch()
        stable = self.all_sellers()
        data = self.files.parent / "three-platforms"
        make_current_artifacts(data, ("youtube", "instagram", "tiktok"))
        manifest = build_current_batch(data)
        first = import_batch(manifest, preserve_existing=True)
        second = import_batch(manifest, preserve_existing=True)
        self.assertGreater(first["imported"], 0)
        self.assertEqual((second["imported"], second["removed"]), (0, 0))
        self.assertEqual(self.all_sellers(), stable)
        self.assertEqual(self.db.execute("""
            SELECT c.platform_id, m.seller_id FROM source_content c JOIN seller_mentions m
            ON c.id = m.source_content_id WHERE m.reported_name = 'Cedar Lunch Room'
            AND c.external_id = 'synthetic-ottawa-menu' ORDER BY c.platform_id
        """).fetchall(), [(source, stable["Cedar Lunch Room"])
                         for source in ("instagram", "local_food_blog", "tiktok", "youtube")])

    def test_preserve_existing_rolls_back_before_removing_rows(self):
        self.run_batch()
        mapped = self.read("mapped")
        mapped["videos"][0]["events"].clear()
        manifest = self.read("batch")
        manifest.pop("enriched")
        self.write("batch", manifest)
        self.write("mapped", mapped)
        metadata = self.read("processed")
        metadata["videos"][0]["title"] = "Must be rolled back"
        self.write("processed", metadata)
        with self.assertRaisesRegex(InvalidBatch, "would remove existing content_events"):
            import_batch(self.files / "batch.json", preserve_existing=True)
        self.assertEqual(self.db.execute("SELECT count(*) FROM content_events").fetchone()[0], 1)
        self.assertEqual(self.db.execute("SELECT title FROM source_content").fetchone()[0], "Synthetic Ottawa menu")

    def test_concurrent_imports_serialize(self):
        start = Barrier(2, timeout=10)

        def run():
            start.wait()
            return self.run_batch()

        with ThreadPoolExecutor(max_workers=2) as pool:
            left, right = [pool.submit(run) for _ in range(2)]
            changes = sorted([left.result(timeout=15)["imported"], right.result(timeout=15)["imported"]])
        self.assertEqual(changes[0], 0)
        self.assertGreater(changes[1], 0)
        self.assertEqual(len(self.all_sellers()), 2)

    def test_reorder_remove_dish_and_preserve_omitted_source(self):
        self.run_batch()
        sellers = self.all_sellers()
        metadata, mapped = self.read("processed"), self.read("mapped")
        metadata["videos"].append(dict(metadata["videos"][0], source_id="other", url="https://example.test/other"))
        self.write("processed", metadata)
        other = dict(mapped["videos"][0], source_id="other", sellers=[], events=[])
        self.resolve(dict(mapped, videos=[other]))
        self.run_batch()
        video = mapped["videos"][0]
        video["sellers"][0]["food_items"] = []
        video["sellers"][0]["mapped_food_items"] = []
        video["sellers"].reverse()
        self.write("mapped", mapped)
        # Without a fresh resolver output, carry the branch by its address and the city-only
        # seller by its unique same-source dish evidence. No position-based link survives.
        manifest = self.read("batch")
        manifest.pop("enriched")
        self.write("batch", manifest)
        self.assertGreater(self.run_batch()["removed"], 0)
        rows = self.db.execute("""
            SELECT reported_name, seller_id FROM seller_mentions ORDER BY position
        """).fetchall()
        self.assertEqual(rows, [(None, None), ("Lantern Grill", sellers["Lantern Grill"]),
                                ("Cedar Lunch Room", sellers["Cedar Lunch Room"])])
        self.assertFalse(self.db.execute("""
            SELECT EXISTS (SELECT FROM food_observations WHERE reported_name = 'Chicken shawarma')
        """).fetchone()[0])
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_content").fetchone()[0], 2)
        self.assertEqual(self.db.execute("""
            SELECT count(*) FROM food_observations f JOIN source_content c ON c.id = f.source_content_id
            WHERE c.external_id = 'other'
        """).fetchone()[0], 1)

    def test_changed_resolver_keeps_uuid_and_later_conflict_stays_unresolved(self):
        self.run_batch()
        old_id = self.all_sellers()["Lantern Grill"]
        mapped = self.read("mapped")
        city_only = mapped["videos"][0]["sellers"][1]
        city_only["address"] = "22 Example Street"
        groups = self.resolve(mapped)
        new_resolver = next(seller["seller_id"] for seller in groups if seller["name"] == "Lantern Grill")
        self.run_batch()
        self.assertEqual(self.all_sellers()["Lantern Grill"], old_id)
        self.assertEqual(self.db.execute(
            "SELECT seller_id FROM resolver_seller_links WHERE resolver_id = %s", (new_resolver,)
        ).fetchone()[0], old_id)
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM resolver_seller_links WHERE seller_id = %s", (old_id,)
        ).fetchone()[0], 2)
        city_only["address"] = "99 Different Street"
        self.resolve(mapped)
        for _ in range(2):
            self.assertEqual(self.run_batch()["conflicts"], 1)
            self.assertEqual(self.db.execute("""
                SELECT seller_id, seller_location_id FROM seller_mentions WHERE reported_name = 'Lantern Grill'
            """).fetchone(), (None, None))
        self.assertEqual(self.all_sellers()["Lantern Grill"], old_id)

    def test_competing_new_branches_cannot_claim_one_city_only_seller(self):
        self.run_batch()
        mapped = self.read("mapped")
        mentions = mapped["videos"][0]["sellers"]
        mentions[1]["address"] = "22 Example Street"
        mentions.append(dict(mentions[1], address="28 Example Street"))
        self.resolve(mapped)
        self.assertEqual(self.run_batch()["conflicts"], 2)
        self.assertEqual(self.run_batch()["conflicts"], 2)
        self.assertEqual(self.db.execute("""
            SELECT count(*) FROM seller_mentions WHERE reported_name = 'Lantern Grill' AND seller_id IS NULL
        """).fetchone()[0], 2)

    def test_revised_mapping_and_reordered_resolver_snapshots(self):
        self.run_batch()
        mapped = self.read("mapped")
        mentions = mapped["videos"][0]["sellers"]
        mentions[0]["mapped_food_items"][0].update(food_id=None, category_id=None)
        mentions.reverse()
        self.write("mapped", mapped)
        manifest = self.read("batch")
        manifest["resolved"] = manifest.pop("enriched")
        self.write("batch", manifest)
        self.run_batch()
        row = self.db.execute("""
            SELECT f.food_id, m.position, s.name FROM food_observations f
            JOIN seller_mentions m ON m.id = f.seller_mention_id JOIN sellers s ON s.id = m.seller_id
            WHERE f.reported_name = 'Chicken shawarma'
        """).fetchone()
        self.assertEqual(row, (None, 2, "Cedar Lunch Room"))

    def test_provider_history_allowlist_and_rollback_on_place_id_collision(self):
        self.run_batch()
        mapped = self.read("mapped")
        mapped["videos"][0]["sellers"][1]["address"] = "22 Example Street"

        def decorate(outcome, *, duplicate=False):
            def set_provider(seller):
                is_cedar = seller["name"] == "Cedar Lunch Room"
                status = ("matched" if is_cedar else outcome)
                place = "synthetic-cedar-id" if is_cedar or duplicate else "new-google-id"
                seller["provider_results"] = {
                    "google_places": dict(provider="google_places", status=status, confidence="high",
                        external_id=None if status == "ambiguous" else place,
                        candidate_ids=["g1", "g2"] if status == "ambiguous" else [],
                        formattedAddress="restricted-address", checked_at="2026-10-05T12:00:00+00:00"),
                    "foursquare": dict(external_id="transient-secret"),
                }
                seller["enrichment"] = dict(provider="foursquare", status="matched", external_id="transient-secret")
            return set_provider

        self.resolve(mapped, decorate=decorate("probable_match"))
        self.assertEqual(self.run_batch()["active"], 1)
        self.resolve(mapped, decorate=decorate("ambiguous"))
        self.assertEqual(self.run_batch()["active"], 1)
        history = self.db.execute("""
            SELECT outcome, candidate_ids FROM provider_lookups WHERE outcome = 'ambiguous'
        """).fetchall()
        self.assertEqual(history, [("ambiguous", ["g1", "g2"])])
        payloads = self.db.execute("SELECT to_jsonb(l)::text FROM provider_lookups l").fetchall()
        self.assertNotIn("restricted-address", str(payloads))
        self.assertNotIn("transient-secret", str(payloads))
        metadata = self.read("processed")
        metadata["videos"][0]["title"] = "Must be rolled back"
        self.write("processed", metadata)
        self.resolve(mapped, decorate=decorate("matched", duplicate=True))
        with self.assertRaisesRegex(InvalidBatch, "23505"):
            self.run_batch()
        self.assertEqual(self.db.execute("SELECT title FROM source_content").fetchone()[0], "Synthetic Ottawa menu")
        self.assertEqual(self.db.execute("SELECT count(*) FROM location_provider_links").fetchone()[0], 1)
        self.assertEqual(self.db.execute("""
            SELECT outcome FROM provider_lookups WHERE candidate_ids = ARRAY['g1', 'g2']
        """).fetchone()[0], "ambiguous")

    def test_database_rejects_cross_source_author_mention_and_cross_seller_branch(self):
        self.run_batch()
        source, mention, branch = self.db.execute("""
            SELECT source_content_id, id, seller_location_id FROM seller_mentions WHERE seller_location_id IS NOT NULL
        """).fetchone()
        other = self.db.execute("""
            INSERT INTO source_content (platform_id, external_id, url)
            VALUES ('youtube', 'synthetic', 'https://example.test/other') RETURNING id
        """).fetchone()[0]
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.db.execute("UPDATE source_content SET author_external_id = 'synthetic-author' WHERE id = %s", (other,))
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.db.execute("""
                INSERT INTO food_observations (source_content_id, position, seller_mention_id, reported_name)
                VALUES (%s, 0, %s, 'invalid')
            """, (other, mention))
        with self.assertRaises(psycopg.errors.ForeignKeyViolation):
            self.db.execute("""
                UPDATE seller_mentions SET seller_location_id = %s
                WHERE source_content_id = %s AND reported_name = 'Lantern Grill'
            """, (branch, source))
