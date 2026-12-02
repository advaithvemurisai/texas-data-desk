-- Dallas 2024, per month: 311 loose-animal requests vs shelter stray intakes.
with calls as (
    select strftime(created_at, '%Y-%m') as month, count(*) as loose_animal_requests
    from stg_dallas_311
    where service_request_type in ('Animal Loose - DAS', 'Animal Loose Cat - DAS')
        and created_at >= '2024-01-01' and created_at < '2025-01-01'
    group by 1
),
intakes as (
    select strftime(intake_date, '%Y-%m') as month, count(*) as stray_intakes
    from stg_dallas_shelter
    where intake_type = 'STRAY'
        and intake_date >= '2024-01-01' and intake_date < '2025-01-01'
    group by 1
)
select month, loose_animal_requests, stray_intakes
from calls full join intakes using (month)
order by month
