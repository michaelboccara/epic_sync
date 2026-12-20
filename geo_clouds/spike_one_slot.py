"""Spike: one 10-minute slot of IR 10.x um band from GOES-18, GOES-19 and Himawari-9 (open AWS buckets)
merged into one equirectangular brightness-temperature map, and compared with EUMETSAT's own
multi-mission IR layer (view.eumetsat.int, mumi:worldcloudmap_ir108) for the same time.

Not the production pipeline: it answers "does the raw route work, how long does it take, and how
different are the satellites' IR channels". Meteosat 0 deg (FCI) and IODC (SEVIRI) come from the
EUMETSAT Data Store (fetch_slot.py downloads every file of a slot).

Usage:
  python spike_one_slot.py --goes18 FILE --goes19 FILE --himawari "GLOB" [--fci "GLOB"] [--seviri-iodc FILE]
                           --out OUTDIR [--eumetsat-png FILE]
"""

import argparse
import glob
import json
import math
import os
import time

import numpy as np
from PIL import Image
from pyresample.geometry import AreaDefinition
from satpy import Scene

WIDTH, HEIGHT = 2048, 1024
EARTH_R_KM = 6371.0
GEO_H_KM = 35786.0
# Beyond this view zenith angle a satellite's pixels are too stretched to be used.
MAX_VZA_DEG = 75.0

AREA = AreaDefinition(
    'world', 'equirect', 'world', {'proj': 'longlat', 'datum': 'WGS84'},
    WIDTH, HEIGHT, (-180.0, -90.0, 180.0, 90.0))


def lonlat_grid():
    lon = -180.0 + (np.arange(WIDTH) + 0.5) * 360.0 / WIDTH
    lat = 90.0 - (np.arange(HEIGHT) + 0.5) * 180.0 / HEIGHT
    return np.meshgrid(lon, lat)


def view_zenith_deg(sat_lon_deg, lon2d, lat2d):
    """View zenith angle of a point seen from a geostationary satellite at sat_lon (spherical Earth)."""
    lat = np.radians(lat2d)
    dlon = np.radians(lon2d - sat_lon_deg)
    cos_g = np.cos(lat) * np.cos(dlon)  # cosine of the central angle to the subsatellite point
    sin_g = np.sqrt(np.clip(1.0 - cos_g ** 2, 0, 1))
    vza = np.degrees(np.arctan2((EARTH_R_KM + GEO_H_KM) * sin_g, (EARTH_R_KM + GEO_H_KM) * cos_g - EARTH_R_KM))
    vza = np.where(cos_g <= EARTH_R_KM / (EARTH_R_KM + GEO_H_KM), 180.0, vza)  # behind the limb
    return vza


def bucket_average(ds, rows_per_chunk=512):
    """Mean of the source pixels falling in each cell of the target lon/lat grid (NaN where none).

    pyresample's bucket resampler dropped half of GOES-18's disc here, so this does the averaging
    directly: each source pixel's longitude and latitude, then a bincount. Chunked by rows to bound memory.
    """
    area = ds.attrs['area']
    values = np.asarray(ds.values, dtype=np.float32)
    total = np.zeros(WIDTH * HEIGHT, np.float64)
    count = np.zeros(WIDTH * HEIGHT, np.float64)
    for r0 in range(0, values.shape[0], rows_per_chunk):
        lon, lat = area[r0:r0 + rows_per_chunk, :].get_lonlats()
        lon = np.asarray(lon)
        lat = np.asarray(lat)
        v = values[r0:r0 + rows_per_chunk, :]
        ok = np.isfinite(v) & np.isfinite(lon) & np.isfinite(lat)
        ix = np.clip(((lon[ok] + 180.0) / 360.0 * WIDTH).astype(np.int64), 0, WIDTH - 1)
        iy = np.clip(((90.0 - lat[ok]) / 180.0 * HEIGHT).astype(np.int64), 0, HEIGHT - 1)
        idx = iy * WIDTH + ix
        total += np.bincount(idx, weights=v[ok].astype(np.float64), minlength=WIDTH * HEIGHT)
        count += np.bincount(idx, minlength=WIDTH * HEIGHT)
    out = np.where(count > 0, total / np.maximum(count, 1), np.nan)
    return out.reshape(HEIGHT, WIDTH).astype(np.float32)


