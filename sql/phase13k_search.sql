BEGIN READ ONLY;
-- Individual ratings on supported scales. Keep guest scores visible with their source and speaker label.
SELECT f.reported_name,r.score,r.scale,r.score/r.scale AS normalized,r.reviewer,r.label,c.url,r.evidence
FROM active_food_observations f JOIN food_ratings r USING(observation_id)
JOIN source_content c ON c.id=f.source_content_id
WHERE r.scale IN (5,10,100) AND r.reviewer IN ('creator','guest')
ORDER BY normalized DESC, f.observation_id;

-- Count only verified primary creators for cross-platform reviewer independence.
WITH post_scores AS (
    SELECT f.food_id,m.seller_id,m.seller_location_id,c.id,cp.creator_id,
           coalesce('group/'||g.group_id,'content/'||c.id) AS review,
           avg(r.score/r.scale) AS score
    FROM active_food_observations f JOIN food_ratings r USING(observation_id)
    JOIN seller_mentions m ON m.id=f.seller_mention_id JOIN source_content c ON c.id=f.source_content_id
    JOIN creator_profiles cp ON (cp.platform_id,cp.external_id)=(c.platform_id,c.author_external_id)
    LEFT JOIN review_group_members g ON g.source_content_id=c.id
    WHERE f.food_id IS NOT NULL AND m.seller_id IS NOT NULL AND r.reviewer='creator' AND r.scale IN (5,10,100)
    GROUP BY 1,2,3,4,5,6
), review_scores AS (
    SELECT food_id,seller_id,seller_location_id,min(creator_id) AS creator_id,avg(score) AS score
    FROM post_scores GROUP BY food_id,seller_id,seller_location_id,review
    HAVING count(DISTINCT creator_id)=1
), reviewers AS (
    SELECT food_id,seller_id,seller_location_id,creator_id,avg(score) AS score
    FROM review_scores GROUP BY 1,2,3,4
)
SELECT food_id,seller_id,seller_location_id,count(*) AS verified_reviewers,avg(score) AS score
FROM reviewers GROUP BY 1,2,3 HAVING count(*)>=2 ORDER BY score DESC;

-- Choose false for strict reported CAD and true to allow CAD inferred from a Canadian branch.
WITH policy AS (SELECT false AS allow_inferred,15::numeric AS maximum)
SELECT f.reported_name,p.amount,p.currency,p.inferred_currency,p.currency_basis,m.seller_id,m.seller_location_id,
       c.published_on,c.published_at,p.evidence
FROM food_prices p JOIN active_food_observations f USING(observation_id)
JOIN source_content c ON c.id=f.source_content_id JOIN seller_mentions m ON m.id=f.seller_mention_id
JOIN food_items i ON i.id=f.food_id CROSS JOIN policy
WHERE (i.id='chicken_shawarma' OR i.parent_item_id='chicken_shawarma')
  AND p.kind='item' AND p.amount_basis IN ('reported','advertised')
  AND (p.quantity IS NULL OR p.quantity=1) AND p.amount<policy.maximum
  AND (p.currency='CAD' OR (policy.allow_inferred AND p.currency IS NULL AND p.inferred_currency='CAD'));

-- Keep bundles, meals and historical promotions labelled with their source dates.
SELECT f.reported_name,p.kind,p.amount,p.quantity,p.unit,p.currency,p.inferred_currency,p.amount_basis,
       c.published_on,c.published_at,p.evidence
FROM food_prices p JOIN active_food_observations f USING(observation_id)
JOIN source_content c ON c.id=f.source_content_id
WHERE p.kind IN ('item','bundle','meal','regular','sale','promotion');

-- Replace selected-creator with a manually verified creator ID.
SELECT f.reported_name,r.score,r.scale,c.url,r.evidence
FROM creator_profiles cp JOIN source_content c ON (c.platform_id,c.author_external_id)=(cp.platform_id,cp.external_id)
JOIN active_food_observations f ON f.source_content_id=c.id JOIN food_ratings r USING(observation_id)
WHERE cp.creator_id='selected-creator' AND r.reviewer='creator' AND r.scale IN (5,10,100);
COMMIT;
