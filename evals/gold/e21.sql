-- Homicide (09A only) offenses, 2023-2025 combined, all four cities.
select * from (
    select 'Dallas' as city, count(*) as offenses
    from stg_dallas_police_offenses
    where nibrs_code = '09A' and occurred_date >= '2023-01-01' and occurred_date < '2026-01-01'
    union all
    select 'Austin', count(*)
    from stg_austin_nibrs
    where nibrs_code = '09A' and occurred_date >= '2023-01-01' and occurred_date < '2026-01-01'
    union all
    select 'San Antonio', count(*)
    from stg_sa_offenses
    where nibrs_code_name = 'Murder & Nonnegligent Manslaughter'
        and reported_date >= '2023-01-01' and reported_date < '2026-01-01'
    union all
    select 'Houston', sum(offense_count)
    from stg_houston_nibrs
    where nibrs_class = '09A' and occurred_date >= '2023-01-01' and occurred_date < '2026-01-01'
)
order by offenses desc
