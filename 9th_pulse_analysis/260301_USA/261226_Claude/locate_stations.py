#!/usr/bin/env python3
"""Estimate the Master, X and Y positions from arrival times, with honest error bars.

    pip install numpy scipy geographiclib
    python locate_stations.py      (needs <name>_eloran_messages.csv for each receiver)

Residuals are printed for each receiver; with only three they are zero by construction.
Model per station:  arrival = T0 + distance(receiver, station) / V
Add a fourth receiver by adding a line to RECEIVERS (any number is supported).
If you have T0 from an INDEPENDENT source, put it in KNOWN_T0 (ms).
"""
import csv

import numpy as np
from geographiclib.geodesic import Geodesic
from scipy.optimize import least_squares

V = 299.69                                   # km/ms
SIGMA_US = 20                                # assumed 1-sigma arrival error per receiver
RECEIVERS = {                                # name: (latitude, longitude)
    'Utah': (41.59, -112.27),
    'Seattle': (47.42, -122.03),
    'USA': (35.60, -117.80),
    'Nebraska': (40.792, -96.707),
}
STATIONS = ['Master', 'Secondary X', 'Secondary Y']
KNOWN_T0 = {}                                # e.g. {'Secondary Y': 31.290}
REFERENCE = {                                # former Loran-C sites, comparison only
    'Master': (47.06336, -119.74416),        # George, WA
    'Secondary X': (39.55194, -118.83194),   # Fallon, NV
    'Secondary Y': (48.74405, -109.98156),   # Havre, MT
}
TRIAL_SITES = {                              # possible extra receivers, for planning only
    'Saskatoon': (52.13, -106.67), 'Bismarck': (46.81, -100.78),
    'Denver': (39.74, -104.99), 'Calgary': (51.05, -114.07),
}


def geo(a, b):
    g = Geodesic.WGS84.Inverse(a[0], a[1], b[0], b[1])
    return g['s12'] / 1000, np.radians(g['azi1'])


def read_arrivals(names):
    """Per station: {receiver: arrival ms}; receivers that did not decode it are left out."""
    out = {s: {} for s in STATIONS}
    for n in names:
        with open(f'{n}_eloran_messages.csv') as f:
            rows = list(csv.DictReader(f))
        for s in STATIONS:
            v = [float(r['arrival_after_epoch_ms']) for r in rows if r['station'] == s]
            if v:
                out[s][n] = np.median(v)
    return out


def solve(times, points, known_t0=None):
    def residual(q):
        t0 = q[2] if known_t0 is None else known_t0
        return np.array([(t0 + geo(p, q[:2])[0] / V - t) * V for p, t in zip(points, times)])

    n = 2 if known_t0 is not None else 3
    best = None
    for lat in (33, 41, 49):                 # several starting points
        for lon in (-125, -115, -105):
            start = [lat, lon, times.min() - 2][:n]
            r = least_squares(residual, start, bounds=([15, -170, -200][:n], [75, -60, 200][:n]))
            if best is None or r.cost < best.cost - 1e-6:
                best = r
    return best.x


def error_ellipse(pos, points, sigma_us, t0_known=False):
    """95 % error ellipse (semi-major, semi-minor, km) from the geometry at pos."""
    rows = []
    for p in points:
        az = geo(pos, p)[1]                  # direction from station to receiver
        row = [-np.cos(az), -np.sin(az), 1.0]
        rows.append(row[:2] if t0_known else row)
    H = np.array(rows)
    cov = np.linalg.inv(H.T @ H)[:2, :2] * (sigma_us * 0.29969) ** 2
    minor, major = np.sqrt(5.991 * np.linalg.eigvalsh(cov))
    return major, minor


def main():
    data = read_arrivals(list(RECEIVERS))
    for s in STATIONS:
        names = list(data[s])
        points = [RECEIVERS[n] for n in names]
        times = np.array([data[s][n] for n in names])
        t0 = KNOWN_T0.get(s)
        q = solve(times, points, t0)
        major, minor = error_ellipse(q[:2], points, SIGMA_US, t0 is not None)
        print(f'\n{s}: {q[0]:.3f}, {q[1]:.3f}   T0 {q[2] if t0 is None else t0:.3f} ms')
        print(f'  95% ellipse at {SIGMA_US} us: {major:.0f} x {minor:.0f} km (half-axes)')
        t = q[2] if t0 is None else t0
        res = [(t - v + geo(p, q[:2])[0] / V) * -1000 for p, v in zip(points, times)]
        print('  receivers: ' + ', '.join(f'{n} {r:+.0f} us' for n, r in zip(names, res)))
        ref = REFERENCE[s]
        site_t0 = np.array([v - geo(p, ref)[0] / V for p, v in zip(points, times)])
        print(f'  {geo(q[:2], ref)[0]:.0f} km from reference site; residuals if at that site (us): '
              + ', '.join(f'{n} {(v - site_t0.mean()) * 1000:+.0f}' for n, v in zip(names, site_t0)))
        if t0 is None:
            m2, n2 = error_ellipse(q[:2], points, SIGMA_US, True)
            print(f'  if T0 were independently known: {m2:.0f} x {n2:.0f} km')
        for name, p in TRIAL_SITES.items():
            m4, n4 = error_ellipse(q[:2], points + [p], SIGMA_US, t0 is not None)
            print(f'  adding a receiver at {name:<9}: {m4:.0f} x {n4:.0f} km')


if __name__ == '__main__':
    main()
