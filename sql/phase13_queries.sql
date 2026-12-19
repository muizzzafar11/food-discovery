BEGIN READ ONLY;
-- Dish ratings on their original scale and a computed 0–1 fraction. Each reviewer has a separate row.
SELECT f.reported_name,r.score,r.scale,r.score/NULLIF(r.scale,0) AS normalized,r.reviewer,r.label,c.url
FROM food_observations f JOIN food_ratings r USING(observation_id) JOIN source_content c ON c.id=f.source_content_id
WHERE to_jsonb(f)->>'retired_at' IS NULL AND r.scale IN (5,10,100) AND r.reviewer IN ('guest','creator') ORDER BY normalized DESC;
SELECT f.reported_name,c.url FROM food_observations f JOIN source_content c ON c.id=f.source_content_id
WHERE to_jsonb(f)->>'retired_at' IS NULL AND f.food_id='chicken_shawarma';
SELECT f.reported_name,p.amount,p.currency,c.published_on,c.published_at FROM food_prices p
JOIN food_observations f USING(observation_id) JOIN source_content c ON c.id=f.source_content_id
WHERE to_jsonb(f)->>'retired_at' IS NULL AND p.currency='CAD' AND p.context='reported' AND p.kind='item' AND p.amount<15 AND (p.quantity IS NULL OR p.quantity=1);
SELECT f.reported_name,c.url,cp.creator_id FROM creator_profiles cp
JOIN source_content c ON (c.platform_id,c.author_external_id)=(cp.platform_id,cp.external_id)
JOIN food_observations f ON f.source_content_id=c.id WHERE to_jsonb(f)->>'retired_at' IS NULL AND cp.creator_id='selected-creator';
SELECT m.seller_id,count(DISTINCT c.platform_id) AS platforms FROM seller_mentions m
JOIN source_content c ON c.id=m.source_content_id WHERE m.seller_id IS NOT NULL GROUP BY 1 HAVING count(DISTINCT c.platform_id)>1;
SELECT DISTINCT s.name,m.reported_type FROM sellers s JOIN seller_mentions m ON m.seller_id=s.id
WHERE m.seller_type_id LIKE 'home%';
-- Coverage by independent verified creators. A post's presence alone does not establish endorsement.
WITH reviews AS (
 SELECT DISTINCT m.seller_id,cp.creator_id,coalesce('group/'||g.group_id,'content/'||c.id) AS review
 FROM source_content c JOIN creator_profiles cp ON (cp.platform_id,cp.external_id)=(c.platform_id,c.author_external_id)
 JOIN seller_mentions m ON m.source_content_id=c.id LEFT JOIN review_group_members g ON g.source_content_id=c.id
 WHERE m.seller_id IS NOT NULL
), independent AS (
 SELECT seller_id,review,min(creator_id) AS creator_id FROM reviews GROUP BY 1,2 HAVING count(DISTINCT creator_id)=1
)
SELECT seller_id,count(DISTINCT creator_id) FROM independent GROUP BY 1 HAVING count(DISTINCT creator_id)>1;
SELECT f.reported_name,c.url,e->>'excerpt' AS excerpt,e->>'start_seconds' AS start_seconds,e->>'end_seconds' AS end_seconds
FROM food_observations f JOIN source_content c ON c.id=f.source_content_id CROSS JOIN LATERAL jsonb_array_elements(f.evidence) e
WHERE to_jsonb(f)->>'retired_at' IS NULL AND e ? 'start_seconds';

-- Explicit coverage quantity on one price supports this computed unit amount.
SELECT f.reported_name,p.currency,p.kind,p.amount AS reported_amount,p.quantity AS units_covered,
       p.unit,p.amount/p.quantity AS computed_per_unit_amount
FROM food_prices p JOIN food_observations f USING(observation_id)
WHERE to_jsonb(f)->>'retired_at' IS NULL AND p.quantity>0 AND p.kind NOT IN ('discount_amount','discount_percent')
  AND p.context IN ('reported','advertised');
COMMIT;
