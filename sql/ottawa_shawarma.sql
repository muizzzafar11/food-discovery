WITH RECURSIVE ottawa AS (
    SELECT id FROM geographies WHERE id = 'ca_on_ottawa'
    UNION
    SELECT g.id FROM geographies g JOIN ottawa parent ON g.parent_id = parent.id
)
SELECT food.reported_name AS dish, seller.name AS seller, branch.address AS branch, content.url AS source_url
FROM food_observations food
JOIN source_content content ON content.id = food.source_content_id
JOIN seller_mentions mention ON mention.id = food.seller_mention_id
JOIN ottawa ON ottawa.id = mention.geography_id
LEFT JOIN sellers seller ON seller.id = mention.seller_id
LEFT JOIN seller_locations branch ON branch.id = mention.seller_location_id
WHERE (food.food_id = 'shawarma' OR food.reported_name ~* '\mshawarma\M')
  AND to_jsonb(food)->>'retired_at' IS NULL
ORDER BY content.url, food.position;
