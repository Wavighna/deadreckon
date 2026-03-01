"""The reference estimators again, flying many runs at once, for campaigns of a million.

The arithmetic follows nav/ins.py, loose_ekf.py and monitored_ekf.py line by line, with a leading axis for the
run. The scalar versions stay the definition: tests compare the two, and a sample of campaign failures
is replayed through the scalar one. Rounding differs in the last digits, so agreement is to a tolerance.
"""
from __future__ import annotations

import numpy as np

from .. import geo
from ..sensors.align import LSB as LSB_ALIGN, SIGMA as ALIGN_SIGMA
from ..sensors.gnss import LSB_RANGE, LSB_RATE
from ..sensors.imu import LSB_THETA, LSB_V
from ..types import Flags
from ..nav import loose_ekf as L, monitored_ekf as M
from ..nav.ins import (ACCEL_BIAS, ACCEL_INRUN, ARW, GYRO_BIAS, GYRO_INRUN, SCALE, TAU_GNSS, TAU_INRUN, VRW, INS)

DT, EPOCH, BLOCK = 0.02, 50, INS.cov_every  # s, IMU samples per GNSS epoch, IMU samples per covariance step
EYE = np.eye(18)


def _skew(a):
    out = np.zeros(a.shape[:-1] + (3, 3))
    out[..., 0, 1], out[..., 0, 2], out[..., 1, 2] = -a[..., 2], a[..., 1], -a[..., 0]
    out[..., 1, 0], out[..., 2, 0], out[..., 2, 1] = a[..., 2], -a[..., 1], a[..., 0]
    return out


def _exp(rv):
    x, y, z = rv[..., 0], rv[..., 1], rv[..., 2]
    a2 = x * x + y * y + z * z
    s, c = 1 - a2 / 6 * (1 - a2 / 20), 0.5 - a2 / 24
    out = np.empty(rv.shape[:-1] + (3, 3))
    out[..., 0, 0], out[..., 0, 1], out[..., 0, 2] = 1 - c * (y * y + z * z), c * x * y - s * z, c * x * z + s * y
    out[..., 1, 0], out[..., 1, 1], out[..., 1, 2] = c * x * y + s * z, 1 - c * (x * x + z * z), c * y * z - s * x
    out[..., 2, 0], out[..., 2, 1], out[..., 2, 2] = c * x * z - s * y, c * y * z + s * x, 1 - c * (x * x + y * y)
    return out


def _cross(a, b):
    out = np.empty(np.broadcast_shapes(a.shape, b.shape))
    out[..., 0] = a[..., 1] * b[..., 2] - a[..., 2] * b[..., 1]
    out[..., 1] = a[..., 2] * b[..., 0] - a[..., 0] * b[..., 2]
    out[..., 2] = a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]
    return out


def _mv(m, v):
    return (m @ v[..., None])[..., 0]


class Filters:
    """The state of n inertial solutions."""
    FIELDS = ("p", "v", "C", "bg", "ba", "bn", "P")

    def __init__(self, n):
        self.p, self.v, self.bg, self.ba, self.bn = (np.zeros((n, 3)) for _ in range(5))
        self.C, self.P = np.zeros((n, 3, 3)), np.zeros((n, 18, 18))

    def take(self, i):
        out = Filters.__new__(Filters)
        for k in self.FIELDS:
            setattr(out, k, getattr(self, k)[i])
        return out

    def put(self, i, other, j=slice(None)):
        for k in self.FIELDS:
            getattr(self, k)[i] = getattr(other, k)[j]


class Place:
    """Where each run happens: Earth's rotation and gravity there."""

    def __init__(self, home):
        lat, lon, alt = (np.array([getattr(h, k) for h in home]) for k in ("lat", "lon", "alt"))
        self.R, self.origin = geo.ned_to_ecef(lat, lon), geo.ecef(lat, lon, alt)
        self.w = geo.earth_rate_ned(self.R)
        self.W, self.Cw = _skew(self.w), _exp(-self.w * DT)

    def take(self, i):
        out = Place.__new__(Place)
        for k, v in vars(self).items():
            setattr(out, k, v[i])
        return out


