-- San Antonio, Nov 2025 - Jul 2026 per month: 311 graffiti requests vs vandalism offenses
-- (offenses by report date).
with graffiti as (
    select strftime(opened_at, '%Y-%m') as month, count(*) as graffiti_requests
    from stg_sa_311
    where category = 'Graffiti'
        and opened_at >= '2025-11-01' and opened_at < '2026-08-01'
    group by 1
),
vandalism as (
    select strftime(reported_date, '%Y-%m') as month, count(*) as vandalism_offenses
    from stg_sa_offenses
    where nibrs_code_name = 'Destruction/Damage/Vandalism of Property'
        and reported_date >= '2025-11-01' and reported_date < '2026-08-01'
    group by 1
)
select month, graffiti_requests, vandalism_offenses
from graffiti full join vandalism using (month)
order by month
