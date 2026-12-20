"""Find and download the IR files of one 10-minute slot, for each geostationary satellite.

- GOES-18, GOES-19 (ABI C13) and Himawari-9 (AHI B13): open AWS buckets, anonymous HTTPS.
- Meteosat 0 deg (MTG-I1 FCI, collection EO:EUM:DAT:0662) and Meteosat IODC (Meteosat-9 SEVIRI,
  EO:EUM:DAT:MSG:HRSEVIRI-IODC): EUMETSAT Data Store. Searching is open; downloading needs the
  consumer key and secret (api.eumetsat.int) in EUMETSAT_CONSUMER_KEY / EUMETSAT_CONSUMER_SECRET.

Measured 2026-12-20 (sizes per slot, delay from scan start to online):
  GOES-18/19 C13   ~26 MB each, ~10 min
  Himawari-9 B13   ~24 MB (10 segments), ~14 min
  FCI FDHSI        ~690 MB (40 chunks, all 16 channels), ~14 min
  SEVIRI IODC      ~173 MB (one .nat, all 12 channels), every 15 min (not 10), ~13 min

Usage:
  python fetch_slot.py --slot 2026-12-20T05:00 --out DIR [--sats goes18,goes19,himawari9,fci,iodc] [--list]
Prints a JSON of the files per satellite (the arguments spike_one_slot.py takes).
"""

import argparse
import base64
import datetime as dt
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET

import requests

S3_NS = {'s3': 'http://s3.amazonaws.com/doc/2006-03-01/'}
EUM_API = 'https://api.eumetsat.int'
FCI_COLLECTION = 'EO:EUM:DAT:0662'
IODC_COLLECTION = 'EO:EUM:DAT:MSG:HRSEVIRI-IODC'
ALL_SATS = ('goes18', 'goes19', 'himawari9', 'fci', 'iodc')

session = requests.Session()


def parse_slot(text):
    t = dt.datetime.fromisoformat(text.replace('Z', ''))
    return t.replace(minute=t.minute - t.minute % 10, second=0, microsecond=0, tzinfo=dt.timezone.utc)


# ---------- AWS (anonymous) ----------

def s3_list(bucket, prefix):
    """(key, size) of the objects under prefix in a public bucket."""
    out, token = [], None
    while True:
        params = {'list-type': '2', 'prefix': prefix}
        if token:
            params['continuation-token'] = token
        r = session.get(f'https://{bucket}.s3.amazonaws.com/', params=params, timeout=30)
        r.raise_for_status()
        root = ET.fromstring(r.content)
        for c in root.findall('s3:Contents', S3_NS):
            out.append((c.find('s3:Key', S3_NS).text, int(c.find('s3:Size', S3_NS).text)))
        if root.findtext('s3:IsTruncated', namespaces=S3_NS) != 'true':
            return out
        token = root.findtext('s3:NextContinuationToken', namespaces=S3_NS)


def goes_keys(sat, slot):
    """The full-disk C13 file whose scan starts in this slot (GOES-R mode 6: every 10 min)."""
    n = sat[-2:]
    prefix = f'ABI-L1b-RadF/{slot:%Y}/{slot.timetuple().tm_yday:03d}/{slot:%H}/OR_ABI-L1b-RadF-M6C13_G{n}_s{slot:%Y}{slot.timetuple().tm_yday:03d}{slot:%H%M}'
    return f'noaa-{sat}', s3_list(f'noaa-{sat}', prefix)


def himawari_keys(slot):
    prefix = f'AHI-L1b-FLDK/{slot:%Y/%m/%d/%H%M}/HS_H09_{slot:%Y%m%d_%H%M}_B13_FLDK_R20_S'
    keys = s3_list('noaa-himawari9', prefix)
    return 'noaa-himawari9', keys if len(keys) == 10 else []  # all 10 segments or nothing


def s3_download(bucket, key, out_dir):
    path = os.path.join(out_dir, os.path.basename(key))
    if not os.path.exists(path):
        with session.get(f'https://{bucket}.s3.amazonaws.com/{key}', stream=True, timeout=120) as r:
            r.raise_for_status()
            with open(path + '.part', 'wb') as f:
                for b in r.iter_content(1 << 20):
                    f.write(b)
        os.replace(path + '.part', path)
    return path


# ---------- EUMETSAT Data Store ----------

def eum_search(collection, start, end):
    """Products whose sensing starts in [start, end)."""
    r = session.get(f'{EUM_API}/data/search-products/1.0.0/os', params={
        'pi': collection, 'format': 'json', 'c': 20,
        'dtstart': f'{start:%Y-%m-%dT%H:%M:%SZ}', 'dtend': f'{end:%Y-%m-%dT%H:%M:%SZ}'}, timeout=30)
    r.raise_for_status()
    out = []
    for f in r.json().get('features', []):
        p = f['properties']
        sensing_start = dt.datetime.fromisoformat(p['date'].split('/')[0].replace('Z', '+00:00'))
        if start <= sensing_start < end:
            out.append({'id': f['id'], 'start': sensing_start, 'size_kb': p['productInformation']['size'],
                        'entries': [e['title'] for e in p.get('links', {}).get('sip-entries', [])]})
    return sorted(out, key=lambda p: p['start'])


