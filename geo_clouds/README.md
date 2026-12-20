# geo_clouds

Cloud layer built from the raw geostationary IR band, instead of matteason's maps
(see blueturn-web `bt/clouds/`). Runs beside `epic_sync` (Cloud Run job, Python), writes to the R2 bucket `eumetsat`.

Status: spike only (`spike_one_slot.py`, `fetch_slot.py`). Not deployed, no Dockerfile or schedule yet.

## Sources (IR ~10.4 um, one band)

| Satellite | Where | Access | Band |
|---|---|---|---|
| GOES-18 (West) | 137.0 W | open AWS `noaa-goes18/ABI-L1b-RadF` | C13 10.35 um |
| GOES-19 (East) | 75.2 W | open AWS `noaa-goes19/ABI-L1b-RadF` | C13 |
| Himawari-9 | 140.7 E | open AWS `noaa-himawari9/AHI-L1b-FLDK` | B13 10.4 um (10 segments) |
| Meteosat (0 deg, FCI on MTG-I1, 10 min) | 0 | EUMETSAT Data Store, key needed: `EO:EUM:DAT:0662` | `ir_105` (not run yet: key) |
| Meteosat-9 IODC (SEVIRI, 15 min) | 45.5 E | Data Store, key needed: `EO:EUM:DAT:MSG:HRSEVIRI-IODC` | `IR_108` (not run yet: key) |

GOES-16 and Himawari-8 have no 2026 data. Searching the Data Store needs no key; downloading does.
Size per slot and delay from scan start to online (measured 2026-12-20):

| Satellite | Size | Online after |
|---|---|---|
| GOES-18 / GOES-19 C13 | ~26 MB each | ~10 min |
| Himawari-9 B13 | ~24 MB (10 segments) | ~14 min |
| FCI FDHSI | ~660-690 MB (40 chunks + trailer, all 16 channels) | ~14 min |
| SEVIRI IODC | ~170 MB (one `.nat`, all channels), every 15 min | ~13 min |

So a slot can be built ~15 min after it starts, and IODC gives the scan closest to the slot.
FCI is the heavy one (~95 GB a day): to measure once the key is there, whether reading only the
`ir_105` variables of each chunk (HTTP ranges) is possible, else the Data Tailor.

`fetch_slot.py --slot 2026-12-20T04:30 --out DIR [--list]` finds (and downloads) the files of one slot
for all five; searching is open, Data Store downloads read `EUMETSAT_CONSUMER_KEY` / `EUMETSAT_CONSUMER_SECRET`.

## Spike result (2026-12-01 18:00 UTC, GOES-18 + GOES-19 + Himawari-9)

- About 23 s on a laptop for the three satellites, ~77 MB downloaded.
- Merged map vs EUMETSAT's own `mumi:worldcloudmap_ir108` for the same slot: Pearson r = -0.99,
  RMSE 4.4 grey levels of 255, over ~1.09 M pixels. EUMETSAT's grey is `506.1 - 1.487 * BT[K]`
  (200 K -> 209, 300 K -> 60, cold = bright). So matteason's IR scale 72..178 is about 292 K .. 221 K.
- Inter-satellite bias is small where two satellites overlap: GOES-18 vs GOES-19 -0.1 K, GOES-18 vs
  Himawari-9 +0.7 K (spread 4 to 8 K: parallax, timing, limb, not calibration).
- pyresample's bucket resampler lost half of GOES-18's disc; `bucket_average` (bincount on each pixel's
  lon/lat) replaces it.

## Next

1. Meteosat: FCI (0 deg) and SEVIRI IODC from the Data Store. Fetch + readers written, not run: needs the API key.
2. Overlap seams (parallax, scan-time skew), maybe a per-satellite offset from the overlaps.
3. BT -> alpha mapping (start from matteason's: 292 K -> 0 .. 221 K -> 255, gamma 1.46), poles.
4. Daytime visible (~0.6 um) correction for small clouds, dust later.
5. Specular, WebP output, R2 upload, Dockerfile + Cloud Run job + 10-minute scheduler.

## Run the spike

    pip install -r requirements.txt
    python fetch_slot.py --slot 2026-12-20T04:30 --out slot
    python spike_one_slot.py --goes18 slot/*G18*.nc --goes19 slot/*G19*.nc --himawari "slot/*_B13_*.bz2" \
        --fci "slot/*FCI-1C-RRAD-FDHSI-FD--CHK-*.nc" --seviri-iodc slot/MSG2-*.nat --out out --eumetsat-png ir.png

Globs are read by Python: on Windows give them as `C:/...`, not Git Bash's `/c/...`.
