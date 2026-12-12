-- No parallel query for the API's database user.
--
-- Parallel query starts extra worker processes and shared memory for one query.
-- That helps long reports, but the API runs hundreds of short queries at once.
-- In the load test on the 50M dataset, parallel plans failed with "could not map
-- dynamic shared memory segment" just before Postgres restarted itself, on a
-- Docker VM with ~3.9 GB of RAM. The API's queries now take a few milliseconds
-- each without parallel workers.
ALTER ROLE usage_app SET max_parallel_workers_per_gather = 0;
