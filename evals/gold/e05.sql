-- Austin homicide offenses (09A only) per year, 2023-2025, by occurrence date.
select year(occurred_date) as year, count(*) as offenses
from stg_austin_nibrs
where nibrs_code = '09A'
    and occurred_date >= '2023-01-01' and occurred_date < '2026-01-01'
group by 1
order by 1
