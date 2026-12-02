-- Dallas 311 homeless encampment requests in 2025, top 5 council districts.
select council_district, count(*) as requests
from stg_dallas_311
where service_request_type in (
        'Homeless Encampment - OHS',
        'Homeless Encampment - ECR',
        'Homeless Encampment - EMCR'
    )
    and created_at >= '2025-01-01' and created_at < '2026-01-01'
    and council_district is not null
group by 1
order by requests desc
limit 5
