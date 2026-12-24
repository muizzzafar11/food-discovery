-- Run with psql -X -v ON_ERROR_STOP=1 against an explicitly verified target.
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT current_database(), current_user, current_setting('port'), version(), current_setting('data_directory');
SELECT is_current, count(*) FROM public.seller_mentions GROUP BY is_current ORDER BY is_current NULLS LAST;
SELECT count(*) AS invalid_mention_locations
FROM public.seller_mentions m JOIN public.seller_locations l ON l.id = m.seller_location_id
WHERE (m.seller_id, m.geography_id) IS DISTINCT FROM (l.seller_id, l.geography_id);
SELECT count(*) AS food_mention_source_mismatch
FROM public.food_observations f JOIN public.seller_mentions m ON m.id = f.seller_mention_id
WHERE f.source_content_id <> m.source_content_id;
SELECT operation, retired, count(*) FROM (
    SELECT reconciliation->>'operation' AS operation, retired_at IS NOT NULL AS retired
    FROM public.food_observations
) AS state GROUP BY operation, retired ORDER BY operation, retired;
COMMIT;