def _propagate(f: Filters, where: Place, dtheta, dv):
    """INS.propagate for BLOCK samples, then INS.flush. dtheta and dv are (BLOCK, n, 3)."""
    n = len(f.p)
    g = geo.gravity_ned(f.p, where.origin, where.R)
    total, turn = np.zeros((n, 3)), np.zeros(n)
    bias_g, bias_a, w2 = f.bg * DT, f.ba * DT, 2 * where.w
    for k in range(len(dtheta)):
        dth, d = dtheta[k] - bias_g, dv[k] - bias_a
        dvn = _mv(f.C, d + 0.5 * _cross(dth, d))
        v0 = f.v
        f.v = v0 + dvn + (g - _cross(w2, v0)) * DT
        f.p = f.p + 0.5 * DT * (v0 + f.v)
        f.C = where.Cw @ (f.C @ _exp(dth))
        total += dvn
        turn += np.abs(dth).sum(-1)
    dt = len(dtheta) * DT
    F = np.zeros((n, 18, 18))
    F[:, 0, 3] = F[:, 1, 4] = F[:, 2, 5] = dt
    F[:, 3:6, 6:9] = -_skew(total)
    F[:, 3:6, 3:6] = -2 * where.W * dt
    schuler = 9.8 / 6.37e6
    F[:, 3, 0] = F[:, 4, 1] = -schuler * dt
    F[:, 5, 2] = 2 * schuler * dt
    F[:, 3:6, 12:15] = F[:, 6:9, 9:12] = -f.C * dt
    F[:, 6:9, 6:9] = -where.W * dt
    Phi = EYE + F + 0.5 * (F @ F)
    P = Phi @ f.P @ Phi.transpose(0, 2, 1)
    d = np.zeros((n, 18))
    d[:, 3:6] = (VRW ** 2 * dt + (SCALE * np.abs(total).max(-1)) ** 2)[:, None]
    d[:, 6:9] = (ARW ** 2 * dt + (SCALE * turn) ** 2)[:, None]
    d[:, 9:12] = 2 * GYRO_INRUN ** 2 * dt / TAU_INRUN
    d[:, 12:15] = 2 * ACCEL_INRUN ** 2 * dt / TAU_INRUN
    i = np.arange(18)
    P[:, i, i] += d
    f.P = 0.5 * (P + P.transpose(0, 2, 1))
    f.C = 1.5 * f.C - 0.5 * (f.C @ f.C.transpose(0, 2, 1) @ f.C)


def _fix(f: Filters, where: Place, sky):
    """loose_ekf.least_squares_fix with a weight of 0 for satellites that are not there."""
    use, pr, prr, sat, vel = sky
    w = use.astype(float)
    p, clock = f.p, np.zeros(len(f.p))
    for _ in range(3):
        los = sat - p[:, None]
        rng = np.sqrt((los * los).sum(-1))
        A = np.concatenate([-los / rng[..., None], np.ones(rng.shape + (1,))], -1)
        Aw = (A * w[..., None]).transpose(0, 2, 1)
        N = np.linalg.inv(Aw @ A)
        dx = _mv(N, _mv(Aw, pr - rng - clock[:, None]))
        p, clock = p + dx[:, :3], clock + dx[:, 3]
    v = _mv(N, _mv(Aw, prr + (A[..., :3] * vel).sum(-1)))
    return p, v[:, :3], N[:, :3, :3]


def _age(f: Filters, N, dt, first=None):
    """LooseEKF.fix's start-up and age_gnss_error."""
    if first is not None and first.any():
        f.P[first, 15:, 15:] = L.SIGMA_SLOW ** 2 * N[first]
    a = np.exp(-dt / TAU_GNSS)
    f.bn = a[:, None] * f.bn
    f.P[:, 15:, :] *= a[:, None, None]
    f.P[:, :, 15:] *= a[:, None, None]
    f.P[:, 15:, 15:] += (L.SIGMA_SLOW ** 2 * (1 - a * a))[:, None, None] * N


def _innovation(f: Filters, fix):
    p, v, N = fix
    r = np.concatenate([p - f.p - f.bn, v - f.v], -1)
    HP = np.concatenate([f.P[:, :3] + f.P[:, 15:], f.P[:, 3:6]], 1)
    S = np.concatenate([HP[:, :, :3] + HP[:, :, 15:], HP[:, :, 3:6]], 2)
    S[:, :3, :3] += L.SIGMA_CODE ** 2 * N
    S[:, 3:, 3:] += L.SIGMA_RATE ** 2 * N
    return r, S, HP, (r * np.linalg.solve(S, r[..., None])[..., 0]).sum(-1)


