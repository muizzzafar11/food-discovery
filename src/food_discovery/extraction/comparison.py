"""Compare saved extraction evidence without invoking a provider."""
from collections import Counter, defaultdict
from pathlib import Path

from food_discovery.pipelines.extraction_pipeline import read_records


def observations(video):
    for seller in video.get("sellers", []):
        for food in seller.get("food_items", []):
            yield (seller.get("name"), seller.get("address")), food
    for food in video.get("unassigned_food_items", []):
        yield None, food


def metrics(video, provenance):
    sellers = video.get("sellers", [])
    dishes = [f if isinstance(f, dict) else {} for _, f in observations(video)]
    return dict(identified_seller_videos=int(any(s.get("name") for s in sellers)), seller_mentions=len(sellers),
                foods=len(dishes), seller_prices=sum(s.get("price") is not None for s in sellers), overall_ratings=sum(s.get("rating") is not None for s in sellers),
                dish_ratings=sum(len(f.get("ratings", [])) for f in dishes),
                prices=sum(len(f.get("prices", [])) for f in dishes),
                dietary=sum(len(s.get("dietary_attributes", [])) for s in sellers) +
                sum(len(f.get("claims", [])) for f in dishes), events=len(video.get("events", [])),
                unassigned=len(video.get("unassigned_food_items", [])),
                needs_more_information=int(video.get("needs_more_information", False)),
                transcript_used=int(provenance.get("transcript_used", False)))


def difference(before, after):
    groups = defaultdict(lambda: ([], []))
    for side, video in enumerate((before, after)):
        for seller, food in observations(video):
            item = food if isinstance(food, dict) else {"name": food}
            groups[seller, item["name"]][side].append(item)
    changes = []
    for (seller, name), (old, new) in groups.items():
        for item in old.copy():
            if item in new:
                old.remove(item)
                new.remove(item)
                changes.append(dict(status="unchanged", seller=seller, name=name))
        if len(old) == len(new) == 1:
            changes.append(dict(status="modified", seller=seller, before=old[0], after=new[0]))
        else:
            changes.extend(dict(status="removed", seller=seller, before=item) for item in old)
            changes.extend(dict(status="added", seller=seller, after=item) for item in new)
    return changes


def compare(source, ids=None, baseline=None):
    paths = [baseline or Path(f"data/baselines/extraction/{source}.json"), Path(f"data/extracted/{source}.json")]
    (old_doc, old), (new_doc, new) = [read_records(p, source, optional=True) for p in paths]
    keys = set(ids) if ids else old.keys() | new.keys()
    common = sorted(keys & old.keys() & new.keys())
    totals = [Counter(), Counter()]
    rows = []
    for key in common:
        pair = [metrics(row[key], doc.get("provenance", {}).get(key, {})) for doc, row in ((old_doc, old),(new_doc,new))]
        for total, values in zip(totals, pair):
            total.update(values)
        sellers = [Counter((s.get("name"), s.get("address")) for s in row[key]["sellers"]) for row in (old,new)]
        rows.append(dict(source_id=key, before=pair[0], after=pair[1], foods=difference(old[key],new[key]),
                         added_sellers=list((sellers[1]-sellers[0]).elements()),
                         lost_sellers=list((sellers[0]-sellers[1]).elements())))
    return dict(source=source, artifacts=[dict(path=str(p), exists=p.exists()) for p in paths], comparable=len(common),
                missing_baseline=sorted(keys-old.keys()), missing_current=sorted(keys-new.keys()),
                before=totals[0], after=totals[1], token_usage=None,
                additions_and_removals={
                    "new_seller_mentions":sum(len(r["added_sellers"]) for r in rows),
                    "lost_seller_mentions":sum(len(r["lost_sellers"]) for r in rows),
                    **Counter(f["status"]+"_food_observations" for r in rows for f in r["foods"])},
                videos=rows)


def print_comparison(report):
    print(f"{report['source']} | {report['comparable']} comparable videos")
    for side in ("baseline","current"):
        print(f"Missing {side}: {', '.join(report['missing_'+side]) or 'none'}")
    for metric, value in report["before"].items():
        print(f"  {metric}: {value} → {report['after'][metric]}")
    print("Historical token measurements unavailable")
    for row in report["videos"]:
        changes = Counter(f["status"] for f in row["foods"])
        print(f"{row['source_id']} | {dict(changes)}")
        for key in ("added_sellers","lost_sellers"):
            if row[key]:
                print(f"  {key}: {row[key]}")
        for change in row["foods"]:
            if change["status"] != "unchanged":
                print(" ",change)
