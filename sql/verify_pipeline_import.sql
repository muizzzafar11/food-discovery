\set ON_ERROR_STOP on
BEGIN READ ONLY;

-- 1. Content counts by platform.
SELECT platform_id, count(*) AS content_count
FROM source_content GROUP BY platform_id ORDER BY platform_id;

-- 2. Creator counts by platform.
SELECT platform_id, count(*) AS creator_count
FROM content_authors GROUP BY platform_id ORDER BY platform_id;

-- 3. Sellers and current mention coverage.
SELECT count(*) AS total_sellers,
       count(*) FILTER (WHERE EXISTS (
           SELECT 1 FROM seller_mentions m WHERE m.seller_id = s.id
       )) AS sellers_with_mentions
FROM sellers s;

-- 4. Seller mention counts by platform.
SELECT c.platform_id, count(*) AS mentions,
       count(m.seller_id) AS resolved, count(*) FILTER (WHERE m.seller_id IS NULL) AS unresolved
FROM seller_mentions m JOIN source_content c ON c.id = m.source_content_id
GROUP BY c.platform_id ORDER BY c.platform_id;

-- 5. Sellers associated with multiple platforms.
SELECT s.id AS seller_id, s.name, array_agg(DISTINCT c.platform_id ORDER BY c.platform_id) AS platforms
FROM sellers s JOIN seller_mentions m ON m.seller_id = s.id
JOIN source_content c ON c.id = m.source_content_id
GROUP BY s.id, s.name HAVING count(DISTINCT c.platform_id) > 1
ORDER BY s.name, s.id;

-- 6. Instagram content and optional author.
SELECT c.external_id, c.content_type, c.url, c.published_at, c.published_on,
       c.author_external_id, a.name AS author_name
FROM source_content c
LEFT JOIN content_authors a ON a.platform_id = c.platform_id AND a.external_id = c.author_external_id
WHERE c.platform_id = 'instagram'
ORDER BY c.published_at DESC NULLS LAST, c.external_id;

-- 7. Unresolved seller mentions, including identity conflicts.
SELECT c.platform_id, c.external_id, m.position, m.reported_name, m.reported_city, m.identity_conflict
FROM seller_mentions m JOIN source_content c ON c.id = m.source_content_id
WHERE m.seller_id IS NULL ORDER BY c.platform_id, c.external_id, m.position;

-- 8. Food associations, including unmapped and unassigned observations.
SELECT c.platform_id, c.external_id, f.reported_name, f.food_id, fc.name AS category,
       m.reported_name AS seller_mention, m.price, m.currency
FROM food_observations f JOIN source_content c ON c.id = f.source_content_id
LEFT JOIN food_categories fc ON fc.id = f.category_id
LEFT JOIN seller_mentions m ON m.id = f.seller_mention_id
ORDER BY c.platform_id, c.external_id, f.position;

-- 9. Provider lookup outcomes and active associations.
SELECT provider, outcome, count(*) AS lookup_count
FROM provider_lookups GROUP BY provider, outcome ORDER BY provider, outcome;
SELECT s.id AS seller_id, s.name, b.geography_id, l.provider, l.external_id, l.checked_at
FROM location_provider_links l JOIN seller_locations b ON b.id = l.seller_location_id
JOIN sellers s ON s.id = b.seller_id ORDER BY s.name, l.provider, l.external_id;

-- 10. Exact identifiers from the Phase 12 fixture. Inventory rows are shared.
SELECT c.platform_id, c.external_id, c.url, c.author_external_id
FROM source_content c
WHERE (c.platform_id, c.external_id) = ('local_food_blog', 'synthetic-ottawa-menu');
SELECT l.resolver_id, l.provider, l.external_id, l.outcome, s.name AS seller
FROM provider_lookups l LEFT JOIN resolver_seller_links r ON r.resolver_id = l.resolver_id
LEFT JOIN sellers s ON s.id = r.seller_id
WHERE l.provider = 'google_places' AND l.external_id IN ('synthetic-cedar-id', 'synthetic-lantern-id')
ORDER BY l.external_id, l.checked_at;

COMMIT;
