#!/usr/bin/env python3
"""Zip output/slide_*.png (and friends) into output/result.zip, in slide order."""
import os
import re
import zipfile

ROOT = os.path.dirname(os.path.abspath(__file__))
OUTPUT_DIR = os.path.join(ROOT, 'output')


def main():
    files = [f for f in os.listdir(OUTPUT_DIR) if f != 'result.zip' and os.path.isfile(os.path.join(OUTPUT_DIR, f))]

    def key(f):
        m = re.match(r'slide_(\d+)', f)
        return int(m.group(1)) if m else 0

    files.sort(key=key)
    zip_path = os.path.join(OUTPUT_DIR, 'result.zip')
    with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(os.path.join(OUTPUT_DIR, f), arcname=f)
    print(f'[make_zip] {len(files)} file(s) -> {zip_path}')


if __name__ == '__main__':
    main()
