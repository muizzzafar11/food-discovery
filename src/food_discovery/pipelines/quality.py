"""Offline descriptive counts, with artifact presence and dependency state."""
from collections import Counter
from pathlib import Path

from food_discovery.database.freshness import extraction_pending, mapping_state, processing_state
from food_discovery.discovery.creator_inventory import SOURCES, load_manual, profile_metadata, read_optional
from food_discovery.discovery.review_duplicates import inspect_reviews
from food_discovery.enrichment.associations import active_providers, migrate_seller, projection
from food_discovery.extraction.comparison import metrics, observations
from food_discovery.pipelines.transcription_pipeline import subtitle_metadata
from food_discovery.preprocessing.account_mentions import candidate_accounts
from food_discovery.database.price_context import amount_basis


def quality(source=None, data=Path("data")):
    files = {}
    def load(name):
        path = data / (name+".json")
        doc = read_optional(path, None)
        files[str(path)] = "missing" if doc is None else "present"
        if doc is not None:
            arrays = [v for v in doc.values() if isinstance(v,list)]
            if arrays and not any(arrays):
                files[str(path)] = "empty"
        return doc

    report = {}
    stale_sources = []
    for platform in SOURCES:
        raw, processed, transcribed, extracted, mapped = [load(f"{k}/{platform}") for k in
                                                          ("raw","processed","transcripts","extracted","mapped")]
        state = mapping_state(data/"extracted"/f"{platform}.json", data/"mapped"/f"{platform}.json")
        if state != "current" and (mapped or extracted):
            stale_sources.append(platform)
        if source and platform != source:
            continue
        row = dict(processing_state=processing_state(data,platform),pending_extraction_inputs=extraction_pending(data,platform), mapping_state=state, collection=None, transcription=None, extraction=None, mapping=None)
        report[platform] = row
        if raw is not None:
            videos = raw["videos"]
            ids = [profile_metadata(platform,v)[0] for v in videos]
            row["collection"] = dict(raw=len(videos), duplicate_ids=len(ids)-len(set(ids)),
                                     missing_author=sum(not profile_metadata(platform,v)[1] for v in videos),
                                     missing_publication=sum(not profile_metadata(platform,v)[4] for v in videos),
                                     missing_description=sum(not (v.get("description") or v.get("snippet",{}).get("description")) for v in videos),
                                     native_metadata=sum(bool(subtitle_metadata(platform,v)) for v in videos))
            if transcribed is not None:
                valid_ids = set(ids)
                records = [v for v in transcribed["videos"] if v["source_id"] in valid_ids]
                row["transcription"] = dict(success=len(records),methods=Counter(v["method"] for v in records),
                                            missing=len(valid_ids)-len(records),coverage_denominator=len(valid_ids),
                                            coverage_percent=round(100*len(records)/len(valid_ids),2) if valid_ids else None)
        for stage, key, count_key in (("failed/transcription","failures","transcription_failures"),
                                     ("failed/extraction","failures","validation_failures"),
                                     ("warnings/extraction","warnings","recovered_optional_fields")):
            doc = load(f"{stage}/{platform}")
            row[count_key] = None if doc is None else sum(
                len(v.get("rating_issues",[])) + len(v.get("handle_issues",[])) if key=="warnings" else
                int(v.get("kind")=="validation" if stage=="failed/extraction" else v.get("status")=="failed")
                for v in doc[key])
        if processed is not None or raw is not None:
            provider_rows = {v["source_id"]: v for v in (processed or {}).get("videos", [])}
            provider_rows.update({v["source_id"]: v for v in (raw or {}).get("videos", []) if "source_id" in v})
            row["structured_account_candidates"] = [
                {"source_id": source_id, **candidate}
                for source_id, v in provider_rows.items() for candidate in candidate_accounts(platform, v)
            ]
        if extracted is not None:
            videos = extracted["videos"]
            counts = Counter()
            for v in videos:
                counts.update(metrics(v,extracted.get("provenance",{}).get(v["source_id"],{})))
            legacy = sum(v.get("schema_version",1)==1 for v in videos)
            counts.update(success=len(videos),legacy=legacy,pending_upgrade=legacy,
                          caption_only=len(videos)-counts["transcript_used"],
                          missing_food_evidence=sum(not isinstance(f,dict) or not f.get("evidence")
                                                    for v in videos for _,f in observations(v)))
            row["extraction"] = counts
            baseline = load(f"baselines/extraction/{platform}")
            row["caption_baseline_records"] = None if baseline is None else len(baseline["videos"])
            dishes = [f for v in videos for _, f in observations(v) if isinstance(f, dict)]
            prices = [p for f in dishes for p in f["prices"]]
            ratings = [r for f in dishes for r in f["ratings"]]
            row["rating_evidence"] = dict(known_scale=sum(r["scale"] is not None for r in ratings),
                                          unknown_scale=sum(r["scale"] is None for r in ratings),
                                          reviewers=Counter(r["reviewer"] for r in ratings))
            row["price_evidence"] = dict(reported_currency=sum(bool(p["currency"]) for p in prices),
                                         no_reported_currency=sum(not p["currency"] for p in prices),
                                         currency_inference=None,
                                         amount_basis=Counter(amount_basis(p) for p in prices))
        if mapped is not None:
            mapped_foods = [f for v in mapped["videos"] for sub in
                            [v.get("mapped_unassigned_food_items",[]),*(s["mapped_food_items"] for s in v["sellers"])] for f in sub]
            mapped_count = sum(bool(f.get("category_id")) for f in mapped_foods)
            row["mapping"] = dict(state=state,total=len(mapped_foods),mapped=mapped_count,
                                  mapped_percent=round(100*mapped_count/len(mapped_foods),2) if mapped_foods else None,
                                  ratings=Counter("mapped" if f.get("category_id") else "unmapped"
                                                  for f in mapped_foods for _ in f.get("ratings", [])),
                                  unmatched=Counter(f["raw_name"] for f in mapped_foods
                                                    if f.get("match_type") == "unmatched"),
                                  types=Counter(f.get("match_reason",f.get("match_type","unknown")) for f in mapped_foods))
    resolved, enriched = load("resolved/sellers"), load("enriched/sellers")
    discovered, candidates = load("creators/discovered"), load("creators/candidates")
    def relevant(seller):
        return not source or any(r["source"]==source for r in seller["source_references"])
    agg = dict(upstream_mapping_issues=stale_sources,
               database_evidence=dict(active_observations=None, historical_observations=None,
                                      pending_reconciliation=None, contextual_currency=None))
    if resolved is not None:
        sellers = [s for s in resolved["sellers"] if relevant(s)]
        unresolved = [m for m in resolved["unresolved_sellers"] if not source or m["source"]==source]
        agg["resolution_snapshot"] = dict(resolved=len(sellers),
                                          candidate_groups=sum(bool(set(c["sellers"]) & {s["seller_id"] for s in sellers})
                                                               for c in resolved.get("identity_candidates", [])) if "identity_candidates" in resolved else None,unresolved_mentions=len(unresolved),
                                          branch_addresses=sum(len(s["addresses"]) for s in sellers),
                                          cross_platform=sum(len({r["source"] for r in s["source_references"]})>1 for s in sellers))
    if enriched is not None:
        active, historical = Counter(), Counter()
        for seller in enriched["sellers"]:
            if relevant(seller):
                migrate_seller(seller)
                active[projection(seller["provider_results"],active_providers())["status"]] += 1
                for results in [seller["provider_results"],*(h["provider_results"] for h in seller.get("provider_history",[]))]:
                    historical.update(f"{p}/{r['status']}" for p,r in results.items())
        retired = enriched.get("retired_provider_results", {})
        agg["enrichment_snapshot"] = dict(active=active,provider_records=historical,
                                          retired_groups_all_sources=len(retired),
                                          missing_active_ids=sum(not projection(s["provider_results"],active_providers()).get("external_id")
                                                                 for s in enriched["sellers"] if relevant(s)),
                                          resolution_timestamp_matches=bool(resolved and resolved["resolved_at"]==enriched.get("resolved_at")))
    manual = load_manual()
    if discovered is not None:
        profiles = [p for p in discovered["profiles"] if not source or p["source"]==source]
        agg["creator_snapshot"] = dict(profiles=len(profiles),classification=Counter(p["effective_classification"] for p in profiles),
                                        opted_in=sum(p["monitoring_enabled"] and not p["excluded"] for p in profiles),
                                        verified=sum(any(not source or p["source"]==source for p in c["profiles"]) for c in manual["creators"]))
    if candidates is not None:
        agg["creator_decisions"] = {k:sum(any(not source or p["source"]==source for p in r["profiles"]) for r in candidates[k])
                                    for k in ("candidates","rejected_matches")}
    duplicates = inspect_reviews(data,source)
    agg["review_groups"] = dict(pairs=Counter(p["status"] for p in duplicates["pairs"]),confirmed=duplicates["confirmed_groups"])
    return dict(sources=report, snapshots=agg, artifacts=files)


def print_quality(report):
    for source, sections in report["sources"].items():
        print(source)
        for name, values in sections.items():
            print(f"  {name}: {values if values is not None else 'unavailable (missing artifact)'}")
    print("Downstream snapshots")
    for name, values in report["snapshots"].items():
        print(f"  {name}: {values}")
    print("Source files")
    for path, state in report["artifacts"].items():
        print(f"  {state:8} {path}")
