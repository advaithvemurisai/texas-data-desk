-- Austin 2024 by day of week: aggravated assault offenses (13A) and 311 noise requests.
with assaults as (
    select dayname(occurred_date) as day_of_week, count(*) as aggravated_assaults
    from stg_austin_nibrs
    where nibrs_code = '13A'
        and occurred_date >= '2024-01-01' and occurred_date < '2025-01-01'
    group by 1
),
noise as (
    select dayname(created_at) as day_of_week, count(*) as noise_requests
    from stg_austin_311
    where sr_type_desc in (
            'APD - Non Emergency Noise/Alarm',
            'Loud Commercial Music',
            'Zz_Loud Commercial Music',
            'DSD - Outdoor Commercial Venue Music Complaint'
        )
        and created_at >= '2024-01-01' and created_at < '2025-01-01'
    group by 1
)
select day_of_week, aggravated_assaults, noise_requests
from assaults full join noise using (day_of_week)
order by aggravated_assaults desc
