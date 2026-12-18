# AC13 Local Redirect Load Test

**Run date:** 2026-12-18  
**Target:** `http://127.0.0.1:8000/r/smalleer`  
**Duration:** 60 seconds per level  
**Load levels:** 10, 25, 50, and 100 requests/second

Run the test from PowerShell:

```powershell
Set-Location C:\Users\USER\Desktop\alpha_300\SNIP\backend
python .\ac13_load_test.py --url http://127.0.0.1:8000/r/smalleer --output .\ac13-results.json
```

By default, the script uses `X-Test-Run` to skip click/activity writes and
simulates 200 client IPs to stay below the per-IP Redis rate limit.

> These measurements were collected before the limiter switched to a rolling
> window. Rerun the script to refresh the benchmark for the current algorithm.

## Current per-link rate limits

Each link now has a configurable request limit and rolling-window duration. New
links default to 300 requests per 60 seconds. The load script sends no bearer
token, so it tests the target link's per-IP limit but not its authenticated
per-user limit. At the highest test level, 200 simulated IPs generate about 30
requests each per 60 seconds; use a target link with a per-IP limit of at least
30 (the default is 300) when measuring throughput without intentional 429s.

| Target req/s | Attempts | HTTP 302 | p50 latency | p95 latency | Redis EVAL calls |
|---:|---:|---:|---:|---:|---:|
| 10 | 601 | 601 | 19.18 ms | 30.81 ms | 601 |
| 25 | 1,501 | 1,501 | 19.65 ms | 34.65 ms | 1,501 |
| 50 | 3,001 | 3,001 | 20.01 ms | 29.97 ms | 3,001 |
| 100 | 6,001 | 6,001 | 18.71 ms | 30.50 ms | 6,001 |

No non-302 responses or request errors occurred in these runs. The failure
point was **not reached at 100 requests/second**.

The script reports HTTP latency/statuses and Redis command/EVAL deltas only; it
does not query PostgreSQL. Redirect rate-limit counters are stored in Redis,
and the PostgreSQL `rate_limits` table is absent.
