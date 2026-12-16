# Database password rotation without failed logins

[![CI](https://github.com/codeROCK-IZZY/aws-secret-rotation/actions/workflows/ci.yml/badge.svg)](https://github.com/codeROCK-IZZY/aws-secret-rotation/actions/workflows/ci.yml)

Every security baseline says to rotate database passwords. Many teams turn it on once, watch logins fail across the fleet for the next hour, and turn it off again. This project shows why that happens and how to do it so it doesn't. It includes a Secrets Manager rotation function for PostgreSQL, tested against a real database, and a client rule that helps but isn't enough on its own. It also includes a simulation of what each approach costs a running fleet and a Terraform module that deploys the safe version.

## Results

1,000 rotations per setup. 30 app instances each open about 2 new database connections a minute, and each caches the secret with a TTL. One rotation in 50 dies halfway: a Lambda timeout, a network error. When that happens, someone resumes it about 2 hours later. All of these are assumptions in [simulate.py](src/rotation/simulate.py).

| Setup | Rotations with failed logins | Failed logins per rotation | When a rotation dies halfway |
|---|---|---|---|
| Single user, secret cached 60 min | 100% | 1,938 | 6,473 |
| Single user, cached 5 min | 100% | 288 | 7,052 |
| Single user, 60 min + refresh on auth failure | 98% | 175 | 6,337 |
| **Alternating users, cached 60 min** | **0%** | **0** | **0** |

**Why single-user rotation fails.** `setSecret` changes the app login's password. From that instant, every instance holding a cached copy has a wrong password until its cache expires. A shorter cache shrinks the window but costs a Secrets Manager call per instance every few minutes.

**Why refreshing on failure isn't enough.** Re-reading the secret when a login fails with `28P01` (wrong password) fixes the stale caches. But for the few seconds between `setSecret` and `finishSecret`, the database has the new password and the secret still hands out the old one. There's no correct password to refresh to, and 98% of rotations still fail some logins.

**Why a half-finished rotation is an outage.** If the function dies after `setSecret`, the database has a password that no published version of the secret contains. Every instance, fresh or cached, now fails, until a person resumes the rotation. [The integration test](tests/test_rotation_postgres.py) reproduces this on a real PostgreSQL.

**Why alternating users fixes both.** There are two logins with the same rights, `app` and `app_clone`. Each rotation changes the password of the one that is *not* in use, tests it, then makes it current. The login every instance has cached is never touched, so stale caches stay valid until the following rotation, 30 days later. A rotation that dies halfway has changed a login nobody is using.

## What's here

- [lambda_handler.py](src/rotation/lambda_handler.py): the four rotation steps (`createSecret`, `setSecret`, `testSecret`, `finishSecret`) for both strategies. Every step is safe to retry: each checks what has already been done, so a crashed rotation is resumed by simply running it again. With alternating users, the clone login is created the first time with the same role membership, using the master secret. The app login never gets the right to change other roles.
- [client.py](src/rotation/client.py): `CachedSecret` plus `connect()`, which re-reads the secret once when PostgreSQL says the password is wrong. It's worth having alongside either strategy: it turns a stale cache into one extra round trip.
- [fakesm.py](src/rotation/fakesm.py): an in-memory Secrets Manager that follows the service's version-staging rules (AWSPENDING, AWSCURRENT, AWSPREVIOUS). It runs a rotation step by step and can crash it between any two steps. moto's rotation needs Docker to run the Lambda, so the tests use this.
- [infra/](infra): the Terraform module, with:
  - the secret under a customer-managed KMS key;
  - the rotation function in private subnets, whose security group allows only PostgreSQL to the database and HTTPS to the Secrets Manager endpoint;
  - IAM limited to this secret (plus the master login, only for alternating users);
  - invoke permission for this secret only, and a 30-day schedule;
  - an EventBridge rule that pages someone when a rotation fails.

  Terraform tests: 5, with a mocked provider. Checkov: 48 passed, 0 failed, 2 skipped with reasons. The secret's first value is put in with the CLI, so no password is ever in Terraform state.

```
pip install -e ".[dev]"
pytest                         # 12 tests; the database ones need PostgreSQL (PG_ADMIN_DSN)
rotation-eval --gate           # the table above
cd infra && terraform init && terraform test
```

The Lambda needs `psycopg[binary]` as a layer. Build it with `pip install "psycopg[binary]" -t python/ --platform manylinux2014_x86_64 --only-binary=:all:`, zip the `python/` folder, and pass the layer ARN as `psycopg_layer_arn`.

This repository is code only. Nothing in it has been deployed to an AWS account.

## Limitations

- The fleet numbers are a simulation. Their size depends on the stated assumptions, but the direction doesn't: with single-user rotation every assumption gives failed logins, and with alternating users none does.
- PostgreSQL only. MySQL needs different `ALTER USER` and clone statements, although the four steps are the same.
- Alternating users needs the master login to be available to the rotation function. That's a privileged secret, kept behind its own IAM statement.
- Long-lived connections opened with an old login keep working after a rotation (PostgreSQL checks passwords only at login). That's convenient, but it also means a leaked password stays useful on any connection opened before the rotation.

## License

MIT
