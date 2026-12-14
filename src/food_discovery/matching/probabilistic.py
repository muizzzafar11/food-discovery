"""Synthetic Fellegi–Sunter linkage using Splink and an in-memory DuckDB database.
The experiment estimates agreement frequencies from two small fictional inventories.
Blocking reduces quadratic pair generation. Weights are log odds and probabilities
are conditional on the fitted model, unsuitable for production identity decisions.
"""

from random import Random


def synthetic_records() -> tuple[list[dict], list[dict]]:
    """Build two repeatable sources with 48 shared entities, branch collisions and missing fields."""
    rng = Random(19)
    brands = ["Copper", "Willow", "Amber", "Crimson", "Birch", "Marble", "Indigo", "Cobalt"]
    trades = ["Spoon", "Bakery", "Kitchen", "Bowl", "Garden"]
    left, right = [], []
    for i in range(80):
        row = dict(record_id=f"L{i}", name=f"{rng.choice(brands)} {rng.choice(trades)}",
                   city=f"Demo City {i % 8}", province=f"Region {i % 2}",
                   postal_code=f"Zone {rng.randrange(24)}", street_number=str(rng.randrange(1, 30)),
                   street_name=f"{rng.choice(brands)} Lane", phone=f"demo-phone-{i}")
        if i < 64:
            left.append(row)
        if i >= 16:
            other = dict(row, record_id=f"R{i}")
            if i % 4 == 0:
                other["name"] = row["name"][:-1]
            if i % 13 == 0:
                other["name"] = "Renamed Pantry"
            for field in ("postal_code", "street_number", "street_name", "phone"):
                draw = rng.random()
                if draw < 0.12:
                    other[field] = None
                elif draw < 0.20:
                    other[field] = "changed"
            right.append(other)
    return left, right


def run_experiment() -> list[dict]:
    """Estimate chance agreement and EM match parameters, then score same-city pairs.
    The synthetic generator supplies the prior overlap. IDs are used only for reporting.
    """
    import duckdb
    from splink import DuckDBAPI, Linker, SettingsCreator, block_on
    from splink.comparison_library import ExactMatch, LevenshteinAtThresholds

    left, right = synthetic_records()
    comparisons = [LevenshteinAtThresholds("name", [1])]
    comparisons.extend(ExactMatch(field) for field in ("postal_code", "street_number", "street_name", "phone"))
    rule = block_on("city")
    settings = SettingsCreator(link_type="link_only", unique_id_column_name="record_id",
                               probability_two_random_records_match=48 / (len(left) * len(right)),
                               comparisons=comparisons, blocking_rules_to_generate_predictions=[rule])
    with duckdb.connect(":memory:") as connection:
        db = DuckDBAPI(connection)
        tables = [db.register(left, dataset_display_name="catalog_a"),
                  db.register(right, dataset_display_name="catalog_b")]
        linker = Linker(tables, settings)
        linker.training.estimate_u_using_random_sampling(max_pairs=len(left) * len(right), seed=19)
        linker.training.estimate_parameters_using_expectation_maximisation(rule)
        rows = linker.inference.predict().as_record_list()
    fields = ("record_id_l", "record_id_r", "match_weight", "match_probability")
    return sorted(({k: row[k] for k in fields} for row in rows),
                  key=lambda row: (-row["match_probability"], row["record_id_l"], row["record_id_r"]))
