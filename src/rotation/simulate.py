"""What a rotation costs a running fleet, in failed database logins.

Each trial is one rotation seen by 30 app instances. Each instance opens new connections as its
pool recycles them (about 2 a minute, at random times), and re-reads the secret when its
cached copy is older than the TTL. Its cache was filled at a random moment before the
rotation.

The rotation's own steps take a few seconds (`lambda_s`): the password changes at setSecret and
the new version becomes AWSCURRENT at finishSecret. With probability `crash_p` the rotation
dies between the two. The database then holds the new password, AWSCURRENT still hands out the
old one, and that lasts until someone resumes the rotation (`fix_minutes` on average, the
on-call response time).

Existing connections are not dropped when a password changes (PostgreSQL checks the password
only at login), so only new logins can fail. Every number below is an assumption in `Fleet`,
so the simulation can be re-run with your own.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

import numpy as np


@dataclass(frozen=True)
class Fleet:
    instances: int = 30
    logins_per_minute: float = 2.0
    lambda_s: float = 4.0
    crash_p: float = 0.02
    fix_minutes: float = 120.0
    horizon_minutes: float = 180.0


@dataclass(frozen=True)
class Config:
    name: str
    alternating: bool
    ttl_minutes: float
    refresh_on_failure: bool


CONFIGS = [
    Config("single user, cache 60 min", False, 60, False),
    Config("single user, cache 5 min", False, 5, False),
    Config("single user, cache 60 min + refresh on auth failure", False, 60, True),
    Config("alternating users, cache 60 min", True, 60, False),
    Config("alternating users, cache 60 min + refresh on auth failure", True, 60, True),
]


def one_rotation(cfg: Config, f: Fleet, rng: np.random.Generator) -> tuple[int, int, bool]:
    """Returns (failed logins, total logins, whether this rotation crashed halfway)."""
    t_set = 0.0
    crashed = rng.random() < f.crash_p
    # Minutes after setSecret at which AWSCURRENT finally carries the new password.
    t_finish = (rng.exponential(f.fix_minutes) if crashed else f.lambda_s / 60) + t_set
    failed = total = 0
    for _ in range(f.instances):
        ttl = cfg.ttl_minutes
        cache_at = -rng.uniform(0, ttl)  # when this instance last read the secret
        n = rng.poisson(f.logins_per_minute * f.horizon_minutes)
        times = np.sort(rng.uniform(0, f.horizon_minutes, n))
        for t in times:
            total += 1
            if t - cache_at >= ttl:
                cache_at = t + 0.0  # periodic refresh just before this login
            if cfg.alternating:
                # The previous login keeps working until the next rotation, so a stale cached
                # copy is still a valid credential. A crash halfway changed a login nobody uses.
                continue
            stale = cache_at < t_finish  # cached before AWSCURRENT had the new password
            if not stale:
                continue
            if cfg.refresh_on_failure:
                cache_at = t
                if t >= t_finish:
                    continue  # the refresh got the new password
            failed += 1
    return failed, total, crashed


def run(trials: int = 1000, seed: int = 0, fleet: Fleet | None = None) -> dict[str, object]:
    f = fleet or Fleet()
    out = []
    for i, cfg in enumerate(CONFIGS):
        rng = np.random.default_rng([seed, i])
        fails = np.zeros(trials)
        crashed_fails = []
        total = 0
        for k in range(trials):
            fl, tot, crashed = one_rotation(cfg, f, rng)
            fails[k] = fl
            total += tot
            if crashed:
                crashed_fails.append(fl)
        out.append(
            {
                "config": cfg.name,
                "rotations_with_failures": float((fails > 0).mean()),
                "failed_logins_per_rotation_mean": float(fails.mean()),
                "failed_logins_per_rotation_p99": float(np.quantile(fails, 0.99)),
                "failed_logins_in_crashed_rotations_mean": float(np.mean(crashed_fails)) if crashed_fails else 0.0,
                "crashed_rotations": len(crashed_fails),
                "logins": total,
            }
        )
    return {"fleet": asdict(f), "trials": trials, "results": out}
