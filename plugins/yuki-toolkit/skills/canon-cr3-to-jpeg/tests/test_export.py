"""File preservation, interruption recovery, and real JPEG decoding invariants."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.dont_write_bytecode = True
scripts = Path(__file__).resolve().parents[1] / 'scripts'
sys.path.insert(0, str(scripts))
spec = importlib.util.spec_from_file_location('export', scripts / 'cr3-to-jpeg.py')
export = importlib.util.module_from_spec(spec)
spec.loader.exec_module(export)
from canon_hdr import box, camera_heif, children
from PIL import Image


class ExportTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def test_existing_destination_is_preserved(self):
        source, target = self.root / 'source', self.root / 'target'
        source.write_bytes(b'new photo')
        target.write_bytes(b'existing photo')
        with self.assertRaises(FileExistsError):
            export.publish(source, target)
        self.assertEqual(target.read_bytes(), b'existing photo')

    def test_copy_failure_removes_only_its_incomplete_output(self):
        source, target = self.root / 'source', self.root / 'target'
        source.write_bytes(b'photo')
        with patch.object(export.shutil, 'copyfileobj', side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                export.publish(source, target)
        self.assertFalse(target.exists())
        self.assertEqual(source.read_bytes(), b'photo')

    def test_same_size_corruption_is_detected(self):
        source, target = self.root / 'source', self.root / 'target'
        source.write_bytes(b'original')
        target.write_bytes(b'corrupt!')
        self.assertEqual(source.stat().st_size, target.stat().st_size)
        self.assertNotEqual(export.digest(source), export.digest(target))

    def test_truncated_jpeg_header_is_not_successful_decode(self):
        path = self.root / 'image.JPG'
        Image.new('RGB', (128, 128), 'red').save(path)
        self.assertEqual(export.decode(path), (128, 128))
        data = path.read_bytes()
        path.write_bytes(data[:-50])
        with self.assertRaises(OSError):
            export.decode(path)

    def test_metadata_mismatch_fails_even_if_dimensions_match(self):
        path = self.root / 'image.JPG'
        Image.new('RGB', (12, 8)).save(path)
        source = {'ExifIFD:ExifImageWidth': 12, 'ExifIFD:ExifImageHeight': 8,
                  'Canon:WhiteBalance': 2}
        output = dict(source, **{'Canon:WhiteBalance': 3})
        with patch.object(export, 'metadata', return_value=output):
            with self.assertRaisesRegex(RuntimeError, 'WhiteBalance'):
                export.verify(source, path)

    def test_unknown_or_truncated_container_is_rejected(self):
        with self.assertRaises(ValueError):
            children(b'\x00\x00\x01\x00moov')
        raw = self.root / 'unknown.CR3'
        raw.write_bytes(box(b'moov', b''))
        with self.assertRaisesRegex(ValueError, 'No supported'):
            camera_heif(raw)


if __name__ == '__main__':
    unittest.main()
