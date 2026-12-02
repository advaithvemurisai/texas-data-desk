-- Burglary (NIBRS 220), January-June 2026 vs January-June 2025, all four cities.
with offenses as (
    select 'Dallas' as city, occurred_date as d, 1 as n
    from stg_dallas_police_offenses where nibrs_code = '220'
    union all
    select 'Austin', occurred_date, 1 from stg_austin_nibrs where nibrs_code = '220'
    union all
    select 'San Antonio', reported_date, 1
    from stg_sa_offenses where nibrs_code_name = 'Burglary/Breaking & Entering'
    union all
    select 'Houston', occurred_date, offense_count from stg_houston_nibrs where nibrs_class = '220'
)
select
    city,
    sum(n) filter (where d >= '2025-01-01' and d < '2025-07-01') as jan_jun_2025,
    sum(n) filter (where d >= '2026-01-01' and d < '2026-07-01') as jan_jun_2026,
    round(100.0 * (jan_jun_2026 - jan_jun_2025) / jan_jun_2025, 1) as pct_change
from offenses
group by city
order by city
