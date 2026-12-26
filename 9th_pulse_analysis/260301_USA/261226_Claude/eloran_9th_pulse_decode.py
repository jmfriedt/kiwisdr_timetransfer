#!/usr/bin/env python3
"""Decode eLoran ninth-pulse time messages from a KiwiSDR IQ WAV file (GNSS timestamps).

    pip install numpy scipy reedsolo
    python eloran_9th_pulse_decode.py 20260301T135904Z_100000_utah_iq.wav

Writes ninth_pulse_symbols.csv and messages.txt in the current directory.
The whole file is upsampled in memory: allow about 2 GB for a 2-minute recording.
"""
import argparse
import csv
import datetime as dt
import struct

import numpy as np
import reedsolo
from scipy.signal import fftconvolve, find_peaks

U = 16                       # upsampling factor
STEP = 50.625                # coarse symbol spacing, us
GPS_MINUS_UTC = 18           # seconds, valid for this 2026 recording


def read_kiwi_wav(path):
    """Return complex samples, fitted sample rate and GPS second-of-week of sample 0."""
    b = open(path, 'rb').read()
    p, n, last, data, stamps = 12, 0, None, [], []
    while p + 8 <= len(b):
        tag = b[p:p + 4]
        size = struct.unpack('<I', b[p + 4:p + 8])[0]
        body = b[p + 8:p + 8 + size]
        if tag == b'kiwi':                       # last_fix, dummy, gps_sec, gps_nsec
            last = struct.unpack('<BBII', body)
        elif tag == b'data':
            a = np.frombuffer(body, '<i2').astype(float)
            x = a[0::2] + 1j * a[1::2]
            if last and last[2]:                 # skip blocks without a timestamp
                stamps.append((n, last[2] + last[3] * 1e-9))
            data.append(x)
            n += len(x)
        p += 8 + size + (size & 1)
    if len(stamps) < 2:
        raise SystemExit('No GNSS timestamps in this file')
    s = np.array(stamps)
    slope, t0 = np.polyfit(s[:, 0], s[:, 1], 1)
    return np.concatenate(data), 1 / slope, t0


