-- 311 street repair (Dallas) and pothole (Austin) requests, 2021 vs 2025, % change.
-- Dallas has no pothole-only type (definitions.md).
with requests as (
    select 'Dallas' as city, year(created_at) as year
    from stg_dallas_311
    where service_request_type in (
        'Street Repair - Routine - PBW',
        'Street Repair - Routine - TPW',
        'Alley/Sidewalk/Street Repair - Hazardous - PBW',
        'Alley/Sidewalk/Street Repair - Hazardous - TPW'
    )
    union all
    select 'Austin', year(created_at)
    from stg_austin_311
    where sr_type_desc in ('Pothole Repair', 'SBO - Pothole Repair', 'TPW - Pothole Repair')
)
select
    city,
    count(*) filter (where year = 2021) as requests_2021,
    count(*) filter (where year = 2025) as requests_2025,
    round(100.0 * (requests_2025 - requests_2021) / requests_2021, 1) as pct_change
from requests
group by city
order by city
