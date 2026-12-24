# AC13 Local Redirect Load Test

**Run date (UTC):** 2026-12-24T06:57:28.300023+00:00
**Target:** `http://127.0.0.1:8000/r/smalleer`
**Mode:** fixed_rates
**Duration per level:** 60 seconds
**Stop reason:** Interrupted by user

## Reproducibility

- Machine: Windows-10-10.0.26300-SP0
- CPU count: 12
- Python: 3.11.9 (tags/v3.11.9:de54cf5, Apr  2 2024, 10:12:12) [MSC v.1938 64 bit (AMD64)]
- Tool: ac13_load_test.py (Python urllib + ThreadPoolExecutor)
- PostgreSQL: 17.10 (database `snip`)
- PostgreSQL max_connections: 100
- SQLAlchemy pool: size 5, max overflow 10, timeout 30 seconds
- PostgreSQL metrics sampling interval: 1 second(s)

## Results

| Target req/s | Observed req/s | Attempts | Statuses | p50 ms | p95 ms | PG connections max | PG active max | Lock waits max | Tuple/xid waits max | rate_limits dead tuples before → after |
|---:|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|
| 10 | 10.00 | 600 | `{302: 600}` | 23.21 | 34.82 | 10 | 1 | 0 | 0 | None → None |
| 100 | 100.00 | 6000 | `{302: 6000}` | 11.71 | 34.56 | 21 | 12 | 0 | 0 | None → None |

## Interpretation

- Rate-limit counters are stored in Redis in this implementation.
- `rate_limits` dead-tuple values are `None` when that PostgreSQL table is absent.
- PostgreSQL lock waits are sampled observations and can miss waits shorter than the sampling interval.
- `n_dead_tup` is PostgreSQL's estimate, not an exact tuple count.
