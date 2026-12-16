# Evaluation

1000 rotations per setup. Fleet: `{"instances": 30, "logins_per_minute": 2.0, "lambda_s": 4.0, "crash_p": 0.02, "fix_minutes": 120.0, "horizon_minutes": 180.0}`

| Setup | Rotations with failed logins | Failed logins per rotation (mean / p99) | In rotations that died halfway (mean) |
|---|---|---|---|
| single user, cache 60 min | 100.0% | 1,938 / 9,247 | 6,473 (28 rotations) |
| single user, cache 5 min | 100.0% | 288 / 7,197 | 7,052 (20 rotations) |
| single user, cache 60 min + refresh on auth failure | 98.2% | 175 / 10,141 | 6,337 (27 rotations) |
| alternating users, cache 60 min | 0.0% | 0 / 0 | 0 (24 rotations) |
| alternating users, cache 60 min + refresh on auth failure | 0.0% | 0 / 0 | 0 (16 rotations) |
