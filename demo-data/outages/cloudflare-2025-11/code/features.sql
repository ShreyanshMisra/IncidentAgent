SELECT
  name,
  type
FROM system.columns
WHERE
  "table" = 'http_requests_features'
  AND database = 'default'
order by name;
