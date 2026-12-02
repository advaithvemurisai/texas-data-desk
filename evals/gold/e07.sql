-- Austin 311 loose-animal requests per month in 2024; the answer is the peak month.
select strftime(created_at, '%Y-%m') as month, count(*) as requests
from stg_austin_311
where sr_type_desc in (
        'Loose Dog',
        'Loose Animal Not Dog',
        'Animal Protection - Loose Dog',
        'Animal Protection - Loose Animal Not Dog'
    )
    and created_at >= '2024-01-01' and created_at < '2025-01-01'
group by 1
order by requests desc
