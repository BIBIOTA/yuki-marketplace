"""Decode Canon's HEVC grid without re-developing the RAW sensor data.

Supports single-sample CRAW/HEVC version 1 grids. Unknown layouts fail closed.
Requires pillow-heif and imageio-ffmpeg only when the HDR path is selected.
"""
from pathlib import Path
import struct
import subprocess
import tempfile


def u16(n):
    return struct.pack('>H', n)


def u32(n):
    return struct.pack('>I', n)


def box(kind, payload):
    return u32(8 + len(payload)) + kind + payload


def full(kind, payload, version=0):
    return box(kind, bytes([version, 0, 0, 0]) + payload)


def children(data):
    result = []
    p = 0
    while p < len(data):
        if p + 8 > len(data):
            raise ValueError('Truncated ISO BMFF box')
        size, kind = struct.unpack_from('>I4s', data, p)
        header = 8
        if size == 1:
            if p + 16 > len(data):
                raise ValueError('Truncated extended box')
            size = struct.unpack_from('>Q', data, p + 8)[0]
            header = 16
        elif size == 0:
            size = len(data) - p
        if size < header or p + size > len(data):
            raise ValueError('Invalid ISO BMFF box bounds')
        result.append((kind, data[p + header:p + size]))
        p += size
    return result


def item(data, kind):
    found = [payload for tag, payload in children(data) if tag == kind]
    if len(found) != 1:
        raise ValueError(f'Expected one {kind!r} box')
    return found[0]


def camera_heif(raw):
    data = Path(raw).read_bytes()
    movie = item(data, b'moov')
    for kind, track in children(movie):
        if kind != b'trak':
            continue
        table = item(item(item(track, b'mdia'), b'minf'), b'stbl')
        description = item(table, b'stsd')
        if len(description) < 8 or description[:8] != bytes(4) + u32(1):
            continue
        entries = children(description[8:])
        if len(entries) != 1 or entries[0][0] != b'CRAW':
            continue
        sample_entry = entries[0][1]
        # 78-byte VisualSampleEntry, then Canon's 4-byte format marker.
        if sample_entry[78:82] != bytes.fromhex('00040000'):
            continue
        encoded = item(sample_entry[82:], b'HEVC')
        if encoded[:4] != u32(1):
            raise ValueError('Unsupported Canon HEVC version')
        grid = item(encoded[4:], b'GRID')
        if len(grid) != 16 or grid[:4] != bytes(4) or grid[8:10] != bytes(2):
            raise ValueError('Unsupported Canon GRID structure')
        count = struct.unpack_from('>I', grid, 4)[0]
        rows, columns = grid[10] + 1, grid[11] + 1
        width, height = struct.unpack_from('>HH', grid, 12)
        tile_size = item(encoded[4:], b'CISZ')
        if len(tile_size) != 12 or tile_size[:4] != bytes(4):
            raise ValueError('Unsupported Canon tile dimensions')
        tile_width, tile_height = struct.unpack_from('>II', tile_size, 4)
        if (count != rows * columns or not 0 < count <= 255
                or not tile_width * (columns - 1) < width <= tile_width * columns
                or not tile_height * (rows - 1) < height <= tile_height * rows):
            raise ValueError('Inconsistent Canon grid dimensions')
        size_box = item(table, b'stsz')
        if size_box[:4] != bytes(4) or len(size_box) < 12:
            raise ValueError('Unsupported sample sizes')
        fixed_size, samples = struct.unpack_from('>II', size_box, 4)
        if samples != 1 or (not fixed_size and len(size_box) != 16):
            raise ValueError('Expected a single HEVC sample')
        sample_size = fixed_size or struct.unpack_from('>I', size_box, 12)[0]
        offsets = item(table, b'co64')
        if len(offsets) != 16 or offsets[:8] != bytes(4) + u32(1):
            raise ValueError('Expected a single 64-bit chunk offset')
        offset = struct.unpack_from('>Q', offsets, 8)[0]
        if offset + sample_size > len(data):
            raise ValueError('HEVC sample outside RAW bounds')
        stream = data[offset:offset + sample_size]
        tiles = []
        pos = 0
        while pos < len(stream):
            if pos + 4 > len(stream):
                raise ValueError('Truncated tile length')
            length = struct.unpack_from('>I', stream, pos)[0]
            if not length or pos + 4 + length > len(stream):
                raise ValueError('Truncated tile')
            tiles.append(stream[pos + 4:pos + 4 + length])
            pos += 4 + length
        if len(tiles) != count:
            raise ValueError('Tile count mismatch')
        config = item(encoded[4:], b'hvcC')
        color = item(encoded[4:], b'colr')
        if color != b'nclx' + u16(9) + u16(16) + u16(9) + b'\x80':
            raise ValueError('Only full-range BT.2020 PQ camera grids are supported')
        pixel = item(encoded[4:], b'pixi')
        ids = [1] + list(range(256, 256 + count))
        payloads = [bytes([0, 0, rows - 1, columns - 1]) + u16(width) + u16(height)] + tiles
        properties = (box(b'hvcC', config)
            + full(b'ispe', u32(tile_width) + u32(tile_height))
            + box(b'colr', color) + box(b'pixi', pixel)
            + full(b'ispe', u32(width) + u32(height)))

        def meta(start):
            locations, infos = [], []
            for ident, payload in zip(ids, payloads):
                locations.append(u16(ident) + u16(0) + u16(1) + u32(start) + u32(len(payload)))
                infos.append(full(b'infe', u16(ident) + u16(0) + (b'grid' if ident == 1 else b'hvc1') + b'\0', 2))
                start += len(payload)
            associations = u16(1) + b'\x03\x85\x03\x04'
            associations += b''.join(u16(ident) + b'\x04\x81\x82\x03\x04' for ident in ids[1:])
            return full(b'meta',
                full(b'hdlr', u32(0) + b'pict' + bytes(12) + b'Canon HDR\0')
                + full(b'pitm', u16(1))
                + full(b'iloc', b'\x44\x00' + u16(len(ids)) + b''.join(locations))
                + full(b'iinf', u16(len(ids)) + b''.join(infos))
                + full(b'iref', box(b'dimg', u16(1) + u16(count) + b''.join(u16(i) for i in ids[1:])))
                + box(b'iprp', box(b'ipco', properties) + full(b'ipma', u32(len(ids)) + associations)))

        ftyp = box(b'ftyp', b'heix' + u32(0) + b'mif1heix')
        header = meta(0)
        return ftyp + meta(len(ftyp) + len(header) + 8) + box(b'mdat', b''.join(payloads))
    raise ValueError('No supported Canon camera HEVC grid; use Canon DPP')


