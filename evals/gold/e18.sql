-- Dallas, 2023 vs 2025: burglary offenses (NIBRS 220) and 311 street repair requests.
with burglary as (
    select year(occurred_date) as year, count(*) as burglary_offenses
    from stg_dallas_police_offenses
    where nibrs_code = '220' and year(occurred_date) in (2023, 2025)
    group by 1
),
street_repair as (
    select year(created_at) as year, count(*) as street_repair_requests
    from stg_dallas_311
    where service_request_type in (
            'Street Repair - Routine - PBW',
            'Street Repair - Routine - TPW',
            'Alley/Sidewalk/Street Repair - Hazardous - PBW',
            'Alley/Sidewalk/Street Repair - Hazardous - TPW'
        )
        and year(created_at) in (2023, 2025)
    group by 1
)
select year, burglary_offenses, street_repair_requests
from burglary join street_repair using (year)
order by year