def upsample(x):
    n = len(x)
    N = 1 << int(np.ceil(np.log2(n)))
    X = np.fft.fft(x, N)
    Y = np.zeros(N * U, complex)
    Y[:N // 2] = X[:N // 2]
    Y[-N // 2:] = X[-N // 2:]
    return (np.fft.ifft(Y) * U)[:n * U]


def find_groups(xu, fu, threshold):
    """Detect pulses and keep the groups of exactly nine (8 navigation + 1 data)."""
    a = abs(xu)
    pk, _ = find_peaks(a, height=threshold, distance=int(0.6e-3 * fu))
    groups = [[pk[0]]]
    for prev, cur in zip(pk[:-1], pk[1:]):
        if (cur - prev) / fu < 2.3e-3:
            groups[-1].append(cur)
        else:
            groups.append([cur])
    return [g for g in groups if len(g) == 9], a


def measure_pulses(xu, a, fu, groups):
    """Matched filter with a template built from the strongest received navigation pulses."""
    W = int(0.3e-3 * fu)
    strongest = sorted(groups, key=lambda g: -np.median(a[g]))[:300]
    tm = np.zeros(2 * W + 1, complex)
    for g in strongest:
        for k in g[:8]:
            tm += xu[k - W:k + W + 1] * np.conj(xu[k]) / abs(xu[k])
    tm /= np.linalg.norm(tm)
    mf = fftconvolve(xu, np.conj(tm[::-1]), mode='same')
    am = abs(mf)

    def refine(i):
        j = i - 12 + np.argmax(am[i - 12:i + 13])
        y0, y1, y2 = am[j - 1:j + 2]
        d = 0.5 * (y0 - y2) / (y0 - 2 * y1 + y2)     # parabolic peak
        v = (mf[j] + d * (mf[j + 1] - mf[j - 1]) / 2
             + d * d * (mf[j + 1] - 2 * mf[j] + mf[j - 1]) / 2)
        return (j + d) / fu, v

    res = []
    for g in groups:
        tv = [refine(i) for i in g]
        t = np.array([q[0] for q in tv])
        v = np.array([q[1] for q in tv])
        tref = np.mean(t[:8] - 1e-3 * np.arange(8))
        res.append((tref, (t[8] - tref - 8e-3) * 1e6, v))  # time, 9th delay (us), peaks
    return res


def split_stations(times, T):
    """Cluster group times modulo the GRI."""
    off = times % T
    hist, edges = np.histogram(off, 600, (0, T))
    centres = []
    for i in np.argsort(hist)[::-1]:
        c = (edges[i] + edges[i + 1]) / 2
        if hist[i] > 0.03 * len(times) / 3 and all(abs(c - p) > 2e-3 for p in centres):
            centres.append(c)
    return [np.where(abs(off - c) < 0.7e-3)[0] for c in sorted(centres)]


def demodulate(meas, idx, times, T):
    """Turn each ninth pulse of one station into a symbol 0..31."""
    parity = np.floor(times[idx] / T).astype(int) % 2      # GRI A / GRI B
    theta = np.zeros(len(idx))
    for q in (0, 1):
        sel = np.where(parity == q)[0]
        V = np.array([meas[idx[i]][2] for i in sel])
        rel = V * np.conj(V[:, :1]) / abs(V[:, :1])
        code = np.sign(np.mean(rel[:, :8], 0).real)        # phase code, from the data
        print('  phase code', ''.join('+' if c > 0 else '-' for c in code))
        for i, v in zip(sel, V):
            ref = np.mean(v[:8] * code)                    # carrier reference
            theta[i] = np.degrees(np.angle(v[8] * code[7] / ref))
    delay = np.array([meas[i][1] for i in idx])
    offset = np.median((delay + 10) % STEP - 10)           # calibrate envelope delay
    m = np.clip(np.round((delay - offset - 4.4) / STEP), 0, 3).astype(int)
    x = (-theta - 22.5 * m) / 45
    k = np.round(x).astype(int) % 8
    env_res = delay - offset - 4.4 - STEP * m
    phase_res = (x - np.round(x)) * 45
    suspect = (abs(env_res) > 20) | (abs(phase_res) > 15)
    return 8 * m + k, suspect, phase_res, delay, theta


def reverse5(v):
    return int(format(int(v), '05b')[::-1], 2)


RS = reedsolo.RSCodec(15, nsize=31, c_exp=5, prim=0x29, fcr=1, generator=2)


def rs_decode(word, erasures):
    """word: 24 symbols with the coset removed. Returns (9 data symbols, errors) or None."""
    c = [reverse5(v) for v in word]
    full = c[:9] + [0] * 7 + c[9:]
    erase = [i if i < 9 else i + 7 for i in erasures]
    try:
        _, cw, _ = RS.decode(bytearray(full), erase_pos=erase)
    except reedsolo.ReedSolomonError:
        return None
    cw = list(cw)
    if any(cw[9:16]):                                      # padding must stay zero
        return None
    out = [reverse5(v) for v in cw[:9] + cw[16:]]
    errors = sum(a != b for i, (a, b) in enumerate(zip(out, word)) if i not in erasures)
    if 2 * errors + len(erasures) > 15:
        return None
    return out[:9], errors


def find_messages(sym, ok, suspect):
    """Try all 24 frame alignments and keep the one that decodes the most messages."""
    best = []
    for off in range(24):
        good = []
        for a in range(off, len(sym) - 23, 24):
            er = [i for i in range(24) if not ok[a + i] or suspect[a + i]]
            if len(er) > 15:
                continue
            r = rs_decode([(sym[a + i] - i) % 32 for i in range(24)], er)
            if r:
                bits = ''.join(format(v, '05b') for v in r[0])
                good.append((a, bits, r[1], len(er)))
        if len(good) > len(best):
            best = good
    return best


def describe(bits, T):
    """Return (sort key, epoch datetime, leap seconds, text) for a 45-bit message."""
    if bits[:4] != '1111':
        return None
    station = {'000': 'Master', '001': 'Secondary V', '010': 'Secondary W',
               '011': 'Secondary X', '100': 'Secondary Y', '101': 'Secondary Z',
               '111': 'Secondary T'}.get(bits[4:7], 'Unknown station')
    warn = 'leap second pending at year end' if bits[7] == '1' else 'no leap second pending'
    leap, mec = int(bits[8:14], 2), int(bits[14:45], 2)
    seconds = 24 * T * mec
    utc = dt.datetime(1958, 1, 1) + dt.timedelta(seconds=seconds - leap)
    return mec, station, utc, leap, seconds, warn


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('wav')
    ap.add_argument('--gri', type=int, default=5990)
    ap.add_argument('--threshold', type=float, default=3000, help='pulse detection level')
    args = ap.parse_args()
    T = args.gri * 1e-5

    x, fs, t0 = read_kiwi_wav(args.wav)
    print(f'{len(x)} samples, sample rate {fs:.3f} Hz')
    xu, fu = upsample(x), fs * U
    groups, a = find_groups(xu, fu, args.threshold)
    print(len(groups), 'nine-pulse groups')
    meas = measure_pulses(xu, a, fu, groups)
    times = np.array([m[0] for m in meas]) + t0            # GPS second of week

    symbol_rows, records, arrivals = [], [], {}
    for n, idx in enumerate(split_stations(times, T), 1):
        print(f'station {n}: {len(idx)} groups')
        sym, suspect, pres, delay, theta = demodulate(meas, idx, times, T)
        t = times[idx]
        start = t[0] + np.median((t - t[0] + T / 2) % T - T / 2)  # robust first time
        g = np.round((t - start) / T).astype(int)
        size = g.max() + 1
        S, ok, sus = np.zeros(size, int), np.zeros(size, bool), np.zeros(size, bool)
        S[g], ok[g], sus[g] = sym, True, suspect
        for row in zip(t, delay, theta, sym, pres, suspect):
            symbol_rows.append((f'{row[0]:.6f}', n, f'{row[1]:.2f}', f'{row[2]:.1f}',
                                int(row[3]), f'{row[4]:.1f}', int(row[5])))
        messages = find_messages(S, ok, sus)
        print(f'  {len(messages)} messages decoded')
        for a_, bits, nerr, ners in messages:
            info = describe(bits, T)
            if info is None:
                print('  other message type:', bits)
                continue
            mec, station, utc, leap, seconds, warn = info
            records.append((mec, bits[4:7], station, utc, leap, warn, nerr, ners))
            gps_epoch = (dt.datetime(1980, 1, 6) - dt.datetime(1958, 1, 1)).total_seconds()
            epoch_sow = (seconds - leap + GPS_MINUS_UTC - gps_epoch) % 604800
            arrivals.setdefault(station, []).append(start + a_ * T - epoch_sow)

    with open('ninth_pulse_symbols.csv', 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['gps_second_of_week', 'station', 'delay_us', 'phase_deg',
                    'symbol', 'phase_residual_deg', 'suspect'])
        w.writerows(sorted(symbol_rows, key=lambda r: float(r[0])))

    with open('messages.txt', 'w') as f:
        last = None
        for mec, _, station, utc, leap, warn, nerr, ners in sorted(records):
            if mec != last:
                f.write(f'\n{utc:%A %d %B %Y, %H:%M:%S.%f} UTC (epoch number {mec})\n')
                last = mec
            f.write(f'  {station}: time message; {leap} leap seconds; {warn}; '
                    f'{nerr} errors corrected, {ners} erasures\n')

    print(f'\n{len(records)} time messages written to messages.txt')
    for station, v in arrivals.items():
        print(f'{station}: arrives {np.median(v) * 1e3:.3f} ms after message epoch')


if __name__ == '__main__':
    main()
