-- San Antonio aggravated assault offenses in 2025, dated by report date (DECISIONS 2026-10-18).
select count(*) as offenses
from stg_sa_offenses
where nibrs_code_name = 'Aggravated Assault'
    and reported_date >= '2025-01-01' and reported_date < '2026-01-01'
