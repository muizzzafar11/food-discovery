
import argparse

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
    generate_seller_queries
)
from food_discovery.pipelines.collection_pipeline import (
    collect_youtube,
    save_results
)
from food_discovery.pipelines.processing_pipeline import process_youtube
from food_discovery.pipelines.extraction_pipeline import run_extraction_pipeline
from food_discovery.pipelines.mapping_pipeline import run_mapping_pipeline
from food_discovery.pipelines.resolution_pipeline import run_resolution_pipeline


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="food-discovery")

    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("status")
    commands.add_parser("validate")
    commands.add_parser("process", help="Process collected data")
    commands.add_parser("map", help="Map extracted data to inventories")

    commands.add_parser("resolve", help="Resolve seller entities across mapped sources")

    commands.add_parser("usage", help="Show current API usage and cutoffs")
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

    generate.add_argument(
        "--mode",
        choices=["broad", "food", "seller"],
        default="broad"
    )

    extract = commands.add_parser(
        "extract", help="Extract food information using AI"
    )

    extract.add_argument("--batch-size", type=int, default=20)
    extract.add_argument("--force", action="store_true")
    extract.add_argument("--source-ids", nargs="+")

    run = commands.add_parser(
        "run", help="Run the complete discovery pipeline"
    )

    run.add_argument(
        "--mode",
        choices=["broad", "food", "seller"],
        default="broad"
    )

    run.add_argument("--batch-size", type=int, default=20)

    run.add_argument("--enrich", action="store_true", help="Enrich sellers after resolution")

    args = parser.parse_args(argv)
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
        print("TF-IDF similarity:", tfidf_similarity(a, b))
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

    if args.command == "usage":
        print_usage_report()
        return 0
    if args.command == "enrich":
        if args.limit is not None and args.limit < 1:
            parser.error("--limit must be positive")
        try:
            run_enrichment_pipeline(limit=args.limit, force=args.force, seller_id=args.seller_id,
                                    retry_unmatched=args.retry_unmatched, provider=args.provider)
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

    elif args.command in ("generate", "run"):

        if args.mode == "broad":
            queries = generate_broad_queries(inventories)

        elif args.mode == "food":
            queries = generate_food_queries(inventories)

        elif args.mode == "seller":
            queries = generate_seller_queries(inventories)

        print(f"Total queries: {len(queries)}")

        videos = collect_youtube(queries[:3])
        save_results(videos)

        if args.command == "run":
            process_youtube()

            run_extraction_pipeline(
                "youtube",
                batch_size=args.batch_size
            )

            run_mapping_pipeline("youtube")
            run_resolution_pipeline()
            if args.enrich:
                run_enrichment_pipeline()

    elif args.command == "process":
        process_youtube()

    elif args.command == "extract":
        run_extraction_pipeline(
            "youtube",
            force=args.force,
            source_ids=args.source_ids,
            batch_size=args.batch_size
        )

    elif args.command == "map":
        run_mapping_pipeline("youtube")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
