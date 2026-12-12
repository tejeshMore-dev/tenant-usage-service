-- Step 7: time caps for everything the API runs, so one slow query or a stuck
-- request can't hold connections and locks for everyone else.
-- A query cancelled by these limits makes the API answer 503.
ALTER ROLE usage_app SET statement_timeout = '3s';
ALTER ROLE usage_app SET transaction_timeout = '5s';
ALTER ROLE usage_app SET idle_in_transaction_session_timeout = '5s';
