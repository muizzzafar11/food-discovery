BEGIN READ ONLY;
SELECT platform_id,count(*) AS contents,count(DISTINCT author_external_id) AS authors FROM source_content GROUP BY 1;
SELECT c.id,c.display_name,p.platform_id,p.external_id FROM creators c LEFT JOIN creator_profiles p ON p.creator_id=c.id;
SELECT (SELECT count(*) FROM sellers) AS sellers,(SELECT count(*) FROM seller_locations) AS branches,
       count(*) AS mentions,count(*) FILTER(WHERE identity_conflict) AS identity_conflicts FROM seller_mentions;
SELECT f.schema_version,count(*) AS foods,count(*) FILTER(WHERE seller_mention_id IS NULL) AS unassigned,
       count(*) FILTER(WHERE food_id IS NULL AND category_id IS NULL) AS unmapped FROM food_observations f GROUP BY 1;
SELECT reviewer,count(*) FROM food_ratings GROUP BY 1;
SELECT observation_id,count(*) AS reported_ratings FROM food_ratings GROUP BY 1 HAVING count(*)>1;
SELECT currency,kind,context,count(*) AS price_observations FROM food_prices GROUP BY 1,2,3;
SELECT kind,count(*) FROM food_claims GROUP BY 1;
SELECT group_id,count(*) AS posts FROM review_group_members GROUP BY 1;
SELECT provider,count(*) AS active_links FROM location_provider_links GROUP BY 1;
SELECT provider,outcome,count(*) AS historical_outcomes FROM provider_lookups GROUP BY 1,2;
SELECT * FROM food_ratings WHERE scale<=0 OR score<0 OR score>scale;
SELECT * FROM food_prices WHERE amount<0 OR quantity<=0 OR (kind='discount_percent' AND (amount>100 OR currency IS NOT NULL));
SELECT * FROM food_observations WHERE quantity<=0;
SELECT f.* FROM food_observations f LEFT JOIN source_content c ON c.id=f.source_content_id WHERE c.id IS NULL;
SELECT * FROM source_content WHERE url LIKE '%example.test%';
SELECT source_content_id,seller_mention_id,reported_name,count(*) FROM food_observations GROUP BY 1,2,3 HAVING count(*)>1;
COMMIT;

BEGIN READ ONLY;
WITH cited AS (
 SELECT observation_id,evidence FROM food_observations
 UNION ALL SELECT observation_id,evidence FROM food_ratings
 UNION ALL SELECT observation_id,evidence FROM food_prices
 UNION ALL SELECT observation_id,evidence FROM food_claims
)
SELECT observation_id,e FROM cited CROSS JOIN LATERAL jsonb_array_elements(evidence) e
WHERE coalesce(e->>'excerpt','')='' OR e->>'source' NOT IN ('title','caption','transcript')
   OR (e ? 'start_seconds') <> (e ? 'end_seconds')
   OR (e ? 'start_seconds' AND (e->>'source'<>'transcript'
       OR (e->>'start_seconds')::numeric<0 OR (e->>'end_seconds')::numeric<=(e->>'start_seconds')::numeric));
SELECT observation_id, quantity,unit,quantity_basis FROM food_observations WHERE quantity IS NOT NULL;
SELECT count(*) AS cross_platform_sellers FROM (
 SELECT m.seller_id FROM seller_mentions m JOIN source_content c ON c.id=m.source_content_id
 WHERE m.seller_id IS NOT NULL GROUP BY m.seller_id HAVING count(DISTINCT c.platform_id)>1
) sellers;
COMMIT;
