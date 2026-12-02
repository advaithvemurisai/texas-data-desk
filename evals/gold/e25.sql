-- Aggravated assault (NIBRS 13A) offenses in 2024, all four cities, ranked.
select * from (
    select 'Dallas' as city, count(*) as offenses
    from stg_dallas_police_offenses
    where nibrs_code = '13A' and occurred_date >= '2024-01-01' and occurred_date < '2025-01-01'
    union all
    select 'Austin', count(*)
    from stg_austin_nibrs
    where nibrs_code = '13A' and occurred_date >= '2024-01-01' and occurred_date < '2025-01-01'
    union all
    select 'San Antonio', count(*)
    from stg_sa_offenses
    where nibrs_code_name = 'Aggravated Assault'
        and reported_date >= '2024-01-01' and reported_date < '2025-01-01'
    union all
    select 'Houston', sum(offense_count)
    from stg_houston_nibrs
    where nibrs_class = '13A' and occurred_date >= '2024-01-01' and occurred_date < '2025-01-01'
)
order by offenses desc
