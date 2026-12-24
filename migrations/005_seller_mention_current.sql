BEGIN;

-- Legacy rows stay unknown until the source participates in a successful import.
ALTER TABLE seller_mentions ADD COLUMN is_current boolean;
COMMENT ON COLUMN seller_mentions.is_current IS
    'Membership in the last successfully imported projection for this source. NULL means unclassified legacy data.';
CREATE VIEW current_seller_mentions AS
    SELECT * FROM seller_mentions WHERE is_current IS TRUE;

COMMIT;
