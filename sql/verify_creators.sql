BEGIN READ ONLY;

SELECT platform_id, count(*) AS profiles
FROM content_authors GROUP BY platform_id ORDER BY platform_id;

SELECT c.id, c.display_name, c.classification, count(p.external_id) AS profiles,
       count(DISTINCT p.platform_id) AS platforms
FROM creators c LEFT JOIN creator_profiles p ON p.creator_id = c.id
GROUP BY c.id ORDER BY c.id;

SELECT creator_id, platform_id, external_id
FROM creator_profiles
WHERE creator_id IN (SELECT creator_id FROM creator_profiles GROUP BY creator_id
                     HAVING count(DISTINCT platform_id) > 1)
ORDER BY creator_id, platform_id, external_id;

SELECT a.platform_id, a.external_id, a.name, count(DISTINCT sc.id) AS content,
       count(DISTINCT sm.seller_id) AS distinct_sellers,
       count(DISTINCT f.source_content_id) AS content_with_food,
       count(DISTINCT (f.source_content_id, f.position))
           FILTER (WHERE f.source_content_id IS NOT NULL) AS food_observations
FROM content_authors a
LEFT JOIN source_content sc ON (sc.platform_id, sc.author_external_id) = (a.platform_id, a.external_id)
LEFT JOIN seller_mentions sm ON sm.source_content_id = sc.id
LEFT JOIN food_observations f ON f.source_content_id = sc.id
GROUP BY a.platform_id, a.external_id ORDER BY content_with_food DESC, a.platform_id, a.external_id;

SELECT p.creator_id, c.classification, count(DISTINCT sc.id) AS content,
       count(DISTINCT sm.seller_id) AS distinct_sellers,
       count(DISTINCT f.source_content_id) AS content_with_food
FROM creator_profiles p JOIN creators c ON c.id = p.creator_id
LEFT JOIN source_content sc ON (sc.platform_id, sc.author_external_id) = (p.platform_id, p.external_id)
LEFT JOIN seller_mentions sm ON sm.source_content_id = sc.id
LEFT JOIN food_observations f ON f.source_content_id = sc.id
GROUP BY p.creator_id, c.classification ORDER BY content_with_food DESC, p.creator_id;

SELECT (SELECT count(*) FROM creators) AS confirmed_creators,
       (SELECT count(*) FROM creator_profiles) AS verified_associations;

SELECT a.platform_id, a.external_id, a.name, count(sc.id) AS content
FROM content_authors a
LEFT JOIN source_content sc ON (sc.platform_id, sc.author_external_id) = (a.platform_id, a.external_id)
WHERE NOT EXISTS (
    SELECT 1 FROM creator_profiles p WHERE (p.platform_id, p.external_id) = (a.platform_id, a.external_id)
)
GROUP BY a.platform_id, a.external_id ORDER BY a.platform_id, a.external_id;

SELECT p.creator_id, p.platform_id, count(DISTINCT p.external_id) AS verified_profiles,
       count(DISTINCT sc.id) AS content, count(DISTINCT sm.seller_id) AS distinct_sellers
FROM creator_profiles p
LEFT JOIN source_content sc ON (sc.platform_id, sc.author_external_id) = (p.platform_id, p.external_id)
LEFT JOIN seller_mentions sm ON sm.source_content_id = sc.id
GROUP BY p.creator_id, p.platform_id ORDER BY p.creator_id, p.platform_id;

SELECT p.creator_id, s.id AS seller_id, s.name AS seller_name,
       count(DISTINCT sc.id) AS content, count(*) AS seller_mentions
FROM creator_profiles p
JOIN source_content sc ON (sc.platform_id, sc.author_external_id) = (p.platform_id, p.external_id)
JOIN seller_mentions sm ON sm.source_content_id = sc.id
JOIN sellers s ON s.id = sm.seller_id
GROUP BY p.creator_id, s.id ORDER BY p.creator_id, s.name, s.id;

-- These integrity queries normally return zero rows under the primary and foreign keys.
SELECT platform_id, external_id, count(*) AS associations, count(DISTINCT creator_id) AS distinct_creators
FROM creator_profiles
GROUP BY platform_id, external_id HAVING count(*) > 1;

SELECT p.creator_id, p.platform_id, p.external_id,
       c.id IS NULL AS missing_creator, a.external_id IS NULL AS missing_author
FROM creator_profiles p LEFT JOIN creators c ON c.id = p.creator_id
LEFT JOIN content_authors a ON (a.platform_id, a.external_id) = (p.platform_id, p.external_id)
WHERE c.id IS NULL OR a.external_id IS NULL;

SELECT sc.platform_id, sc.external_id, sc.author_external_id
FROM source_content sc
LEFT JOIN content_authors a ON (a.platform_id, a.external_id) = (sc.platform_id, sc.author_external_id)
WHERE sc.author_external_id IS NOT NULL AND a.external_id IS NULL;

COMMIT;
