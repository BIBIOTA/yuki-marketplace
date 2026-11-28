#!/usr/bin/env python3
"""Export camera JPEGs with capture metadata; stage, verify, then publish."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile

sys.dont_write_bytecode = True

FIELDS = [
    'IFD0:Model', 'IFD0:Orientation', 'ExifIFD:DateTimeOriginal',
    'ExifIFD:ExposureTime', 'ExifIFD:FNumber', 'ExifIFD:ISO',
    'ExifIFD:LensModel', 'ExifIFD:FocalLength', 'ExifIFD:ExposureCompensation',
    'ExifIFD:ExifImageWidth', 'ExifIFD:ExifImageHeight',
    'Canon:WhiteBalance', 'Canon:ColorTemperature', 'Canon:PictureStyle',
    'Canon:WBShiftAB', 'Canon:WBShiftGM', 'Canon:ColorSpace', 'Canon:HDR-PQ',
]


def command(args):
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or result.stdout.strip())
    return result.stdout


def metadata(path):
    data = json.loads(command(['exiftool', '-j', '-n', '-G1',
        *['-' + f for f in FIELDS], '-File:ImageWidth', '-File:ImageHeight',
        '-ExifIFD:ColorSpace', '-ICC_Profile:ProfileDescription', str(path)]))[0]
    return {k: v for k, v in data.items() if k != 'SourceFile'}


def digest(path):
    with path.open('rb') as f:
        h = hashlib.sha256()
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            h.update(chunk)
        return h.hexdigest()


def fingerprint(path):
    s = path.stat()
    return {'path': str(path), 'size': s.st_size, 'mtime_ns': s.st_mtime_ns}


def save(path, value):
    temp = path.with_suffix('.json.tmp')
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n')
    os.replace(temp, path)


def decode(path):
    from PIL import Image
    with Image.open(path) as image:
        if image.format != 'JPEG':
            raise RuntimeError(f'Expected JPEG: {path}')
        image.load()  # Reading width/height alone does not establish decodability.
        return image.size


def verify(source_meta, jpeg):
    output = metadata(jpeg)
    differences = [key for key in FIELDS if source_meta.get(key) != output.get(key)]
    if differences:
        raise RuntimeError(f'Capture metadata differs: {differences}')
    expected = (source_meta.get('ExifIFD:ExifImageWidth'), source_meta.get('ExifIFD:ExifImageHeight'))
    if None in expected or decode(jpeg) != expected:
        raise RuntimeError(f'Embedded image is not full resolution ({expected}): {jpeg}')


def publish(source, target):
    """Create exclusively; remove only this invocation's incomplete copy."""
    created = False
    try:
        with target.open('xb') as out:
            created = True
            with source.open('rb') as inp:
                shutil.copyfileobj(inp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
        if digest(source) != digest(target):
            raise RuntimeError(f'Copy checksum mismatch: {target}')
    except BaseException:
        if created:
            target.unlink(missing_ok=True)
        raise


def prepare(raw, out, hdr_mode):
    source_meta = metadata(raw)
    handle, name = tempfile.mkstemp(prefix='.working-', suffix='.jpg', dir=out.parent)
    os.close(handle)
    work = Path(name)
    method = 'camera-jpeg'
    try:
        with work.open('wb') as f:
            result = subprocess.run(['exiftool', '-b', '-JpgFromRaw', str(raw)], stdout=f, stderr=subprocess.PIPE)
        if result.returncode or not work.stat().st_size:
            if source_meta.get('Canon:HDR-PQ') != 1 or hdr_mode != 'sdr':
                raise RuntimeError('No embedded full-size JPEG; HDR-PQ needs --hdr sdr, or use Canon DPP.')
            from canon_hdr import convert
            convert(raw, work)
            method = 'camera-hevc-pq-to-srgb-sdr'
        command(['exiftool', '-TagsFromFile', str(raw), '-all:all', '-MakerNotes',
                 '-ICC_Profile', '-overwrite_original', str(work)])
        if method != 'camera-jpeg':
            from PIL import ImageCms
            profile = work.with_suffix('.icc')
            try:
                profile.write_bytes(ImageCms.ImageCmsProfile(ImageCms.createProfile('sRGB')).tobytes())
                command(['exiftool', '-ExifIFD:ColorSpace#=1', f'-ICC_Profile<={profile}',
                         '-overwrite_original', str(work)])
            finally:
                profile.unlink(missing_ok=True)
        verify(source_meta, work)
        os.replace(work, out)
        return {'sha256': digest(out), 'method': method, 'capture_metadata': source_meta}
    finally:
        work.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source', type=Path)
    parser.add_argument('destination', type=Path)
    parser.add_argument('--stage', type=Path, help='Local directory retained for resumable export')
    parser.add_argument('--only', action='append', help='Select a filename; repeat to select several')
    parser.add_argument('--hdr', choices=['stop', 'sdr'], default='stop', help='Explicitly allow HDR-PQ to SDR tone mapping')
    args = parser.parse_args()
    if not shutil.which('exiftool'):
        parser.error('exiftool is required')
    try:
        import PIL.Image
    except ImportError:
        parser.error('Pillow is required; install into a virtual environment')
    source, destination = args.source.resolve(), args.destination.resolve()
    if not source.is_dir() or source == destination:
        parser.error('Use an existing source folder and a distinct destination')
    raws = sorted(p for p in source.iterdir() if p.is_file() and not p.name.startswith('.') and p.suffix.lower() in {'.cr3', '.cr2'})
    if args.only:
        missing = set(args.only) - {p.name for p in raws}
        if missing:
            parser.error(f'Selected RAW files missing: {sorted(missing)}')
        raws = [p for p in raws if p.name in args.only]
    if not raws or len({p.stem.casefold() for p in raws}) != len(raws):
        parser.error('No RAW files, or duplicate output basenames')
    stage = args.stage.resolve() if args.stage else Path(tempfile.mkdtemp(prefix='canon-jpeg-'))
    if (stage == source or stage == destination or stage in source.parents
            or stage in destination.parents or source in stage.parents or destination in stage.parents):
        parser.error('Use a separate staging directory')
    stage.mkdir(parents=True, exist_ok=True)
    state_path = stage / 'manifest.json'
    state = json.loads(state_path.read_text()) if state_path.exists() else {'schema': 1, 'source': str(source), 'files': {}}
    if state.get('schema') != 1 or state.get('source') != str(source):
        parser.error('Staging manifest belongs to another source or version')
    print(f'SOURCE: {source}\nDESTINATION: {destination}\nSTAGE: {stage}\nFILES: {len(raws)}', flush=True)
    failures = []
    for i, raw in enumerate(raws, 1):
        out = stage / (raw.stem + '.JPG')
        key = raw.name
        before = fingerprint(raw)
        record = state['files'].get(key)
        try:
            if (record and record.get('status') == 'verified' and record['source'] == before
                    and out.is_file() and digest(out) == record['sha256']):
                print(f'[{i}/{len(raws)}] resume {raw.name}', flush=True)
                continue
            if out.exists() and not record:
                raise RuntimeError(f'Unmanaged staging file exists: {out}')
            state['files'][key] = {'source': before, 'status': 'processing'}
            save(state_path, state)
            record = prepare(raw, out, args.hdr)
            if fingerprint(raw) != before:
                raise RuntimeError('RAW changed while being processed')
            record['source'] = before
            record['status'] = 'verified'
            state['files'][key] = record
            save(state_path, state)
            print(f'[{i}/{len(raws)}] verified {raw.name} ({record["method"]})', flush=True)
        except Exception as exc:
            failures.append({'file': key, 'error': str(exc)})
            print(f'[{i}/{len(raws)}] FAILED {key}: {exc}', flush=True)
    save(stage / 'report.json', {'selected_count': len(raws), 'failures': failures, 'delivered': False})
    if failures:
        raise RuntimeError(f'{len(failures)} files failed; destination untouched. Resume with --stage {stage}')
    # Check all conflicts before publishing any file. Existing identical outputs are resumable.
    destination.mkdir(parents=True, exist_ok=True)
    existing = {p.name.casefold(): p for p in destination.iterdir() if not p.name.startswith('._')}
    targets = {}
    for raw in raws:
        name = raw.stem + '.JPG'
        target = existing.get(name.casefold(), destination / name)
        if target.exists() and (not target.is_file() or digest(target) != state['files'][raw.name]['sha256']):
            raise RuntimeError(f'Conflicting destination file; preserved: {target}')
        targets[raw.name] = target
    for i, raw in enumerate(raws, 1):
        target = targets[raw.name]
        if not target.exists():
            publish(stage / (raw.stem + '.JPG'), target)
        print(f'[{i}/{len(raws)}] delivered {target.name}', flush=True)
    for raw in raws:
        target = targets[raw.name]
        if digest(target) != state['files'][raw.name]['sha256']:
            raise RuntimeError(f'Destination changed: {target}')
        verify(state['files'][raw.name]['capture_metadata'], target)
    report = {'selected_count': len(raws), 'delivered': True, 'destination': str(destination),
              'failures': [], 'sha256_verified': True, 'full_decode_verified': True,
              'capture_metadata_verified': True,
              'tone_mapped': [p.stem + '.JPG' for p in raws if state['files'][p.name]['method'] != 'camera-jpeg']}
    save(stage / 'report.json', report)
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


def pause(*_):
    raise KeyboardInterrupt


if __name__ == '__main__':
    signal.signal(signal.SIGTERM, pause)
    try:
        main()
    except KeyboardInterrupt:
        print('Paused. Staging is retained; rerun with the same --stage directory.', flush=True)
        raise SystemExit(130)
    except (RuntimeError, OSError, ValueError) as exc:
        print(f'ERROR: {exc}', flush=True)
        raise SystemExit(1)
