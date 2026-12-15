BEGIN;

CREATE TABLE source_platforms (
    id text PRIMARY KEY,
    name text NOT NULL,
    enabled boolean NOT NULL
);

CREATE TABLE geographies (
    id text PRIMARY KEY,
    name text NOT NULL,
    kind text NOT NULL,
    parent_id text REFERENCES geographies DEFERRABLE INITIALLY DEFERRED,
    active_for_discovery boolean NOT NULL,
    CHECK (id <> parent_id)
);
CREATE INDEX geographies_parent_idx ON geographies (parent_id);

CREATE TABLE seller_types (
    id text PRIMARY KEY,
    name text NOT NULL,
    parent_id text REFERENCES seller_types DEFERRABLE INITIALLY DEFERRED,
    CHECK (id <> parent_id)
);

CREATE TABLE food_categories (
    id text PRIMARY KEY,
    name text NOT NULL
);

CREATE TABLE food_items (
    id text PRIMARY KEY,
    name text NOT NULL,
    category_id text NOT NULL REFERENCES food_categories,
    parent_id text,
    status text NOT NULL,
    UNIQUE (id, category_id),
    FOREIGN KEY (parent_id, category_id) REFERENCES food_items (id, category_id)
        DEFERRABLE INITIALLY DEFERRED,
    CHECK (id <> parent_id)
);

CREATE TABLE content_authors (
    platform_id text REFERENCES source_platforms,
    external_id text,
    name text,
    PRIMARY KEY (platform_id, external_id)
);

CREATE TABLE source_content (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    platform_id text NOT NULL REFERENCES source_platforms,
    external_id text NOT NULL,
    author_external_id text,
    url text NOT NULL,
    title text,
    content_type text,
    published_at timestamptz,
    published_on date,
    UNIQUE (platform_id, external_id),
    FOREIGN KEY (platform_id, author_external_id) REFERENCES content_authors,
    CHECK (published_at IS NULL OR published_on IS NULL)
);

CREATE TABLE sellers (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    normalized_name text NOT NULL
);

CREATE TABLE seller_locations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    seller_id uuid NOT NULL REFERENCES sellers,
    geography_id text NOT NULL REFERENCES geographies,
    address text NOT NULL,
    address_key text NOT NULL,
    UNIQUE (seller_id, geography_id, address_key),
    UNIQUE (id, seller_id)
);
CREATE INDEX seller_locations_address_idx ON seller_locations (geography_id, address_key);

CREATE TABLE resolver_seller_links (
    resolver_id uuid PRIMARY KEY,
    seller_id uuid REFERENCES sellers
);
CREATE INDEX resolver_seller_links_seller_idx ON resolver_seller_links (seller_id);

CREATE TABLE seller_mentions (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_content_id bigint NOT NULL REFERENCES source_content,
    position integer NOT NULL CHECK (position >= 0),
    seller_id uuid REFERENCES sellers,
    seller_location_id uuid,
    geography_id text REFERENCES geographies,
    seller_type_id text REFERENCES seller_types,
    reported_name text,
    reported_type text,
    reported_city text,
    reported_address text,
    cuisine text,
    price numeric,
    currency text,
    rating numeric,
    rating_scale numeric,
    dietary_evidence jsonb,
    identity_conflict boolean NOT NULL,
    conflicting_resolver_id uuid,
    UNIQUE (source_content_id, position),
    UNIQUE (id, source_content_id),
    FOREIGN KEY (seller_location_id, seller_id) REFERENCES seller_locations (id, seller_id),
    CHECK (seller_location_id IS NULL OR seller_id IS NOT NULL)
);
CREATE INDEX seller_mentions_geography_idx ON seller_mentions (geography_id);
CREATE INDEX seller_mentions_seller_idx ON seller_mentions (seller_id);
CREATE INDEX seller_mentions_branch_idx ON seller_mentions (seller_location_id);

CREATE TABLE food_observations (
    source_content_id bigint REFERENCES source_content,
    position integer CHECK (position >= 0),
    seller_mention_id bigint,
    reported_name text NOT NULL,
    food_id text REFERENCES food_items,
    category_id text REFERENCES food_categories,
    PRIMARY KEY (source_content_id, position),
    FOREIGN KEY (seller_mention_id, source_content_id) REFERENCES seller_mentions (id, source_content_id),
    FOREIGN KEY (food_id, category_id) REFERENCES food_items (id, category_id)
);
CREATE INDEX food_observations_food_idx ON food_observations (food_id, source_content_id);
CREATE INDEX food_observations_mention_idx ON food_observations (seller_mention_id);

CREATE TABLE content_events (
    source_content_id bigint REFERENCES source_content,
    position integer CHECK (position >= 0),
    reported_name text,
    reported_date text,
    occurred_on date,
    occurred_at timestamptz,
    reported_location text,
    geography_id text REFERENCES geographies,
    rating numeric,
    rating_scale numeric,
    PRIMARY KEY (source_content_id, position),
    CHECK (occurred_on IS NULL OR occurred_at IS NULL)
);

CREATE TABLE provider_lookups (
    resolver_id uuid REFERENCES resolver_seller_links,
    provider text,
    checked_at timestamptz,
    outcome text NOT NULL CHECK (outcome IN (
        'matched', 'probable_match', 'ambiguous', 'unmatched', 'quota_exhausted', 'provider_error'
    )),
    confidence text CHECK (confidence IN ('high', 'medium')),
    external_id text,
    candidate_ids text[] NOT NULL,
    seller_location_id uuid REFERENCES seller_locations,
    PRIMARY KEY (resolver_id, provider, checked_at)
);
CREATE INDEX provider_lookups_branch_idx ON provider_lookups (seller_location_id, provider, checked_at DESC);

CREATE TABLE location_provider_links (
    seller_location_id uuid REFERENCES seller_locations,
    provider text,
    external_id text NOT NULL,
    resolver_id uuid NOT NULL,
    checked_at timestamptz NOT NULL,
    PRIMARY KEY (seller_location_id, provider),
    UNIQUE (provider, external_id),
    FOREIGN KEY (resolver_id, provider, checked_at) REFERENCES provider_lookups
);

COMMIT;
