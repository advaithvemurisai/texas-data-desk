-- San Antonio 311, last 12 months (the file window), top 5 categories.
select category, count(*) as requests
from stg_sa_311
where opened_at >= report_start_date
    and category is not null
group by 1
order by requests desc
limit 5
