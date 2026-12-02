-- Accepted alternative: "new arrivals" (excludes animals returning via FOSTER or TREATMENT).
select count(*) as intakes
from stg_dallas_shelter
where animal_type = 'DOG'
    and intake_type not in ('FOSTER', 'TREATMENT')
    and intake_date >= '2024-10-01' and intake_date < '2025-10-01'