def convert(raw, output):
    import pillow_heif
    import imageio_ffmpeg
    with tempfile.TemporaryDirectory(prefix='canon-hdr-') as directory:
        root = Path(directory)
        heif = root / 'camera.heic'
        heif.write_bytes(camera_heif(raw))
        image = pillow_heif.open_heif(heif, convert_hdr_to_8bit=False)
        if image.mode != 'RGB;16' or image.stride != image.size[0] * 6:
            raise ValueError('Unsupported decoder output layout')
        pixels = root / 'rgb16.raw'
        pixels.write_bytes(image.data)
        # 100 nit SDR reference white, fixed 1000 nit peak; deliberately not Canon DPP rendering.
        filters = ('zscale=transfer=linear:npl=100,format=gbrpf32le,zscale=primaries=bt709,'
                   'tonemap=tonemap=mobius:desat=2:peak=10,'
                   'zscale=transfer=iec61966-2-1:matrix=bt709:range=full,format=yuvj444p')
        subprocess.run([imageio_ffmpeg.get_ffmpeg_exe(), '-hide_banner', '-loglevel', 'error',
            '-f', 'rawvideo', '-pixel_format', 'rgb48le', '-video_size', f'{image.size[0]}x{image.size[1]}',
            '-color_primaries', 'bt2020', '-color_trc', 'smpte2084', '-colorspace', 'rgb',
            '-color_range', 'pc', '-i', str(pixels), '-vf', filters,
            '-frames:v', '1', '-q:v', '1', '-y', str(output)], check=True)
