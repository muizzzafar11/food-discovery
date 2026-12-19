"""Keep reported price evidence separate from contextual search metadata."""

def amount_basis(price):
    context = price["context"]
    if context in {"estimate", "ambiguous"}:
        return context
    if price["kind"] == "discount_percent":
        # A spoken percentage is a direct claim even if the transcript is automatic.
        return context
    automatic = [e for e in price["evidence"] if e.get("quality") == "automatically_transcribed"]
    if automatic and len(automatic) == len(price["evidence"]):
        # Without a matching written amount, treat an automatic transcript as interpreted.
        return "interpreted"
    return context


def currency_context(db, mention_id, price):
    """Infer CAD from a resolved and addressed Canadian branch."""
    if mention_id is None or price.get("currency") or price["kind"] == "discount_percent":
        return {}
    row = db.execute("""
        WITH RECURSIVE ancestry AS (
            SELECT g.id,g.parent_id FROM seller_mentions m
            JOIN seller_locations b ON (b.id,b.seller_id)=(m.seller_location_id,m.seller_id)
            JOIN geographies g ON g.id=b.geography_id
            WHERE m.id=%s AND NOT m.identity_conflict AND m.reported_address IS NOT NULL
                  AND b.address_key IS NOT NULL
            UNION
            SELECT g.id,g.parent_id FROM geographies g JOIN ancestry a ON a.parent_id=g.id
        )
        SELECT EXISTS(SELECT FROM ancestry WHERE id='ca') AS canadian
    """, (mention_id,)).fetchone()
    if row["canadian"]:
        return {"inferred_currency": "CAD", "currency_basis": "resolved_canadian_branch"}
    return {}
