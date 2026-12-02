-- Austin 311 graffiti requests created in 2025 (definitions.md: Graffiti, Austin).
select count(*) as requests
from stg_austin_311
where sr_type_desc in (
        'Public Health - Graffiti Abatement',
        'APH - Graffiti Abatement - Public Property',
        'DSD - Graffiti Abatement - Private Property',
        'ZZ DSD - Graffiti Abatement - Private Property'
    )
    and created_at >= '2025-01-01' and created_at < '2026-01-01'