_token = {'value': None, 'expires': 0}


def eum_token():
    if _token['value'] and time.time() < _token['expires'] - 60:
        return _token['value']
    key, secret = os.environ.get('EUMETSAT_CONSUMER_KEY'), os.environ.get('EUMETSAT_CONSUMER_SECRET')
    if not key or not secret:
        raise SystemExit('EUMETSAT_CONSUMER_KEY / EUMETSAT_CONSUMER_SECRET not set (api.eumetsat.int)')
    auth = base64.b64encode(f'{key}:{secret}'.encode()).decode()
    r = session.post(f'{EUM_API}/token', data={'grant_type': 'client_credentials'},
                     headers={'Authorization': f'Basic {auth}'}, timeout=30)
    r.raise_for_status()
    j = r.json()
    _token.update(value=j['access_token'], expires=time.time() + int(j.get('expires_in', 3600)))
    return _token['value']


def eum_download(collection, product_id, entry, out_dir):
    path = os.path.join(out_dir, os.path.basename(entry))
    if not os.path.exists(path):
        url = (f'{EUM_API}/data/download/1.0.0/collections/{requests.utils.quote(collection, safe="")}'
               f'/products/{requests.utils.quote(product_id, safe="")}/entry')
        with session.get(url, params={'name': entry}, headers={'Authorization': f'Bearer {eum_token()}'},
                         stream=True, timeout=300) as r:
            r.raise_for_status()
            with open(path + '.part', 'wb') as f:
                for b in r.iter_content(1 << 20):
                    f.write(b)
        os.replace(path + '.part', path)
    return path


def fci_product(slot):
    """The FCI full-disc repeat cycle starting in this slot: its body + trailer chunks."""
    prods = eum_search(FCI_COLLECTION, slot, slot + dt.timedelta(minutes=10))
    if not prods:
        return None
    p = prods[0]
    p['files'] = [e for e in p['entries'] if re.search(r'-CHK-(BODY|TRAIL)-.*\.nc$', e)]
    return p


def iodc_product(slot):
    """SEVIRI IODC scans every 15 min: the scan whose start is closest to the slot's middle."""
    mid = slot + dt.timedelta(minutes=5)
    prods = eum_search(IODC_COLLECTION, slot - dt.timedelta(minutes=15), slot + dt.timedelta(minutes=15))
    if not prods:
        return None
    p = min(prods, key=lambda p: abs((p['start'] + dt.timedelta(minutes=7.5) - mid).total_seconds()))
    p['files'] = [e for e in p['entries'] if e.endswith('.nat')]
    return p


# ---------- main ----------

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--slot', required=True, help='UTC, e.g. 2026-12-20T05:00 (rounded down to 10 min)')
    ap.add_argument('--out', required=True)
    ap.add_argument('--sats', default=','.join(ALL_SATS))
    ap.add_argument('--list', action='store_true', help='only find the files and their sizes, download nothing')
    args = ap.parse_args()
    slot = parse_slot(args.slot)
    sats = args.sats.split(',')
    os.makedirs(args.out, exist_ok=True)

    result = {'slot': f'{slot:%Y-%m-%dT%H:%MZ}'}
    for sat in sats:
        t0 = time.time()
        if sat in ('goes18', 'goes19', 'himawari9'):
            bucket, keys = goes_keys(sat, slot) if sat != 'himawari9' else himawari_keys(slot)
            info = {'mb': round(sum(s for _, s in keys) / 1e6, 1), 'n': len(keys)}
            if keys and not args.list:
                info['files'] = [s3_download(bucket, k, args.out) for k, _ in keys]
        elif sat in ('fci', 'iodc'):
            p = fci_product(slot) if sat == 'fci' else iodc_product(slot)
            info = {'mb': round(p['size_kb'] / 1e3, 1), 'n': len(p['files']), 'start': f"{p['start']:%H:%M:%S}",
                    'product': p['id']} if p else {'mb': 0, 'n': 0}
            if p and not args.list:
                coll = FCI_COLLECTION if sat == 'fci' else IODC_COLLECTION
                info['files'] = [eum_download(coll, p['id'], e, args.out) for e in p['files']]
        else:
            sys.exit(f'unknown satellite {sat}')
        info['s'] = round(time.time() - t0, 1)
        result[sat] = info
    print(json.dumps(result, indent=1))


if __name__ == '__main__':
    main()
