BEGIN READ ONLY;
SELECT current_database(), current_schema(), current_user, current_setting('server_version') AS server_version,
       current_setting('server_version_num')::int BETWEEN 170000 AND 179999 AS tested_major;
SELECT name, to_regclass(name) IS NOT NULL AS installed
FROM unnest(ARRAY['source_content','food_observations','creator_profiles','review_group_members',
                  'food_ratings','food_prices','food_claims','active_food_observations','source_account_mentions']) name;
SELECT count(*) AS observations FROM food_observations;
SELECT c.platform_id,c.external_id,f.seller_mention_id,lower(trim(f.reported_name)) AS candidate,count(*)
FROM food_observations f JOIN source_content c ON c.id=f.source_content_id
GROUP BY 1,2,3,4 HAVING count(*)>1 ORDER BY 1,2,4;
SELECT count(*) AS active_provider_links FROM location_provider_links;
SELECT count(*) AS stored_lookup_records FROM provider_lookups;
SELECT format('SELECT %L AS relation,count(*) AS rows FROM %I', name, name)
FROM unnest(ARRAY['creator_profiles','review_group_members','food_ratings','food_prices','food_claims',
                  'active_food_observations','source_account_mentions']) name
WHERE to_regclass(name) IS NOT NULL
\gexec
SELECT conrelid::regclass AS relation,conname,pg_get_constraintdef(oid) AS definition
FROM pg_constraint WHERE conrelid IN (to_regclass('food_observations'),to_regclass('food_ratings'),
                                      to_regclass('food_prices'),to_regclass('food_claims'))
ORDER BY 1,2;
COMMIT;
