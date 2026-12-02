-- Dallas 2025: top 3 council districts by robbery offenses, with their 311 encampment requests.
with robbery as (
    select council_district, count(*) as robbery_offenses
    from stg_dallas_police_offenses
    where nibrs_code = '120'
        and occurred_date >= '2025-01-01' and occurred_date < '2026-01-01'
        and council_district is not null
    group by 1
),
encampments as (
    select council_district, count(*) as encampment_requests
    from stg_dallas_311
    where service_request_type in (
            'Homeless Encampment - OHS',
            'Homeless Encampment - ECR',
            'Homeless Encampment - EMCR'
        )
        and created_at >= '2025-01-01' and created_at < '2026-01-01'
    group by 1
)
select r.council_district, r.robbery_offenses, coalesce(e.encampment_requests, 0) as encampment_requests
from robbery r left join encampments e using (council_district)
order by r.robbery_offenses desc
limit 3
