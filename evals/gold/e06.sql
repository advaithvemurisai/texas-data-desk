-- Dallas shelter dog intakes in fiscal year 2025 (Oct 2024 - Sep 2025); "intakes" = all rows.
select count(*) as intakes
from stg_dallas_shelter
where animal_type = 'DOG'
    and intake_date >= '2024-10-01' and intake_date < '2025-10-01'
