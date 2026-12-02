-- 311 loose/stray animal requests over the last 12 months: San Antonio's file window
-- (2025-10-17 .. 2026-10-16) applied to all three 311 cities.
select * from (
    select 'Dallas' as city, count(*) as requests
    from stg_dallas_311
    where service_request_type in ('Animal Loose - DAS', 'Animal Loose Cat - DAS')
        and created_at >= '2025-10-17' and created_at < '2026-10-17'
    union all
    select 'Austin', count(*)
    from stg_austin_311
    where sr_type_desc in (
            'Loose Dog',
            'Loose Animal Not Dog',
            'Animal Protection - Loose Dog',
            'Animal Protection - Loose Animal Not Dog'
        )
        and created_at >= '2025-10-17' and created_at < '2026-10-17'
    union all
    select 'San Antonio', count(*)
    from stg_sa_311
    where type_name = 'Animals(Stray Animal)' and opened_at >= report_start_date
)
order by requests desc
