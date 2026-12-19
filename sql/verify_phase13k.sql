BEGIN READ ONLY;
SELECT 'content' AS entity,count(*) FROM source_content
UNION ALL SELECT 'authors',count(*) FROM content_authors
UNION ALL SELECT 'sellers',count(*) FROM sellers
UNION ALL SELECT 'locations',count(*) FROM seller_locations
UNION ALL SELECT 'mentions',count(*) FROM seller_mentions
UNION ALL SELECT 'active observations',count(*) FROM active_food_observations
UNION ALL SELECT 'historical observations',count(*) FROM food_observations WHERE retired_at IS NOT NULL
UNION ALL SELECT 'ratings',count(*) FROM food_ratings
UNION ALL SELECT 'prices',count(*) FROM food_prices
UNION ALL SELECT 'claims',count(*) FROM food_claims
UNION ALL SELECT 'direct dish evidence',coalesce(sum(jsonb_array_length(evidence)),0) FROM food_observations
UNION ALL SELECT 'all evidence references',coalesce(sum(jsonb_array_length(evidence)),0)
 FROM (SELECT evidence FROM food_observations UNION ALL SELECT evidence FROM food_ratings
       UNION ALL SELECT evidence FROM food_prices UNION ALL SELECT evidence FROM food_claims) AS all_evidence
UNION ALL SELECT 'active provider links',count(*) FROM location_provider_links
UNION ALL SELECT 'provider lookup history',count(*) FROM provider_lookups
UNION ALL SELECT 'verified creator associations',count(*) FROM creator_profiles
UNION ALL SELECT 'verified duplicate groups',count(DISTINCT group_id) FROM review_group_members
UNION ALL SELECT 'account candidates',count(*) FROM source_account_mentions;
SELECT c.platform_id,c.external_id,a.evidence FROM source_account_mentions a
JOIN source_content c ON c.id=a.source_content_id ORDER BY 1,2,3;
SELECT reviewer,scale,count(*) FROM food_ratings JOIN active_food_observations USING (observation_id)
GROUP BY 1,2 ORDER BY 1,2;
SELECT currency,inferred_currency,amount_basis,kind,count(*) FROM food_prices
JOIN active_food_observations USING (observation_id) GROUP BY 1,2,3,4 ORDER BY 1,2,3,4;
SELECT observation_id,reported_name,retired_at,reconciliation FROM food_observations
WHERE reconciliation IS NOT NULL ORDER BY source_content_id,position;
SELECT c.platform_id,c.external_id,m.reported_name AS seller,m.seller_id,m.seller_location_id,
       m.rating AS seller_rating,m.rating_scale AS seller_rating_scale,
       f.reported_name AS dish,f.food_id,r.ratings,p.prices,a.claims,f.evidence
FROM active_food_observations f JOIN source_content c ON c.id=f.source_content_id
LEFT JOIN seller_mentions m ON m.id=f.seller_mention_id
LEFT JOIN LATERAL (SELECT jsonb_agg(to_jsonb(q) - 'claim_key' - 'observation_id') AS ratings
                   FROM food_ratings q WHERE q.observation_id=f.observation_id) r ON true
LEFT JOIN LATERAL (SELECT jsonb_agg(to_jsonb(q) - 'claim_key' - 'observation_id') AS prices
                   FROM food_prices q WHERE q.observation_id=f.observation_id) p ON true
LEFT JOIN LATERAL (SELECT jsonb_agg(to_jsonb(q) - 'claim_key' - 'observation_id') AS claims
                   FROM food_claims q WHERE q.observation_id=f.observation_id) a ON true
WHERE m.reported_name ~* 'asli dining|layali noir|insomnia cookie|di rienzo|sham shawarma|costco'
ORDER BY 1,2,6;
COMMIT;
