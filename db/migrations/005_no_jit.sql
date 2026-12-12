-- Turn off just-in-time compilation for the API's database user.
-- JIT compiles parts of a query to machine code before running it. That pays off
-- for long analytical queries, but on the 50M dataset the planner switched it on
-- for the 90-day usage total and spent ~0.5 s compiling a query that then ran in
-- ~15 ms. The API's queries are all short, so JIT only adds delay.
ALTER ROLE usage_app SET jit = off;
