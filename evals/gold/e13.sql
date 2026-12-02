-- Austin 2025, per council district: 311 graffiti requests and vandalism offenses (NIBRS 290).
with graffiti as (
    select council_district, count(*) as graffiti_requests
    from stg_austin_311
    where sr_type_desc in (
            'Public Health - Graffiti Abatement',
            'APH - Graffiti Abatement - Public Property',
            'DSD - Graffiti Abatement - Private Property',
            'ZZ DSD - Graffiti Abatement - Private Property'
        )
        and created_at >= '2025-01-01' and created_at < '2026-01-01'
        and council_district is not null
    group by 1
),
vandalism as (
    select council_district, count(*) as vandalism_offenses
    from stg_austin_nibrs
    where nibrs_code = '290'
        and occurred_date >= '2025-01-01' and occurred_date < '2026-01-01'
        and council_district is not null
    group by 1
)
select council_district, graffiti_requests, vandalism_offenses
from graffiti full join vandalism using (council_district)
order by council_district
