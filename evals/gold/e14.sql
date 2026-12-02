-- Austin 2025: ZIP code with the most motor vehicle thefts, and all 311 requests from that ZIP.
with top_zip as (
    select zip_code, count(*) as motor_vehicle_thefts
    from stg_austin_nibrs
    where nibrs_code = '240'
        and occurred_date >= '2025-01-01' and occurred_date < '2026-01-01'
    group by 1
    order by motor_vehicle_thefts desc
    limit 1
)
select
    z.zip_code,
    z.motor_vehicle_thefts,
    (select count(*) from stg_austin_311 r
     where r.zip_code = z.zip_code
        and r.created_at >= '2025-01-01' and r.created_at < '2026-01-01') as requests_311
from top_zip z
