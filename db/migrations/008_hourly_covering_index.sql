-- Store the totals inside usage_hourly's primary key index ("covering" index).
--
-- A tenant's hourly rows are written over time, mixed with every other tenant's,
-- so in the table they're scattered: the biggest tenant's month touched ~1,300
-- different pages, mostly read from disk under load. With INCLUDE, the index
-- entries (sorted by tenant, hour, metric) also carry quantity_sum and
-- event_count, so a usage read is answered from a few adjacent index pages
-- without visiting the table (an index-only scan).
-- Cost: the worker's updates also rewrite the index entry. That's one small
-- batch every 2 seconds.
SET LOCAL maintenance_work_mem = '512MB';
ALTER TABLE usage_hourly DROP CONSTRAINT usage_hourly_pkey;
ALTER TABLE usage_hourly ADD CONSTRAINT usage_hourly_pkey
    PRIMARY KEY (tenant_id, hour, metric) INCLUDE (quantity_sum, event_count);