def load_bt(reader, files, band):
    t0 = time.time()
    scn = Scene(filenames=files, reader=reader)
    scn.load([band], calibration='brightness_temperature')
    ds = scn[band]
    orbit = ds.attrs.get('orbital_parameters', {})
    sat_lon = orbit.get('satellite_nominal_longitude', orbit.get('projection_longitude'))
    t_load = time.time() - t0
    t0 = time.time()
    bt = bucket_average(ds)
    return {
        'bt': bt, 'sat_lon': float(sat_lon), 'platform': str(ds.attrs.get('platform_name')),
        'start': str(ds.attrs.get('start_time')), 'wavelength': str(ds.attrs.get('wavelength')),
        'load_s': round(t_load, 1), 'resample_s': round(time.time() - t0, 1),
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--goes18')
    ap.add_argument('--goes19')
    ap.add_argument('--himawari', help='glob of the B13 segment files')
    ap.add_argument('--fci', help='glob of the FCI FDHSI chunk files (BODY + TRAIL) of one repeat cycle')
    ap.add_argument('--seviri-iodc', help='the SEVIRI IODC .nat file')
    ap.add_argument('--out', required=True)
    ap.add_argument('--eumetsat-png', help="EUMETSAT's own IR image of the same time, to compare with")
    args = ap.parse_args()
    os.makedirs(args.out, exist_ok=True)

    sats = []
    if args.goes18:
        sats.append(load_bt('abi_l1b', [args.goes18], 'C13'))
    if args.goes19:
        sats.append(load_bt('abi_l1b', [args.goes19], 'C13'))
    if args.himawari:
        sats.append(load_bt('ahi_hsd', sorted(glob.glob(args.himawari)), 'B13'))
    if args.fci:
        sats.append(load_bt('fci_l1c_nc', sorted(glob.glob(args.fci)), 'ir_105'))
    if args.seviri_iodc:
        sats.append(load_bt('seviri_l1b_native', [args.seviri_iodc], 'IR_108'))
    lon2d, lat2d = lonlat_grid()

    num = np.zeros((HEIGHT, WIDTH), np.float64)
    den = np.zeros((HEIGHT, WIDTH), np.float64)
    report = []
    for s in sats:
        vza = view_zenith_deg(s['sat_lon'], lon2d, lat2d)
        w = np.where((vza < MAX_VZA_DEG) & np.isfinite(s['bt']), np.cos(np.radians(vza)) ** 4, 0.0)
        s['w'] = w
        num += w * np.nan_to_num(s['bt'])
        den += w
        valid = np.isfinite(s['bt'])
        report.append({k: s[k] for k in ('platform', 'sat_lon', 'start', 'wavelength', 'load_s', 'resample_s')}
                      | {'valid_pct': round(100 * valid.mean(), 1),
                         'bt_min': float(np.nanmin(s['bt'])), 'bt_max': float(np.nanmax(s['bt'])),
                         'bt_mean': float(np.nanmean(s['bt']))})
    merged = np.where(den > 0, num / np.maximum(den, 1e-9), np.nan).astype(np.float32)
    np.save(os.path.join(args.out, 'merged_bt.npy'), merged)

    # Where two satellites both see a point well: how far apart are their temperatures? (harmonization)
    pair_stats = []
    for i in range(len(sats)):
        for j in range(i + 1, len(sats)):
            both = (sats[i]['w'] > 0.15) & (sats[j]['w'] > 0.15)
            if both.sum() > 200:
                d = sats[i]['bt'][both] - sats[j]['bt'][both]
                pair_stats.append({
                    'a': sats[i]['platform'], 'b': sats[j]['platform'], 'overlap_px': int(both.sum()),
                    'mean_diff_K': round(float(np.nanmean(d)), 2), 'std_diff_K': round(float(np.nanstd(d)), 2),
                    'p5': round(float(np.nanpercentile(d, 5)), 2), 'p95': round(float(np.nanpercentile(d, 95)), 2)})

    # Our grey: cold = bright (cloud tops), 200 K .. 300 K.
    grey = np.clip((300.0 - merged) / 100.0, 0, 1)
    img = np.where(np.isfinite(merged), grey * 255, 255).astype(np.uint8)
    Image.fromarray(img).save(os.path.join(args.out, 'merged_ir.png'))

    cmp = None
    if args.eumetsat_png:
        ref = np.asarray(Image.open(args.eumetsat_png).convert('L').resize((WIDTH, HEIGHT)), np.float32)
        ok = np.isfinite(merged) & (ref > 25) & (ref < 250)
        x = merged[ok].astype(np.float64)
        y = ref[ok].astype(np.float64)
        slope, intercept = np.polyfit(x, y, 1)
        r = float(np.corrcoef(x, y)[0, 1])
        pred = slope * x + intercept
        cmp = {'pixels': int(ok.sum()), 'pearson_r': round(r, 4),
               'grey_per_K': round(float(slope), 3), 'grey_at_0K': round(float(intercept), 1),
               'rmse_grey': round(float(np.sqrt(np.mean((pred - y) ** 2))), 2),
               'eumetsat_grey_for_200K_300K': [round(float(slope * 200 + intercept), 1), round(float(slope * 300 + intercept), 1)]}
        # Side-by-side: ours | EUMETSAT's, resampled to our grey scale
        side = np.concatenate([img, np.clip(ref, 0, 255).astype(np.uint8)], axis=0)
        Image.fromarray(side).resize((WIDTH // 2, HEIGHT)).save(os.path.join(args.out, 'compare_ours_top_eumetsat_bottom.png'))

    print(json.dumps({'satellites': report, 'overlaps': pair_stats, 'vs_eumetsat': cmp}, indent=1))


if __name__ == '__main__':
    main()
