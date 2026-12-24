
import argparse
from pathlib import Path

from food_discovery.core.api_usage import print_usage_report
from food_discovery.pipelines.enrichment_pipeline import (
    debug_enrichment, run_enrichment_pipeline, show_seller_details
)
from food_discovery.enrichment.google_places import PlacesError
from food_discovery.enrichment.provider_registry import PROVIDER_ORDER
from food_discovery.discovery.inventory_loader import load_inventories
from food_discovery.discovery.inventory_validator import validate_inventories
from food_discovery.discovery.query_generator import (
    generate_broad_queries,
    generate_food_queries,
    generate_instagram_hashtags,
    generate_seller_queries
)
from food_discovery.pipelines.collection_pipeline import (
    collect_apify,
    collect_youtube,
    save_results
)
from food_discovery.pipelines.processing_pipeline import process_source, process_youtube
from food_discovery.extraction.ai_extractor import ExtractionError, extraction_settings, print_extraction_settings
from food_discovery.pipelines.extraction_pipeline import run_extraction_pipeline
from food_discovery.pipelines.mapping_pipeline import run_mapping_pipeline
from food_discovery.pipelines.resolution_pipeline import run_resolution_pipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="food-discovery")

    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("status")
    commands.add_parser("validate")
    from food_discovery.discovery.creator_inventory import SOURCES, TYPES

    from food_discovery.database import audit
    for name in ("db-status", "db-audit"):
        audit.add_arguments(commands.add_parser(name, help="Inspect PostgreSQL in a read-only transaction"),
                            status=name == "db-status")
    for name in ("quality", "data-quality", "review-duplicates"):
        report = commands.add_parser(name, help="Inspect saved evidence offline")
        report.add_argument("--source", choices=SOURCES)
        report.add_argument("--json", action="store_true")
        if name == "data-quality":
            report.add_argument("--review", action="store_true")
            report.add_argument("--database-aware", action="store_true")
    commands.add_parser("discover-creators", help="Build the creator inventory from local artifacts")
    creators = commands.add_parser("creators", help="List discovered profiles and creator evidence")
    creators.add_argument("--source", choices=SOURCES)
    creators.add_argument("--type", choices=TYPES)
    creators.add_argument("--author-id")
    creators.add_argument("--verified", action="store_true", help="Show manually verified profiles and monitoring choices")
    creators.add_argument("--candidates", action="store_true")
    commands.add_parser("resolve-creators", help="Build offline creator identity candidates")
    monitor = commands.add_parser("monitor-creators", help="Check enabled public creator profiles")
    monitor.add_argument("--source", choices=SOURCES)
    monitor.add_argument("--creator", help="Check just one enabled profile")
    monitor.add_argument("--max-creators", type=int, default=3)
    monitor.add_argument("--limit-per-creator", type=int, default=5)
    monitor.add_argument("--dry-run", action="store_true")
    collect = commands.add_parser("collect", help="Collect public social metadata")
    collect.add_argument("--source", required=True, choices=SOURCES)
    discovery = collect.add_mutually_exclusive_group(required=True)
    discovery.add_argument("--creator", help="Fetch public content from one creator")
    discovery.add_argument("--hashtag")
    discovery.add_argument("--query")
    discovery.add_argument("--url", help="Fetch one public video using a supported alternative provider")
    discovery.add_argument("--resume", metavar="RESERVATION")
    collect.add_argument("--run-id", help="Attach the original Apify run to an ambiguous reservation")
    collect.add_argument("--limit", type=int)
    collect.add_argument("--dry-run", action="store_true")
    process = commands.add_parser("process", help="Process collected data")
    mapping = commands.add_parser("map", help="Map extracted data to inventories")

    commands.add_parser("resolve", help="Resolve seller entities across mapped sources")

    commands.add_parser("build-batch", help="Build data/batches/current.json from current pipeline artifacts")
    database = commands.add_parser("import-db", help="Import eligible pipeline JSON into PostgreSQL")
    database.add_argument("--input", required=True, type=Path, help="Path to the batch manifest JSON")
    database.add_argument("--dry-run", action="store_true", help="Validate and count inputs without connecting")
    database.add_argument("--reconcile-food", type=Path, metavar="DECISIONS", help="Apply reviewed reconciliation decisions")
    database.add_argument("--preserve-existing", action="store_true", help="Roll back if the import would remove unrelated rows")
    reconcile = commands.add_parser("reconcile-food", help="Inspect source-local food reconciliation")
    reconcile.add_argument("--input", required=True, type=Path)
    reconcile.add_argument("--dry-run", required=True, action="store_true")
    reconcile.add_argument("--platform", choices=["youtube", "instagram", "tiktok"])
    reconcile.add_argument("--source-id")
    reconcile.add_argument("--json", action="store_true")

    usage = commands.add_parser("usage", help="Show current API usage and cutoffs")
    usage.add_argument("--provider", choices=["apify"])
    usage.add_argument("--cached", action="store_true", help="Preview the Apify ledger offline")
    apify_debug = commands.add_parser("debug-apify", help="Inspect Apify pricing or a known run without writing state")
    target = apify_debug.add_mutually_exclusive_group(required=True)
    from food_discovery.collectors.apify import RESULT_EVENTS

    target.add_argument("--actor", choices=tuple(RESULT_EVENTS))
    target.add_argument("--run-id")
    apify_debug.add_argument("--inspect-results", action="store_true",
                             help="Inspect an existing completed creator dataset (storage usage may apply)")
    context = apify_debug.add_mutually_exclusive_group()
    context.add_argument("--creator")
    context.add_argument("--hashtag")
    context.add_argument("--query")
    commands.add_parser("social-config", help="Show offline social collection settings")
    compare = commands.add_parser("compare-names", help="Compare independently sourced names offline")
    compare.add_argument("--left", required=True)
    compare.add_argument("--right", required=True)
    compare.add_argument("--semantic", action="store_true", help="Use the installed local multilingual model")
    commands.add_parser("matching-experiment", help="Fit and review a synthetic linkage model")
    commands.add_parser("setup-matching-model", help="Download the optional multilingual model")
    distance = commands.add_parser("compare-coordinates", help="Measure distance between two independent points")
    distance.add_argument("--left", type=float, nargs=2, required=True, metavar=("LAT", "LON"))
    distance.add_argument("--right", type=float, nargs=2, required=True, metavar=("LAT", "LON"))
    enrich = commands.add_parser("enrich", help="Match resolved sellers across configured place providers")
    enrich.add_argument("--offline", action="store_true", help="Refresh the projection from saved evidence only")
    enrich.add_argument("--provider", choices=("auto", *PROVIDER_ORDER), default="auto")
    enrich.add_argument("--limit", type=int, help="Maximum sellers processed (a seller may require multiple requests)")
    enrich.add_argument("--seller-id", help="Restrict the selected lookup mode to one resolved seller")
    mode = enrich.add_mutually_exclusive_group()
    mode.add_argument("--force", action="store_true", help="Refresh selected sellers, including prior matches")
    mode.add_argument("--retry-unmatched", action="store_true", help="Search only previously unmatched sellers")
    debug = commands.add_parser("debug-enrichment", help="Inspect provider matching for one seller")
    debug.add_argument("--provider", choices=PROVIDER_ORDER, default="google_places")
    debug.add_argument("--seller-id", required=True)
    details = commands.add_parser("place-details", help="Inspect live details for a retained provider association")
    details.add_argument("--provider", choices=PROVIDER_ORDER)
    details.add_argument("--seller-id", required=True)

    generate = commands.add_parser("generate")
    generate.add_argument("--source", choices=["youtube", "instagram"], default="youtube",
                          help="Preview Instagram hashtags offline or use existing YouTube generation")

    generate.add_argument(
        "--mode",
        choices=["broad", "food", "seller"],
        default="broad"
    )

    extract = commands.add_parser(
        "extract", help="Extract food information using AI"
    )

    extract.add_argument("--batch-size", type=int, default=20)
    extract.add_argument("--upgrade-schema", action="store_true")
    extract.add_argument("--force", action="store_true")
    extract.add_argument("--dry-run", action="store_true")
    extract.add_argument("--source-ids", nargs="+")
    comparison = commands.add_parser("compare-extractions", help="Compare two saved extraction artifacts offline")
    comparison.add_argument("--source", choices=SOURCES, required=True)
    comparison.add_argument("--source-ids", nargs="+")
    comparison.add_argument("--baseline", type=Path)
    comparison.add_argument("--json", action="store_true")
    commands.add_parser("extraction-config", help="Show and validate Codex extraction overrides offline")

    transcription = commands.add_parser("transcribe", help="Retrieve native subtitles from saved metadata")
    transcription.add_argument("--source", choices=SOURCES, required=True)
    transcription.add_argument("--method", choices=("native","auto","whisper"), default="native")
    transcription.add_argument("--media", type=Path)
    transcription.add_argument("--limit", type=int)
    transcription.add_argument("--source-ids", nargs="+")
    transcription.add_argument("--force", action="store_true")
    transcription.add_argument("--dry-run", action="store_true")

    run = commands.add_parser(
        "run", help="Run the complete discovery pipeline"
    )

    run.add_argument(
        "--mode",
        choices=["broad", "food", "seller"],
        default="broad"
    )

    run.add_argument("--source", choices=SOURCES, default="youtube")
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--collect", action="store_true")
    run.add_argument("--query", help="Social discovery search query")
    run.add_argument("--transcribe", choices=("native","auto","whisper"))
    run.add_argument("--extract", action="store_true")
    run.add_argument("--build-batch", action="store_true")
    run.add_argument("--import-db", action="store_true")
    run.add_argument("--batch-size", type=int, default=20)

    run.add_argument("--enrich", action="store_true", help="Enrich sellers after resolution")

    from food_discovery.collectors.social_config import PROVIDERS as social_providers
    for command in (process, extract, mapping):
        command.add_argument("--source", choices=tuple(social_providers), default="youtube")

    from food_discovery.benchmark import runner as local_benchmark
    local_benchmark.add_commands(commands)
    args = parser.parse_args(argv)
    if args.command in ("ai-system-check", "setup-ollama", "benchmark-extraction", "benchmark-report"):
        import subprocess
        try:
            return local_benchmark.dispatch(args)
        except (ValueError, OSError, subprocess.SubprocessError) as exc:
            parser.exit(1, f"{exc}\n")
    if args.command in ("db-status", "db-audit"):
        return audit.execute(args)
    if args.command == "data-quality":
        from food_discovery.pipelines.data_quality import data_quality
        import json

        report = data_quality(args.source, include_review=args.review, database=args.database_aware)
        print(json.dumps(report, indent=None if args.json else 2, ensure_ascii=False, default=str))
        return 0
    if args.command in ("quality","review-duplicates"):
        from food_discovery.pipelines.quality import quality, print_quality
        from food_discovery.discovery.review_duplicates import inspect_reviews
        import json
        report = quality(args.source) if args.command=="quality" else inspect_reviews(source=args.source)
        if args.command == "quality" and not args.json:
            print_quality(report)
        else:
            print(json.dumps(report, indent=None if args.json else 2, ensure_ascii=False))
        return 0
    if args.command == "run":
        from food_discovery.pipelines.discovery_pipeline import run_pipeline
        try:
            return run_pipeline(args, main)
        except (ValueError, ExtractionError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
    if args.command == "transcribe":
        from food_discovery.pipelines.transcription_pipeline import transcribe

        try:
            return transcribe(args.source, source_ids=args.source_ids, limit=args.limit,
                              force=args.force, dry_run=args.dry_run, method=args.method, media=args.media)
        except ValueError as exc:
            parser.exit(2, f"{exc}\n")
        except OSError:
            parser.exit(2, "Could not save or lock local transcription artifacts.\n")
    if args.command == "monitor-creators":
        from food_discovery.pipelines.creator_monitoring import monitor_creators

        try:
            return monitor_creators(source=args.source, selector=args.creator, max_creators=args.max_creators,
                                    limit=args.limit_per_creator, dry_run=args.dry_run)
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
    if args.command == "resolve-creators":
        from food_discovery.discovery.creator_identity import resolve_creators

        try:
            resolved, potential = resolve_creators()
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
        print(f"Profiles {resolved['profile_count']} | confirmed creators {len(resolved['confirmed_creators'])} | "
              f"candidates {len(potential['candidates'])} | verified associations "
              f"{resolved['verified_association_count']} | conflicts {len(resolved['conflicts'])}")
        return 0
    if args.command in ("discover-creators", "creators"):
        from collections import Counter

        from food_discovery.discovery.creator_inventory import discover, load_manual, profile_key, read_optional

        try:
            if args.command == "discover-creators":
                artifact = discover()
                print(f"{artifact['content_count']} content records | {len(artifact['profiles'])} creator profiles | "
                      f"{len(artifact['unresolved_content'])} unresolved content references")
                return 0
            if args.verified:
                for creator in load_manual()["creators"]:
                    for profile in creator["profiles"]:
                        if args.source and args.source != profile["source"] or args.author_id and args.author_id != profile["author_id"]:
                            continue
                        print(creator["id"], creator["display_name"], profile["source"], profile["author_id"],
                              "monitoring enabled" if profile.get("monitoring_enabled") and not profile.get("excluded") else "monitoring disabled")
                return 0
            if args.candidates:
                if args.type:
                    raise ValueError("--type applies to creator profile listings.")
                potential = read_optional(Path("data/creators/candidates.json"), None)
                if potential is None:
                    raise ValueError("Run resolve-creators to generate candidates.")
                count = 0
                for candidate in [*potential["candidates"], *potential["rejected_matches"]]:
                    refs = list(map(profile_key, candidate["profiles"]))
                    if not any((not args.source or args.source == source) and
                               (not args.author_id or args.author_id == author_id) for source, author_id in refs):
                        continue
                    count += 1
                    print(" ↔ ".join(f"{source} {author_id}" for source, author_id in refs)
                          + (" | rejected | " if candidate in potential["rejected_matches"] else " | candidate | ")
                          + "; ".join(candidate.get("evidence", [])))
                print(f"{count} potential associations for review")
                return 0
            artifact = read_optional(Path("data/creators/discovered.json"), None)
            if artifact is None:
                raise ValueError("Run discover-creators to build the local inventory.")
            manual = {profile_key(profile): creator for creator in load_manual()["creators"]
                      for profile in creator["profiles"]}
            counts = Counter()
            for profile in artifact["profiles"]:
                source, author_id = profile_key(profile)
                if (args.source and args.source != source) or (args.author_id and args.author_id != author_id):
                    continue
                creator = manual.get((source, author_id), {})
                classification = creator.get("classification") or profile["suggested_classification"]
                counts[classification] += 1
                if args.type and classification != args.type:
                    continue
                name = creator.get("display_name") or ", ".join(profile["display_names"])
                username = profile["username"] or "unknown"
                print(f"Username {username} | verification {creator.get('id', 'unverified')}")
                print(f"{source} {author_id} | {name or 'unnamed'} | {classification} | "
                      f"{profile['content_count']} content | {profile['resolved_seller_count']} resolved sellers")
                print("  " + "; ".join(profile["classification_evidence"]))
            print("Classification distribution | " + " | ".join(f"{key} {count}" for key, count in sorted(counts.items())))
            return 0
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
    if args.command == "compare-extractions":
        from food_discovery.extraction.comparison import compare, print_comparison
        import json
        report = compare(args.source, args.source_ids, args.baseline)
        if args.json:
            print(json.dumps(report, ensure_ascii=False))
        else:
            print_comparison(report)
        return 0
    if args.command == "extraction-config":
        from food_discovery.preprocessing.local_whisper import settings
        print("Extraction schema version: 2")
        print("Local Whisper:", settings())
        import os
        print("Automatic native subtitle retrieval:", os.getenv("AUTO_NATIVE_SUBTITLES","false"))
        try:
            from food_discovery.ai.ollama_provider import OllamaSettings, extraction_provider
            if extraction_provider() == "ollama":
                print("AI extraction provider: Ollama", OllamaSettings.from_env())
            else:
                print_extraction_settings(*extraction_settings())
        except ExtractionError as exc:
            parser.exit(1, f"{exc}\n")
        return 0
    if args.command == "collect":
        from food_discovery.collectors.social_media import instagram, tiktok

        adapter = instagram if args.source == "instagram" else tiktok

        if args.resume and (args.dry_run or args.limit is not None):
            collect.error("--resume cannot be used with --dry-run or --limit")
        if args.run_id and not args.resume:
            collect.error("--run-id requires --resume")
        if args.creator is not None:
            from food_discovery.pipelines.creator_collection import (
                collect_creator, creator_plan, preview_creator, print_result,
            )

            try:
                plan = creator_plan(args.source, args.creator, 10 if args.limit is None else args.limit)
                if args.dry_run:
                    preview_creator(plan)
                    return 0
                return print_result(plan, collect_creator(plan))
            except (ValueError, OSError) as exc:
                parser.exit(1, f"{exc}\n")
        if args.source == "youtube":
            collect.error("YouTube collect requires --creator. The existing run command supports query discovery.")
        if args.resume:
            from food_discovery.collectors import apify
            from food_discovery.pipelines.creator_collection import resume_creator

            try:
                reservation_row = apify.load()["runs"].get(args.resume, {})
                if reservation_row.get("creator_id") or apify.creator_reservation_selector(reservation_row):
                    return resume_creator(args.source, args.resume, args.run_id)
                return collect_apify(args.source, reservation=args.resume, run_id=args.run_id)
            except (ValueError, OSError) as exc:
                parser.exit(1, f"{exc}\n")
        from food_discovery.collectors.apify import BudgetUnavailable
        from food_discovery.collectors.social_config import alternative_available, enabled, source_provider

        try:
            provider = source_provider(args.source)
            if provider != "apify":
                from food_discovery.collectors.social_media import instaloader_provider, tiktokapi_provider

                alternative = instaloader_provider if provider == "instaloader" else tiktokapi_provider
                return alternative.collect(args.url, hashtag=args.hashtag, query=args.query,
                                           limit=args.limit, dry_run=args.dry_run)
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
        try:
            if args.source == "tiktok":
                inputs = adapter.actor_input(hashtag=args.hashtag, query=args.query, limit=args.limit, url=args.url)
            else:
                if args.url:
                    collect.error("Apify Instagram discovery supports --hashtag or --query")
                inputs = adapter.actor_input(hashtag=args.hashtag, query=args.query,
                                             limit=adapter.DEFAULT_LIMIT if args.limit is None else args.limit)
        except ValueError as exc:
            collect.error(str(exc))
        try:
            if args.dry_run:
                adapter.preview(inputs)
                return 0
            return collect_apify(args.source, inputs)
        except BudgetUnavailable as exc:
            message = str(exc)
            if (args.source == "tiktok" and args.url and enabled("SOCIAL_AUTO_FALLBACK", False)
                    and enabled("TIKTOKAPI_ENABLED", False) and alternative_available("tiktokapi")):
                from food_discovery.collectors.social_media import tiktokapi_provider

                print(f"Fallback to tiktokapi for the requested URL. {message}.")
                try:
                    return tiktokapi_provider.collect(inputs["postURLs"][0], limit=args.limit)
                except (ValueError, OSError) as fallback_error:
                    parser.exit(1, f"{fallback_error}\n")
            parser.exit(1, f"{message}. An enabled alternative can be selected manually for a public video URL.\n")
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
    if args.command == "reconcile-food":
        import json
        from collections import Counter
        from food_discovery.database.import_artifacts import InvalidBatch
        try:
            from food_discovery.database.reconciliation import preview

            report = preview(args.input, args.platform, args.source_id)
        except ImportError:
            parser.exit(1, "Reconciliation requires a working psycopg installation and libpq. See docs/postgresql_import.md.\n")
        except (InvalidBatch, OSError) as exc:
            parser.exit(1, f"{exc}\n")
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            for row in report:
                old = f"{row.get('existing_seller')} / {row.get('existing_food')}"
                options = ", ".join(f"{c['seller']} / {c['food']}" for c in row.get("candidates", []))
                if "proposed_food" in row:
                    options = f"{row['proposed_seller']} / {row['proposed_food']}"
                evidence = row.get("evidence_counts", {})
                print(f"{row['platform']} {row['source_id']} #{row.get('observation_id', 'new')} "
                      f"{old} => {options} [{row['relationship']}] evidence={evidence}")
            print(dict(Counter(row["relationship"] for row in report)))
        return 0
    if args.command in ("build-batch", "import-db"):
        from food_discovery.database.current_batch import build_current_batch, preview_batch
        from food_discovery.database.import_artifacts import InvalidBatch
        from food_discovery.database.importer import import_batch

        try:
            if args.command == "build-batch":
                print(f"Validated and wrote {build_current_batch()}")
                return 0
            if args.dry_run:
                preview_batch(args.input)
                return 0
            decisions = None
            if args.reconcile_food:
                from food_discovery.database.reconciliation import read_decisions

                decisions = read_decisions(args.reconcile_food)
            counts = import_batch(args.input, preserve_existing=args.preserve_existing, decisions=decisions)
        except ImportError:
            parser.exit(1, "PostgreSQL import requires a working psycopg installation and libpq. See docs/postgresql_import.md.\n")
        except (InvalidBatch, OSError, ValueError, TypeError) as exc:
            parser.exit(1, f"{exc}\n")
        for label, key in [
            ("Imported or updated records", "imported"), ("Unchanged records", "unchanged"),
            ("Removed records", "removed"), ("Retired food observations", "retired"), ("Unresolved mentions in batch", "unresolved"),
            ("Identity conflicts in batch", "conflicts"),
            ("Verified profiles awaiting imported authors", "missing_creator_profiles"), ("Active provider links in database", "active"),
        ]:
            print(f"{label}: {counts[key]}")
        return 0

    if args.command == "compare-names":
        from food_discovery.matching.fuzzy import get_fuzzy_scores
        from food_discovery.matching.lexical import jaccard_similarity, tfidf_similarity
        from food_discovery.matching.normalization import normalize_business_name
        from food_discovery.matching.phonetic import phonetic_match

        a, b = normalize_business_name(args.left), normalize_business_name(args.right)
        print(f"Original name A: {args.left}\nOriginal name B: {args.right}")
        print(f"Normalized name A: {a}\nNormalized name B: {b}")
        print("Exact match:", a == b if a and b else None)
        for label, score in get_fuzzy_scores(a, b).items():
            print(f"{label.replace('_', ' ').capitalize()} similarity: {score}")
        print("Jaccard similarity:", jaccard_similarity(a, b))
        print("Phonetic comparison:", phonetic_match(a, b))
        try:
            print("TF-IDF similarity:", tfidf_similarity(a, b))
        except ModuleNotFoundError as exc:
            if exc.name != "sklearn":
                raise
            print("TF-IDF requires the matching extra.")
        if args.semantic:
            from food_discovery.matching.semantic import semantic_similarity
            try:
                print("Semantic cosine:", semantic_similarity(args.left, args.right))
            except RuntimeError as exc:
                parser.exit(1, f"{exc}\n")
        return 0
    if args.command == "matching-experiment":
        from food_discovery.matching.probabilistic import run_experiment

        rows = run_experiment()
        print(f"Synthetic same-city candidate pairs: {len(rows)}")
        print("Highest and lowest model scores (uncalibrated):")
        for row in rows[:5] + rows[-1:]:
            print(f"{row['record_id_l']}  {row['record_id_r']}  weight={row['match_weight']:.3f}  "
                  f"probability={row['match_probability']:.8f}")
        return 0
    if args.command == "setup-matching-model":
        from food_discovery.matching.semantic import setup_model

        setup_model()
        print("Multilingual model ready in the local cache.")
        return 0
    if args.command == "compare-coordinates":
        from food_discovery.matching.geographic import haversine_distance

        try:
            print("Distance (metres):", haversine_distance(*args.left, *args.right))
        except ValueError as exc:
            parser.error(str(exc))
        return 0
    if args.command == "resolve":
        run_resolution_pipeline()
        return 0

    if args.command == "social-config":
        from food_discovery.collectors.social_config import print_config
        try:
            print_config()
        except ValueError as exc:
            parser.exit(1, f"{exc}\n")
        return 0
    if args.command == "debug-apify":
        from food_discovery.collectors.apify_diagnostics import debug_actor, debug_run

        if args.inspect_results and args.run_id is None:
            apify_debug.error("--inspect-results requires --run-id")
        if args.run_id and any(value is not None for value in (args.creator, args.hashtag, args.query)):
            apify_debug.error("Discovery context requires --actor")
        try:
            if args.run_id is not None:
                return debug_run(args.run_id, inspect_results=args.inspect_results)
            return debug_actor(args.actor, creator=args.creator, hashtag=args.hashtag, query=args.query)
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}\n")
    if args.command == "usage" and args.provider:
        from food_discovery.collectors.apify import report
        try:
            return report(cached_only=args.cached)
        except (ValueError, OSError) as exc:
            parser.exit(1, f"{exc}. Chargeable runs blocked.\n")
    if args.command == "usage":
        if args.cached:
            usage.error("--cached requires --provider apify")
        print_usage_report()
        return 0
    if args.command == "enrich":
        if args.limit is not None and args.limit < 1:
            parser.error("--limit must be positive")
        try:
            run_enrichment_pipeline(limit=args.limit, force=args.force, seller_id=args.seller_id,
                                    retry_unmatched=args.retry_unmatched, provider=args.provider, offline=args.offline)
        except ValueError as exc:
            parser.exit(1, f"{exc}\n")
        return 0
    if args.command == "debug-enrichment":
        try:
            debug_enrichment(args.seller_id, args.provider)
        except (PlacesError, ValueError, FileNotFoundError) as exc:
            parser.exit(1, f"{exc}\n")
        return 0
    if args.command == "place-details":
        try:
            show_seller_details(args.seller_id, args.provider)
        except (PlacesError, ValueError, FileNotFoundError) as exc:
            parser.exit(1, f"{exc}\n")
        return 0

    inventories = load_inventories()

    if args.command == "status":
        for file in inventories:
            print(f"OK  {file}")

    elif args.command == "validate":
        validate_inventories(inventories)

    elif args.command == "generate" and args.source == "instagram":
        for hashtag in generate_instagram_hashtags(inventories, args.mode):
            print(hashtag)

    elif args.command == "generate":

        if args.mode == "broad":
            queries = generate_broad_queries(inventories)

        elif args.mode == "food":
            queries = generate_food_queries(inventories)

        elif args.mode == "seller":
            queries = generate_seller_queries(inventories)

        print(f"Total queries: {len(queries)}")

        videos = collect_youtube(queries[:3])
        save_results(videos)

    elif args.command == "process":
        process_source(args.source)

    elif args.command == "extract":
        try:
            run_extraction_pipeline(
                args.source,
                force=args.force,
                source_ids=args.source_ids,
                upgrade_schema=args.upgrade_schema,
                dry_run=args.dry_run,
                batch_size=args.batch_size
            )
        except ExtractionError as exc:
            parser.exit(1, f"{exc}\n")

    elif args.command == "map":
        run_mapping_pipeline(args.source)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
