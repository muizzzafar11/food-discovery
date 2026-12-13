
import argparse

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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="food-discovery")

    commands = parser.add_subparsers(dest="command", required=True)

    commands.add_parser("status")
    commands.add_parser("validate")
    commands.add_parser("process", help="Process collected data")
    commands.add_parser("map", help="Map extracted data to inventories")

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

    args = parser.parse_args(argv)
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
