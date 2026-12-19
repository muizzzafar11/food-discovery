BEGIN READ ONLY;
SELECT current_database(),current_user,current_setting('server_version'),current_schema();
SELECT to_regclass('food_observations') AS migration_001,
       to_regclass('creator_profiles') AS migration_002,
       to_regclass('food_ratings') AS migration_003;
SELECT count(*) AS legacy_observations FROM food_observations;
SELECT source_content_id,seller_mention_id,reported_name,count(*) AS same_name_observations
FROM food_observations GROUP BY 1,2,3 HAVING count(*)>1;
COMMIT;
