BEGIN;
ALTER TABLE food_observations ADD COLUMN retired_at timestamptz,
    ADD COLUMN reconciliation jsonb,
    ADD CONSTRAINT food_reconciliation_required CHECK (retired_at IS NULL OR reconciliation IS NOT NULL);
CREATE VIEW active_food_observations AS
    SELECT * FROM food_observations WHERE retired_at IS NULL;
CREATE INDEX active_food_observations_food_idx ON food_observations (food_id, source_content_id)
    WHERE retired_at IS NULL;
ALTER TABLE food_prices
    ADD COLUMN inferred_currency text CHECK (inferred_currency ~ '^[A-Z]{3}$'),
    ADD COLUMN currency_basis text,
    ADD COLUMN amount_basis text CHECK (amount_basis IN
        ('reported','advertised','interpreted','estimate','computed','ambiguous')),
    ADD CONSTRAINT inferred_currency_context CHECK (
        (inferred_currency IS NULL AND currency_basis IS NULL) OR
        (inferred_currency IS NOT NULL AND currency_basis IS NOT NULL
         AND currency IS NULL AND kind <> 'discount_percent'));
ALTER TABLE food_ratings DROP CONSTRAINT food_ratings_observation_id_fkey,
    ADD FOREIGN KEY (observation_id) REFERENCES food_observations (observation_id);
ALTER TABLE food_prices DROP CONSTRAINT food_prices_observation_id_fkey,
    ADD FOREIGN KEY (observation_id) REFERENCES food_observations (observation_id);
ALTER TABLE food_claims DROP CONSTRAINT food_claims_observation_id_fkey,
    ADD FOREIGN KEY (observation_id) REFERENCES food_observations (observation_id);
CREATE TABLE source_account_mentions (
    source_content_id bigint REFERENCES source_content,
    evidence_hash text,
    evidence jsonb NOT NULL CHECK (jsonb_typeof(evidence) = 'object'),
    PRIMARY KEY (source_content_id,evidence_hash)
);
COMMIT;
