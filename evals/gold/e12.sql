-- Dallas 2025: council district with the most 311 loose-animal requests, and its shelter stray intakes.
with top_district as (
    select council_district, count(*) as loose_animal_requests
    from stg_dallas_311
    where service_request_type in ('Animal Loose - DAS', 'Animal Loose Cat - DAS')
        and created_at >= '2025-01-01' and created_at < '2026-01-01'
        and council_district is not null
    group by 1
    order by loose_animal_requests desc
    limit 1
)
select
    t.council_district,
    t.loose_animal_requests,
    (select count(*) from stg_dallas_shelter s
     where s.intake_type = 'STRAY'
        and s.council_district = t.council_district
        and s.intake_date >= '2025-01-01' and s.intake_date < '2026-01-01') as stray_intakes
from top_district t
