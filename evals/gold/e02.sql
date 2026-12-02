-- Dallas 311 street repair requests per year, 2021-2025 (both PBW and TPW suffixes).
select year(created_at) as year, count(*) as requests
from stg_dallas_311
where service_request_type in (
        'Street Repair - Routine - PBW',
        'Street Repair - Routine - TPW',
        'Alley/Sidewalk/Street Repair - Hazardous - PBW',
        'Alley/Sidewalk/Street Repair - Hazardous - TPW'
    )
    and created_at >= '2021-01-01' and created_at < '2026-01-01'
group by 1
order by 1