def _correct(f: Filters, go, r, S, HP):
    """INS.correct for the runs in the boolean mask `go`."""
    if not go.any():
        return
    r, S, HP, P = r[go], S[go], HP[go], f.P[go]
    K = np.linalg.solve(S, HP).transpose(0, 2, 1)
    x = _mv(K, r)
    HPH = np.concatenate([HP[:, :, :3] + HP[:, :, 15:], HP[:, :, 3:6]], 2)
    A = EYE - K @ L.H
    P = A @ P @ A.transpose(0, 2, 1) + K @ (S - HPH) @ K.transpose(0, 2, 1)
    f.P[go] = 0.5 * (P + P.transpose(0, 2, 1))
    f.p[go] += x[:, 0:3]
    f.v[go] += x[:, 3:6]
    f.C[go] = _exp(x[:, 6:9]) @ f.C[go]
    f.bg[go] += x[:, 9:12]
    f.ba[go] += x[:, 12:15]
    f.bn[go] += x[:, 15:18]


class Trails:
    """What every run reported, at 5 Hz from t = 0.2 s: p (T,n,3), P (T,n,3,3), flags (T,n)."""

    def __init__(self, steps, n):
        self.p, self.P, self.flags = np.empty((steps, n, 3)), np.empty((steps, n, 3, 3)), np.empty((steps, n), int)
        self.t = (np.arange(steps) + 1) * BLOCK * DT
        # Six-dimensional innovation *before* gating. No statistic where no fix was made.
        self.nis = np.full((steps * BLOCK // EPOCH, n), np.nan)


def fly(name, home, align, imu, heard) -> Trails:
    """Runs one reference estimator over n runs.

    align (n,10), imu (T,n,6) and `heard` {visible, pr, prr, sat_pos, sat_vel} are the integers from env.Flights,
    lined up so that column i is run i.
    """
    with np.errstate(all="ignore"):  # see nav/ins.py about spurious flags on macOS
        return _fly(name, home, align, imu, heard)


def _fly(name, home, align, imu, heard):
    n, where = len(home), Place(home)
    main = Filters(n)
    a = align * LSB_ALIGN
    main.p, main.v = a[:, :3].copy(), a[:, 3:6].copy()
    main.C = geo.qrot(a[:, 6:] / np.sqrt((a[:, 6:] ** 2).sum(-1, keepdims=True)))
    main.P[:, :9, :9] = np.diag(ALIGN_SIGMA ** 2)
    for i, b in ((9, GYRO_BIAS), (12, ACCEL_BIAS)):
        for j in range(3):
            main.P[:, i + j, i + j] = b ** 2
    out = Trails(len(imu) // BLOCK, n)
    flags = np.full(n, int(Flags.COASTING if name == "dead_reckoning" else Flags.NOMINAL))
    watch = _Watch(n) if name == "monitored_ekf" else None
    t_gnss = np.zeros(n)

    for e in range(len(imu) // EPOCH):
        x = imu[e * EPOCH:(e + 1) * EPOCH]
        dtheta, dv = x[..., :3] * LSB_THETA, x[..., 3:] * LSB_V
        for b in range(EPOCH // BLOCK):
            s = slice(b * BLOCK, (b + 1) * BLOCK)
            _propagate(main, where, dtheta[s], dv[s])
            if b < EPOCH // BLOCK - 1:
                k = e * (EPOCH // BLOCK) + b
                out.p[k], out.P[k], out.flags[k] = main.p, main.P[:, :3, :3], flags
        if watch:
            watch.propagate(where, dtheta, dv)
        t = (e + 1) * EPOCH * DT
        if name != "dead_reckoning" and e < len(heard["pr"]):
            use = heard["visible"][e]
            ok = np.flatnonzero(use.sum(-1) >= 4)
            if len(ok):
                R, origin = where.R[ok], where.origin[ok]
                sky = (use[ok], heard["pr"][e][ok] * LSB_RANGE, heard["prr"][e][ok] * LSB_RATE,
                       (heard["sat_pos"][e][ok] * 0.125 - origin[:, None]) @ R, (heard["sat_vel"][e][ok] * 1e-4) @ R)
                f, here = main.take(ok), where.take(ok)
                fix, dt = _fix(f, here, sky), t - t_gnss[ok]
                t_gnss[ok] = t
                _age(f, fix[2], dt, first=f.P[:, 15, 15] == 0)
                r, S, HP, nis = _innovation(f, fix)
                out.nis[e, ok] = nis
                if watch is None:
                    good = nis < L.GATE
                    _correct(f, good, r, S, HP)
                    flags[ok] = np.where(good, int(Flags.NOMINAL), int(Flags.COASTING))
                else:
                    flags[ok] = watch.epoch(ok, f, fix, dt, t, r, S, HP, nis, flags[ok])
                main.put(ok, f)
        k = (e + 1) * (EPOCH // BLOCK) - 1
        out.p[k], out.P[k], out.flags[k] = main.p, main.P[:, :3, :3], flags
    return out


class _Watch:
    """MonitoredEKF's witnesses and its decisions. Slot s of run i lives at row i * WITNESSES + s."""

    def __init__(self, n):
        self.f = Filters(n * M.WITNESSES)
        self.born = np.full((n, M.WITNESSES), np.inf)  # inf: empty
        self.t_witness, self.count = np.zeros(n), np.zeros(n, int)
        self.coasting, self.jumped = np.zeros(n, bool), np.zeros(n, bool)
        self.offset = np.full((n, 3), np.nan)

    def propagate(self, where, dtheta, dv):
        run, slot = np.nonzero(np.isfinite(self.born))
        if not len(run):
            return
        rows = run * M.WITNESSES + slot
        f, here = self.f.take(rows), where.take(run)
        for b in range(EPOCH // BLOCK):
            s = slice(b * BLOCK, (b + 1) * BLOCK)
            _propagate(f, here, dtheta[s][:, run], dv[s][:, run])
        self.f.put(rows, f)

    def epoch(self, ok, f, fix, dt, t, r, S, HP, nis, flags):
        """One GNSS epoch for the runs `ok`, whose main filters are `f`. Returns their new flags."""
        coasting = self.coasting[ok]
        good = np.where(coasting, False, nis < L.GATE)
        flags = np.where(coasting, flags, np.where(good, int(Flags.NOMINAL), int(Flags.COASTING)))

        # try_readmit
        c = np.flatnonzero(coasting)
        readmit = np.zeros(len(ok), bool)
        if len(c):
            i = ok[c]
            offset, slip = fix[0][c] - f.p[c], (fix[1][c] - f.v[c]) * dt[c, None]
            moved = np.abs(offset - self.offset[i] - slip).max(-1) > M.JUMP  # false while offset is NaN
            self.jumped[i] |= moved
            self.offset[i] = offset
            self.count[i] = np.where(self.jumped[i] & (nis[c] < M.READMIT), self.count[i] + 1, 0)
            back = self.count[i] >= M.READMIT_COUNT
            readmit[c[back]] = True
            self.coasting[i[back]], self.count[i[back]], self.t_witness[i[back]] = False, 0, t
            flags[c[back]] = int(Flags.NOMINAL)
        _correct(f, good | readmit, r, S, HP)

        # The rest of on_gnss, for runs that were trusting GNSS when this epoch arrived.
        a = np.flatnonzero(~coasting)
        if not len(a):
            return flags
        run, slot = np.nonzero(np.isfinite(self.born[ok[a]]))
        proof = np.full(len(a), -1)
        if len(run):
            rows = ok[a][run] * M.WITNESSES + slot
            w, N = self.f.take(rows), fix[2][a][run]
            _age(w, N, dt[a][run])
            self.f.bn[rows], self.f.P[rows] = w.bn, w.P
            suspicious = _innovation(w, (fix[0][a][run], fix[1][a][run], N))[3] > M.ALARM
            born = np.where(suspicious, self.born[ok[a]][run, slot], np.inf)
            for j in np.unique(run[suspicious]):  # the oldest witness that can prove it
                mine = np.flatnonzero(run == j)
                proof[j] = rows[mine[np.argmin(born[mine])]]
        i = ok[a]
        self.count[i] = np.where(proof >= 0, self.count[i] + 1, 0)
        alarm = self.count[i] >= M.ALARM_COUNT
        if alarm.any():
            f.put(a[alarm], self.f, proof[alarm])
            flags[a[alarm]] = int(Flags.COASTING | Flags.SPOOF_DETECTED)
            hit = i[alarm]
            self.born[hit], self.offset[hit], self.jumped[hit] = np.inf, np.nan, False
            self.coasting[hit], self.count[hit] = True, 0
        due = ~alarm & (t - self.t_witness[i] >= M.WITNESS_PERIOD)
        if due.any():
            j = i[due]
            b = self.born[j]
            full = np.isfinite(b).all(-1)
            slot = np.where(full, np.argmin(b, -1), np.argmax(~np.isfinite(b), -1))  # an empty slot, else the oldest
            self.f.put(j * M.WITNESSES + slot, f, a[due])
            self.born[j, slot] = t
            self.t_witness[j] = t
        return flags
