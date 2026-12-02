-- Motor vehicle theft (NIBRS 240) offenses, 2023 vs 2025, all four cities; % change.
-- San Antonio is dated by report date (DECISIONS 2026-10-18).
with offenses as (
    select 'Dallas' as city, year(occurred_date) as year, count(*) as n
    from stg_dallas_police_offenses where nibrs_code = '240' group by all
    union all
    select 'Austin', year(occurred_date), count(*)
    from stg_austin_nibrs where nibrs_code = '240' group by all
    union all
    select 'San Antonio', year(reported_date), count(*)
    from stg_sa_offenses where nibrs_code_name = 'Motor Vehicle Theft' group by all
    union all
    select 'Houston', year(occurred_date), sum(offense_count)
    from stg_houston_nibrs where nibrs_class = '240' group by all
)
select
    city,
    sum(n) filter (where year = 2023) as offenses_2023,
    sum(n) filter (where year = 2025) as offenses_2025,
    round(100.0 * (offenses_2025 - offenses_2023) / offenses_2023, 1) as pct_change
from offenses
group by city
order by pct_change desc
