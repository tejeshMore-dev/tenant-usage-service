-- Plan every API query with its actual values, never with a reusable generic plan.
--
-- The API's queries are prepared statements. After five runs Postgres may switch
-- to a generic plan, made without knowing the parameter values. For the usage
-- query's "events received since the bookmark" part, a generic plan can't tell
-- the bookmark is only seconds old: on the 50M dataset it read all 1.1M of the
-- biggest tenant's December events through the primary key and then filtered
-- them by received_at (148 s), instead of using the (tenant_id, received_at)
-- index (a few ms). A fresh plan per query costs about a millisecond.
ALTER ROLE usage_app SET plan_cache_mode = force_custom_plan;
