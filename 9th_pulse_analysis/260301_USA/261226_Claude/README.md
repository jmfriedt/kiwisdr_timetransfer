# eLoran ninth-pulse investigation

**Recording:** `20260301T135904Z_100000_utah_iq.wav` (KiwiSDR, complex IQ, 100 kHz, about 105 s, GNSS timestamps)

1. **12 ksample/s complex IQ is sufficient** to decode the ninth pulse, given adequate signal-to-noise ratio.
2. **Aliasing is not a problem.** The spectrum falls off sharply beyond ±5 kHz. The phase turns 36° per microsecond of delay, so it wraps several times over the symbol range. The envelope delay resolves this.
3. **The GRI is 59.900 ms (5990)**.
4. **Three stations send ninth-pulse data:** Master, X and Y.
5. **All 219 complete messages decoded** (73 per station). Apart from missing or doubtful symbols treated as erasures, only 2 symbol errors needed correcting.
6. **All decoded messages are time messages.** None contains a transmitter or reference-station coordinate.

<img src="Utah_ninth_pulse_clusters.png">

## Signal measurements

| Item | Value |
|---|---|
| True sample rate | 11,999.005 Hz |
| Nine-pulse groups demodulated | 5,220 |
| Ninth pulse position after eighth pulse | about 1.000 to 1.161 ms |
| Phase residual | about 3 to 4° RMS (decision limit 22.5°) |

| Station | Arrival after message epoch | Behind Master |
|---|---|---|
| Master | 4.08 ms | 0 |
| X | 17.25 ms | 13.17 ms |
| Y | 33.98 ms | 29.90 ms |

Arrival times include emission delay and propagation time.

## Modulation

- 32-state pulse position modulation, 5 bits per GRI.
- Symbol `i` delay: `1.25 × (i mod 8) + 50.625 × floor(i / 8)` µs after the 1000 µs zero position.
- Coarse group `m` comes from the envelope delay. Fine step `k` comes from the phase relative to the navigation pulses: `k = round((−phase° − 22.5·m) / 45) mod 8`.
- Symbol = `8·m + k`.

## Coding and framing

- Message: 24 symbols (120 bits), 45 data bits and 75 parity bits.
- Shortened Reed-Solomon (31,16) over GF(32), polynomial `0x29`, first root α¹.
- The 5 bits of each symbol are reversed for the Reed-Solomon arithmetic. This was found by fitting the published test vector.
- Order: 9 data symbols, 7 implied zeros, 15 parity symbols.
- The symbol position (0 to 23) is added modulo 32 before transmission and must be subtracted.

## Message content

| Bits | Meaning | Decoded value |
|---|---|---|
| 1–4 | Message type | `1111` (time) |
| 5–7 | Station | `000` Master, `011` X, `100` Y |
| 8 | Leap second pending | No |
| 9–14 | Leap seconds | 27 |
| 15–45 | Message epoch count since 1 January 1958 | 1,496,288,795 to 1,496,288,867 |

- Each epoch is 24 GRIs = 1.4376 s.
- UTC = 1 January 1958 + (count × 1.4376 s) − 27 s.
- First epoch: **2026-03-01 13:59:04.692 UTC**. Last: **14:00:48.199 UTC**.
- The first epoch matches the time in the filename.

## Limits and open questions

- **Transmitter sites are not identified.** The messages give only the station's role. "Utah" comes from the recording's description and was not checked.
- **No almanac or differential correction messages** appeared in this recording. A longer recording may show whether they are sent.
- **The message format comes from [1].** It fits this recording, but newer specifications may differ for other message types.

## Reproducing the result

```bash
pip install numpy scipy reedsolo
python eloran_9th_pulse_decode.py 20260301T135904Z_100000_utah_iq.wav
```

The script writes `messages.txt` and `ninth_pulse_symbols.csv`.

[1] K. Dykstra and B. Peterson, [*The Loran Data Channel: Progress to Date and Future Plans*](https://loran.org/proceedings/Meeting2006/Session%204%20-%20Loran%20for%20Harbor%20Entrance%20&%20Approach/s4n5_text.pdf), 2006.

## Question: how can 50.625 us blocks be identified when sampling at only 12 kS/s=83.3 us period, so 3 samples in the 4 possible blocks from 0 to 200 us

The samples don’t have to land inside the 50.625 µs blocks, because the delay is estimated from the shape of the whole pulse.

The receiver filters the signal to about ±5 kHz before sampling at 12 kS/s, so the samples define the filtered waveform completely. You can reconstruct its value at any instant between them.

A filtered Loran pulse spans about three samples. Delaying it by 50.625 µs (0.61 of a sample) doesn’t move any sample instant, but it changes the values of all of them: the leading one gets smaller and the trailing one larger. A matched filter finds the delay that best explains those values. My script does this by upsampling 16 times, correlating with a template of the received pulse and fitting a parabola to the peak.

Upsampling adds no information. It only makes the peak easier to locate.

### What limits the precision

Precision depends on bandwidth and SNR, roughly:

σ_t ≈ 1 / (2π · B_rms · √(2E/N0))

With an RMS bandwidth of about 2 kHz and E/N0 of 20 dB, that gives about 6 µs, well inside the ±25 µs needed to separate neighbouring blocks. In your recording, the envelope delay scattered about the decided symbol by roughly 1.4 to 4 µs RMS, depending on the station.

The 8 navigation pulses provide the zero reference, so averaging them keeps its error small. The symbol range is also only 0 to about 161 µs, not 200 µs.

Phase helps too

Neighbouring blocks are offset in carrier phase:
Block m	|Delay offset	|Phase modulo 45°|
--------|---------------|----------------|
0	|0 µs  	        |0°    |
1	|50.625 µs	|22.5° |
2	|101.25 µs	|0°    |
3	|151.875 µs	|22.5° |

(These are magnitudes; the measured phase is negative for a delay.)

With only 3 to 4° of phase noise, phase alone tells you whether m is even or odd. The envelope then only has to separate delays about 101 µs apart, a margin of roughly ±50 µs.

My script doesn’t exploit this: it chooses m from the envelope alone, then k from the phase. Deciding both jointly, by correlating against all 32 complex templates, would be more robust for weak signals.

## Position solutions

The three stations come out at George, Washington (Master), Fallon, Nevada (X) and Havre, 
Montana (Y). I solved for the positions without assuming any sites, then compared the 
results with published coordinates.

Station	|Solved position|Matching site|	Difference|Timing sensitivity (95%, for 20 µs error)|
--------|---------------|-------------|-----------|-----------------------------------------|
Master  |47.274, −119.563|George, WA|27 km|28 km  |
X       |39.452, −118.623|Fallon, NV|21 km|14 km  |
Y       |48.972, −109.281|Havre, MT|57 km|235 km  |

with the latter constrained by poor geometry and receiver distribution.

## Phase correction

In december 2026, a recording indicates that differential phase correction messages are broadcast:
the decoder writes to <name>_corrections.csv. Each row gives the UTC epoch, transmitter, reference 
station, correction number, value in ns and quality fields.

On the Nebraska recording, all for reference station 141:
Correction|	Receptions|	Value|
----------|---------------|----------|
1|	 5|	−50 to −48 ns|
2|	 5|	+26 ns|
3|	 7|	+158 to +162 ns|
4|	 7|	do not use|
