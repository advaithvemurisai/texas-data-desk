-- Dallas 311 street repair requests created in 2025: share closed within 90 days.
-- Every 2025 request was opened >= 90 days before the 2026-10-17 snapshot (PLAN, resolution time).
select
    count(*) as requests,
    count(*) filter (where closed_at <= created_at + interval 90 day) as closed_within_90_days,
    round(100.0 * closed_within_90_days / requests, 1) as pct_closed_within_90_days
from stg_dallas_311
where service_request_type in (
        'Street Repair - Routine - PBW',
        'Street Repair - Routine - TPW',
        'Alley/Sidewalk/Street Repair - Hazardous - PBW',
        'Alley/Sidewalk/Street Repair - Hazardous - TPW'
    )
    and created_at >= '2025-01-01' and created_at < '2026-01-01'
