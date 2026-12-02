-- Houston robbery offenses (NIBRS 120) that occurred in 2024; offenses are summed, not rows.
select sum(offense_count) as offenses
from stg_houston_nibrs
where nibrs_class = '120'
    and occurred_date >= '2024-01-01' and occurred_date < '2025-01-01'
