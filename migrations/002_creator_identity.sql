BEGIN;

CREATE TABLE creators (
    id text PRIMARY KEY CHECK (id <> ''),
    display_name text NOT NULL CHECK (btrim(display_name) <> ''),
    classification text CHECK (classification IN (
        'food_influencer', 'restaurant', 'home_seller', 'food_media',
        'lifestyle_creator', 'individual', 'unknown'
    ))
);

CREATE TABLE creator_profiles (
    platform_id text,
    external_id text,
    creator_id text NOT NULL REFERENCES creators,
    PRIMARY KEY (platform_id, external_id),
    FOREIGN KEY (platform_id, external_id) REFERENCES content_authors
);

CREATE INDEX creator_profiles_creator_idx ON creator_profiles (creator_id);

COMMIT;
