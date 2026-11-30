# SPDX-License-Identifier: MIT
"""Compare matched Qt EPDC replay CSVs. Run with Python 3 on the host or EVK."""
import argparse
from collections import Counter
import csv
from pathlib import Path
import statistics


def rows(path):
    with path.open(newline='') as f:
        data = list(csv.DictReader(f))
    if not data:
        raise ValueError(f'{path}: empty capture')
    return data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('directory', type=Path)
    args = parser.parse_args()
    keys = 'dither action waveform_request x y width height target_sha256'.split()
    print('dither,action,n,fb_prepare_ms,drm_prepare_ms,fb_present_ms,drm_present_ms,fb_total_ms,drm_total_ms')
    for mode in ('bayer16', 'gray16', 'bw'):
        fb, drm = [rows(args.directory / f'{backend}-{mode}.csv') for backend in ('fb','drm')]
        if len(fb) != len(drm):
            raise ValueError(f'{mode}: capture lengths differ')
        for i, (a,b) in enumerate(zip(fb, drm)):
            if (a['backend'] != 'fb' or b['backend'] != 'drm' or b['dither'] != mode or
                    not b['target_sha256'] or any(a[k] != b[k] for k in keys) or
                    b['waveform_request'] != ('DU' if b['action'] == 'ink' else 'AUTO') or
                    int(b['slot']) != i % 2):
                raise ValueError(f'{mode} frame {i}: frame or output mismatch')
        actions = Counter(r['action'] for r in fb)
        if actions['page'] < 1 or len(fb) != 1 + 10 * actions['page'] or actions != {
                'initial':1, 'page':actions['page'], 'ink':6*actions['page'],
                'test-black':actions['page'], 'test-white':2*actions['page']}:
            raise ValueError(f'{mode}: incomplete replay {actions}')
        for action in ('page', 'ink', 'test-black'):
            values = [statistics.median(float(r[col]) for r in data if r['action']==action)
                      for col in ('prepare_ms','present_ms','total_ms') for data in (fb,drm)]
            print(','.join([mode, action, str(actions[action])] + [f'{v:.2f}' for v in values]))


if __name__ == '__main__':
    main()
