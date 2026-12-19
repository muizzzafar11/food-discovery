"""Execute explicitly selected stages through their normal CLI entry points."""
from pathlib import Path

from food_discovery.database.freshness import mapping_state


def run_pipeline(args, dispatch):
    source = args.source
    if args.collect and source != "youtube" and not args.query:
        raise ValueError("Social collection requires --query")
    stages = []
    def stage(command, enabled=True, reason="", impact="local"):
        stages.append((command, enabled, reason, impact))
    if source == "youtube":
        stage(["generate","--mode",args.mode],args.collect,"requires --collect","YouTube API quota")
    else:
        stage(["collect","--source",source,"--query",args.query or ""],args.collect,"requires --collect","provider collection")
    stage(["process","--source",source])
    stage(["transcribe","--source",source,"--method",args.transcribe or "native"],args.transcribe,"requires --transcribe","subtitle access or local model")
    stage(["extract","--source",source,"--batch-size",str(args.batch_size)],args.extract,"requires --extract","Codex usage")
    stage(["map","--source",source])
    for cmd in ("resolve","discover-creators","resolve-creators","review-duplicates"):
        stage([cmd])
    stage(["enrich","--offline"],not args.enrich,"live enrichment selected")
    stage(["enrich"],args.enrich,"requires --enrich","provider credits")
    stage(["build-batch"],args.build_batch or args.import_db,"requires --build-batch")
    stage(["import-db","--input","data/batches/current.json","--preserve-existing"],args.import_db,"requires --import-db","PostgreSQL write")
    stage(["quality","--source",source])
    for cmd, enabled, reason, impact in stages:
        if not enabled:
            print("Skip",cmd[0],reason)
            continue
        print("Plan" if args.dry_run else "Run", " ".join(cmd), f"({impact})")
        if args.dry_run:
            continue
        if cmd[0] == "map":
            from food_discovery.database.freshness import extraction_pending
            if extraction_pending(Path("data"), source):
                raise ValueError("Changed or new extraction inputs. Select --extract before downstream processing.")
            extracted = Path(f"data/extracted/{source}.json")
            if not extracted.exists():
                raise ValueError("Missing extraction. Select --extract to create it.")
        if cmd[0] == "resolve":
            for path in Path("data/extracted").glob("*.json"):
                if path.stem not in ("youtube","instagram","tiktok"):
                    continue
                if mapping_state(path,Path("data/mapped")/path.name) != "current":
                    raise ValueError(f"Stale mapping for {path.stem}. Map that source first.")
        if status := dispatch(cmd):
            return status
    return 0
