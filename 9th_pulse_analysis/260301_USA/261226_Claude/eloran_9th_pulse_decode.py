#!/usr/bin/env python3
"""Decode eLoran ninth-pulse time messages from a KiwiSDR IQ WAV file (GNSS timestamps).
Version 2: finds weak stations by folding over the GRI and demodulates every GRI.

    pip install numpy scipy reedsolo
    python eloran_9th_pulse_decode.py 20260301T135904Z_100000_utah_iq.wav

Writes <name>_symbols.csv, <name>_messages.csv and <name>_messages.txt (--prefix),
plus <name>_corrections.csv when differential phase corrections are received.
The whole file is upsampled in memory: allow about 2 GB for a 2-minute recording.
"""
import argparse
import csv
import datetime as dt
import struct

import numpy as np
import reedsolo
from scipy.signal import fftconvolve

U = 16                       # upsampling factor
STEP = 50.625                # coarse symbol spacing, us
MAX_LOAD = 11                # 2*errors + erasures; leaves at least 4 parity symbols as a check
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


CODES = {'master': ('++--+-+-', '+--+++++'), 'secondary': ('+++++--+', '+-+-++--')}
DELAYS = np.array([1.25e-6 * (i % 8) + STEP * 1e-6 * (i // 8) for i in range(32)])


def pulse_template(xu, fu):
    """Average shape of the strongest pulses in the recording."""
    a = abs(xu)
    W = int(0.3e-3 * fu)
    tm = np.zeros(2 * W + 1, complex)
    taken, count = np.zeros(len(a), bool), 0
    candidates = np.where(a > 0.7 * np.percentile(a, 99.9))[0]
    for i in candidates[np.argsort(a[candidates])[::-1]]:
        if count == 600:
            break
        if taken[i] or i < W or i + W >= len(a):
            continue
        taken[i - W:i + W] = True
        tm += xu[i - W:i + W + 1] * np.conj(xu[i]) / a[i]
        count += 1
    return tm / np.linalg.norm(tm)


class Signal:
    def __init__(self, mf, fu, t0):
        self.mf, self.fu, self.t0 = mf, fu, t0

    def at(self, gps):
        """Matched-filter output at GPS times (linear interpolation)."""
        p = (np.asarray(gps) - self.t0) * self.fu
        i = np.floor(p).astype(int)
        w = p - i
        return self.mf[i] * (1 - w) + self.mf[i + 1] * w


def find_stations(sig, T, n_gri, max_stations):
    """Fold the phase-coded 8-pulse correlation over the whole recording."""
    first = int(np.ceil(sig.t0 / T))
    gri = np.arange(first, first + n_gri)
    found = []
    taus = np.arange(0, T, 20e-6)
    maps = {}
    for role, codes in CODES.items():
        for flip in (0, 1):
            score = np.zeros(len(taus))
            for q in (0, 1):
                ns = gri[gri % 2 == q]
                code = codes[q ^ flip]
                for part in np.array_split(ns, 8):
                    acc = 0
                    for k, c in enumerate(code):
                        acc = acc + (1 if c == '+' else -1) * sig.at(part[:, None] * T + taus + k * 1e-3)
                    score += (abs(acc) ** 2).sum(0)
            maps[role, flip] = score / len(gri)
    floor = np.median(np.array(list(maps.values())))
    for _ in range(max_stations):
        (role, flip), score = max(maps.items(), key=lambda kv: kv[1].max())
        tau = taus[np.argmax(score)]
        if score.max() < 8 * floor:
            break
        # refine delay on a fine grid
        fine = tau + np.arange(-40e-6, 40e-6, 0.25e-6)
        codes = CODES[role]
        acc_pow = np.zeros(len(fine))
        for q in (0, 1):
            ns = gri[gri % 2 == q]
            acc = sum((1 if c == '+' else -1) * sig.at(ns[:, None] * T + fine + k * 1e-3)
                      for k, c in enumerate(codes[q ^ flip]))
            acc_pow += (abs(acc) ** 2).sum(0)
        tau = fine[np.argmax(acc_pow)]
        found.append((role, flip, tau, score.max() / floor))
        for m in maps.values():                 # blank this station before the next search
            d = (taus - tau + T / 2) % T - T / 2
            m[abs(d) < 11e-3] = 0
    return found, gri


def demodulate(sig, T, gri, role, flip, tau):
    """Maximum-likelihood choice among the 32 ninth-pulse signals for every GRI."""
    codes = np.array([[1 if c == '+' else -1 for c in code] for code in CODES[role]])
    code = codes[(gri % 2) ^ flip]
    start = gri * T + tau
    nav = sig.at(start[:, None] + 1e-3 * np.arange(8))
    ref = (nav * code).mean(1)                              # carrier phase and amplitude
    resid = (abs(nav * code - ref[:, None]) ** 2).mean(1)
    power = abs(ref) ** 2 + 1e-12
    snr = power / (resid + 1e-12)
    ninth = sig.at(start[:, None] + 8e-3 + DELAYS)          # one column per symbol
    score = np.real(ninth * np.conj(ref * code[:, 7])[:, None] * np.exp(2j * np.pi * 100e3 * DELAYS))
    order = np.argsort(score, 1)
    rows = np.arange(len(gri))
    sym = order[:, -1]
    margin = (score[rows, sym] - score[rows, order[:, -2]]) / power
    quality = score[rows, sym] / power                    # about 1 for a clean ninth pulse
    bad = (snr < 1) | (quality < 0.5) | (quality > 1.6)
    conf = np.where(bad, -1.0, margin * np.sqrt(snr))
    return sym, conf, snr, quality


def find_messages(sym, conf):
    """Try all 24 alignments; erase the least reliable symbols only as far as needed."""
    best = []
    for off in range(24):
        good = []
        for a in range(off, len(sym) - 23, 24):
            word = [(sym[a + i] - i) % 32 for i in range(24)]
            weakest = [int(i) for i in np.argsort(conf[a:a + 24])]
            for n_er in (0, 2, 4, 6, 8, 10, 11):
                r = rs_decode(word, weakest[:n_er])
                if r:
                    bits = ''.join(format(v, '05b') for v in r[0])
                    good.append((a, bits, r[1], n_er))
                    break
        if len(good) > len(best):
            best = good
    return best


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
    if 2 * errors + len(erasures) > MAX_LOAD:
        return None
    return out[:9], errors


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


QUALITY = ['< 15 ns', '15-40 ns', '40-200 ns', '> 200 ns']          # ranges partly inferred
AGE = ['< 6 min', '6-20 min', '20-60 min', '1-2 h', '3-6 h', '6-12 h', '12-24 h', '> 24 h']


def parse_correction(bits):
    """Type 0000, differential phase correction (Dykstra and Peterson, 2006). None if other type."""
    if bits[:4] != '0000':
        return None

    def ns(field):                  # 11-bit two's complement, 2 ns steps; -1024 = do not use
        v = int(field, 2)
        v -= 2048 if v >= 1024 else 0
        return None if v == -1024 else 2 * v

    number = int(bits[14:17], 2)
    first = 2 * number + 1 if number < 6 else None                    # codes 6 and 7 unused
    return {'reference_station': int(bits[4:14], 2),
            'corrections': [(first, ns(bits[23:34])),
                            (first + 1 if first else None, ns(bits[34:45]))],
            'skywave_warning': int(bits[17]),
            'time_base_quality': QUALITY[int(bits[18:20], 2)],
            'age': AGE[int(bits[20:23], 2)]}


def phase_correction(bits):
    """One-line readable form of a type 0000 message."""
    c = parse_correction(bits)
    if c is None:
        return None
    values = ', '.join(f'#{n}: ' + ('do not use' if v is None else f'{v:+d} ns')
                       for n, v in c['corrections'])
    return (f"phase correction: reference station {c['reference_station']}; {values}; "
            f"skywave warning {'ON' if c['skywave_warning'] else 'off'}; "
            f"time base {c['time_base_quality']}; age {c['age']}")


def write_corrections(prefix, others, anchors, T):
    """others: (station number, frame GRI index, bits, errors, erasures)."""
    rows = []
    for num, frame, bits, nerr, ners in others:
        c = parse_correction(bits)
        if c is None or num not in anchors:
            continue
        frame0, count0, station, leap = anchors[num]           # from a time message
        count = count0 + round((frame - frame0) / 24)
        utc = dt.datetime(1958, 1, 1) + dt.timedelta(seconds=24 * T * count - leap)
        for n, v in c['corrections']:
            rows.append([utc.isoformat() + 'Z', count, station, c['reference_station'], n,
                         '' if v is None else v, int(v is not None), c['skywave_warning'],
                         c['time_base_quality'], c['age'], nerr, ners, bits])
    if not rows:
        return
    rows.sort(key=lambda r: (r[1], r[2], r[4] or 0))
    with open(prefix + '_corrections.csv', 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['epoch_utc', 'epoch_count', 'transmitter', 'reference_station',
                    'correction_number', 'value_ns', 'usable', 'skywave_warning',
                    'time_base_quality', 'age', 'errors_corrected', 'erasures', 'bits_45'])
        w.writerows(rows)
    print('\nPhase correction summary (reference station, correction number):')
    for key in sorted({(r[3], r[4] or 0) for r in rows}):
        sel = [r for r in rows if (r[3], r[4] or 0) == key]
        vals = [r[5] for r in sel if r[6]]
        text = (f'{min(vals):+d} to {max(vals):+d} ns, median {np.median(vals):+.0f} ns'
                if vals else 'do not use')
        print(f'  station {key[0]}, #{key[1]}: {len(sel)} receptions, {text}')


def encode(data):
    """9 data symbols -> the 24 symbols as transmitted (parity and coset added)."""
    msg = [reverse5(v) for v in data] + [0] * 7
    cw = list(RS.encode(bytearray(msg)))
    return [(reverse5(v) + i) % 32 for i, v in enumerate(cw[:9] + cw[16:])]


def check_partial_frames(sym, conf, messages):
    """Predict the time messages cut off at either end and count matching symbols."""
    if not messages or messages[0][1][:4] != '1111':
        return
    a0, bits0 = messages[0][0], messages[0][1]
    for start in range(a0 % 24 - 24, len(sym), 24):
        have = [i for i in range(24) if 0 <= start + i < len(sym) and conf[start + i] >= 0]
        if not have or any(m[0] == start for m in messages):
            continue
        count = int(bits0[14:], 2) + (start - a0) // 24
        bits = bits0[:14] + format(count, '031b')
        expected = encode([int(bits[5 * i:5 * i + 5], 2) for i in range(9)])
        same = sum(int(sym[start + i]) == expected[i] for i in have)
        print(f'  incomplete frame, epoch {count}: {same} of {len(have)} received symbols '
              f'match the predicted time message')


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('wav')
    ap.add_argument('--gri', type=int, default=5990)
    ap.add_argument('--prefix', default='eloran')
    args = ap.parse_args()
    T = args.gri * 1e-5

    x, fs, t0 = read_kiwi_wav(args.wav)
    print(f'{len(x)} samples, sample rate {fs:.3f} Hz')
    xu, fu = upsample(x), fs * U
    mf = fftconvolve(xu, np.conj(pulse_template(xu, fu)[::-1]), mode='same')
    sig = Signal(np.pad(mf, (0, int(3 * T * fu))), fu, t0)      # zeros past the end become erasures
    n_gri = int(len(x) / fs / T)
    stations, gri = find_stations(sig, T, n_gri, max_stations=3)

    symbol_rows, records, others, anchors = [], [], [], {}
    gps_epoch = (dt.datetime(1980, 1, 6) - dt.datetime(1958, 1, 1)).total_seconds()
    for num, (role, flip, tau, strength) in enumerate(stations, 1):
        sym, conf, snr, quality = demodulate(sig, T, gri, role, flip, tau)
        messages = find_messages(sym, conf)
        total = len(sym) // 24
        print(f'station {num} ({role} phase code): offset {tau * 1e3:.4f} ms, fold strength {strength:.0f}, '
              f'median SNR {10 * np.log10(np.median(snr)):.1f} dB, {len(messages)} of about {total} messages')
        check_partial_frames(sym, conf, messages)
        for n, s, c, q, z in zip(gri, sym, conf, snr, quality):
            if n * T + tau + 0.01 > t0 + len(x) / fs:
                continue
            symbol_rows.append((f'{n * T + tau:.6f}', num, int(s), f'{10 * np.log10(q):.1f}', f'{z:.2f}', f'{c:.2f}'))
        for a_, bits, nerr, ners in messages:
            info = describe(bits, T)
            if info is None:
                text = phase_correction(bits) or f'unknown type {bits[:4]}, raw bits {bits}'
                print(f'  GRI {gri[a_]} ({nerr} errors, {ners} erasures): {text}')
                others.append((num, int(gri[a_]), bits, nerr, ners))
                continue
            mec, station, utc, leap, seconds, warn = info
            anchors.setdefault(num, (int(gri[a_]), mec, station, leap))
            sow = (seconds - leap + GPS_MINUS_UTC - gps_epoch) % 604800
            arrival = (gri[a_] * T + tau - sow) * 1e3
            records.append((mec, bits[4:7], station, utc, leap, warn, nerr, ners, arrival, bits))

    p = args.prefix
    with open(p + '_symbols.csv', 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['gps_second_of_week', 'station', 'symbol', 'snr_db', 'quality', 'confidence'])
        w.writerows(sorted(symbol_rows, key=lambda r: float(r[0])))
    with open(p + '_messages.csv', 'w', newline='') as f:
        w = csv.writer(f)
        w.writerow(['epoch_utc', 'epoch_count', 'station', 'leap_seconds', 'leap_warning',
                    'errors_corrected', 'erasures', 'arrival_after_epoch_ms', 'bits_45'])
        for mec, _, st, utc, leap, warn, nerr, ners, arr, bits in sorted(records):
            w.writerow([utc.isoformat() + 'Z', mec, st, leap, bits[7], nerr, ners, f'{arr:.4f}', bits])
    with open(p + '_messages.txt', 'w') as f:
        last = None
        for mec, _, st, utc, leap, warn, nerr, ners, arr, bits in sorted(records):
            if mec != last:
                f.write(f'\n{utc:%A %d %B %Y, %H:%M:%S.%f} UTC (epoch number {mec})\n')
                last = mec
            f.write(f'  {st}: time message; {leap} leap seconds; {warn}; '
                    f'{nerr} errors corrected, {ners} erasures\n')

    if others:
        with open(p + '_other_messages.txt', 'w') as f:
            for num, frame, bits, nerr, ners in others:
                text = phase_correction(bits) or f'unknown type {bits[:4]}, raw bits {bits}'
                f.write(f'GRI {frame}, station {num}: {text}\n')
    write_corrections(p, others, anchors, T)
    print(f'\n{len(records)} time messages, {len(others)} other messages')
    for st in sorted({r[2] for r in records}):
        mine = [r for r in records if r[2] == st]
        arr = np.array([r[8] for r in mine])
        mecs = [r[0] for r in mine]
        print(f'{st}: {len(mine)} messages, arrival {np.median(arr):.3f} ms (spread {np.ptp(arr):.4f}), '
              f'counter {min(mecs)}..{max(mecs)}, first {min(r[3] for r in mine)}, '
              f'errors {sum(r[6] for r in mine)}, erasures {sum(r[7] for r in mine)}')


if __name__ == '__main__':
    main()
