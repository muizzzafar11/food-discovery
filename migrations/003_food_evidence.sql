BEGIN;
ALTER TABLE seller_mentions ADD COLUMN business_handles text[] NOT NULL DEFAULT '{}',
    ADD COLUMN claims jsonb NOT NULL DEFAULT '[]';
ALTER TABLE food_observations
    ADD COLUMN observation_id bigint GENERATED ALWAYS AS IDENTITY UNIQUE,
    ADD COLUMN observation_hash text,
    ADD COLUMN schema_version smallint NOT NULL DEFAULT 1 CHECK (schema_version IN (1,2)),
    ADD COLUMN description text,
    ADD COLUMN quantity numeric CHECK (quantity > 0),
    ADD COLUMN unit text,
    ADD COLUMN quantity_basis text CHECK (quantity_basis IN ('explicit','inferred','unknown')),
    ADD COLUMN uncertainty text,
    ADD COLUMN evidence jsonb NOT NULL DEFAULT '[]' CHECK (jsonb_typeof(evidence) = 'array');
CREATE TABLE food_ratings (
    observation_id bigint REFERENCES food_observations(observation_id) ON DELETE CASCADE,
    claim_key text,
    score numeric NOT NULL CHECK (score >= 0),
    scale numeric CHECK (scale > 0 AND score <= scale),
    reviewer text NOT NULL CHECK (reviewer IN ('creator','guest','unidentified','public_aggregate')),
    label text,
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'array'),
    PRIMARY KEY (observation_id, claim_key)
);
CREATE TABLE food_prices (
    observation_id bigint REFERENCES food_observations(observation_id) ON DELETE CASCADE,
    claim_key text,
    amount numeric NOT NULL CHECK (amount >= 0),
    kind text NOT NULL CHECK (kind IN ('item','bundle','meal','regular','sale','promotion','discount_amount','discount_percent')),
    currency text CHECK (currency ~ '^[A-Z]{3}$'),
    context text NOT NULL CHECK (context IN ('reported','advertised','estimate','ambiguous')),
    quantity numeric CHECK (quantity > 0),
    unit text,
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'array'),
    PRIMARY KEY (observation_id, claim_key),
    CHECK (kind <> 'discount_percent' OR (amount <= 100 AND currency IS NULL))
);
CREATE TABLE food_claims (
    observation_id bigint REFERENCES food_observations(observation_id) ON DELETE CASCADE,
    claim_key text,
    kind text NOT NULL CHECK (kind IN ('dietary','nutrition','certification','ingredient')),
    statement text NOT NULL,
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'array'),
    PRIMARY KEY (observation_id, claim_key)
);
CREATE TABLE review_group_members (
    source_content_id bigint PRIMARY KEY REFERENCES source_content(id),
    group_id text NOT NULL,
    evidence text NOT NULL CHECK (length(trim(evidence)) > 0)
);
CREATE INDEX review_group_members_group_idx ON review_group_members(group_id);
COMMIT;
