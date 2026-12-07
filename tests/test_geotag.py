"""Integration tests use disposable photographs and the real installed ExifTool."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
import geotag_cli as app


GPX = '''<?xml version="1.0"?>
<gpx version="1.1" creator="test" xmlns="http://www.topografix.com/GPX/1/1">
<trk><trkseg>
<trkpt lat="30" lon="120"><ele>20</ele><time>2026-10-27T04:00:00Z</time></trkpt>
<trkpt lat="32" lon="122"><ele>40</ele><time>2026-10-27T04:02:00Z</time></trkpt>
</trkseg></trk></gpx>'''
EXIFTOOL = shutil.which("exiftool")


@unittest.skipUnless(EXIFTOOL, "ExifTool is required")
class GeotagTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="geotag-test-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.folder = self.root / "照片 中文 ' $dollar"
        self.folder.mkdir()
        self.gpx = self.root / "路线 中文.gpx"
        self.gpx.write_text(GPX, encoding="utf-8")

    def exif(self, *args):
        return subprocess.run([EXIFTOOL, *map(str, args)], check=True, capture_output=True, text=True).stdout

    def photo(self, name="照片.jpg", when="2026:10:27 12:01:00"):
        path = self.folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (32, 32), (65, 120, 180)).save(path)
        if when:
            self.exif("-overwrite_original", f"-DateTimeOriginal={when}", "-OffsetTimeOriginal=+08:00", path)
        os.utime(path, (1_700_000_000, 1_700_000_000))
        return path

    def run_cli(self, *extra, gpx=None, folder=None):
        env = dict(os.environ, HOME=str(self.root / "isolated-home"))
        return subprocess.run([sys.executable, str(Path(app.__file__).resolve()),
                               str(gpx or self.gpx), str(folder or self.folder), *extra],
                              capture_output=True, text=True, env=env, timeout=30)

    def read_tags(self, path):
        return json.loads(self.exif("-j", "-n", "-GPSLatitude", "-GPSLongitude", "-GPSAltitude",
                                    "-DateTimeOriginal", "-OffsetTimeOriginal", path))[0]

    def test_parallel_matches_original_and_preserves_photo(self):
        files = [self.photo("嵌套/照片 ' $ [9／9].JPG"), self.photo("another.jpg"), self.photo("third.jpg")]
        reference = self.root / "reference.jpg"
        shutil.copy2(files[0], reference)
        pixels = Image.open(files[0]).tobytes()
        self.exif("-overwrite_original", "-P", "-geotag", self.gpx, reference)
        expected = self.read_tags(reference)
        expected.pop("SourceFile")
        result = self.run_cli("-j", "2")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("更新 3 张", result.stdout)
        self.assertIn("100%", result.stderr)
        self.assertIn("3/3", result.stderr)
        for path in files:
            actual = self.read_tags(path)
            actual.pop("SourceFile")
            self.assertEqual(actual, expected)
            self.assertAlmostEqual(actual["GPSLatitude"], 31.0)
            self.assertAlmostEqual(actual["GPSLongitude"], 121.0)
            self.assertEqual(actual["DateTimeOriginal"], "2026:10:27 12:01:00")
            self.assertEqual(actual["OffsetTimeOriginal"], "+08:00")
            self.assertEqual(path.stat().st_mtime, 1_700_000_000)
            self.assertEqual(Image.open(path).tobytes(), pixels)
            self.assertFalse(Path(str(path) + "_original").exists())

    def test_rerun_keeps_same_gps(self):
        path = self.photo()
        self.assertEqual(self.run_cli().returncode, 0)
        before = self.read_tags(path)
        result = self.run_cli()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.read_tags(path), before)

    def test_bad_time_is_not_reported_as_success(self):
        path = self.photo(when="2025:01:01 00:00:00")
        before = path.read_bytes()
        result = self.run_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Warning:", result.stderr)
        self.assertIn("更新 0 张", result.stdout)
        self.assertEqual(path.read_bytes(), before)

    def test_missing_timestamp_is_not_reported_as_success(self):
        path = self.photo(when=None)
        before = path.read_bytes()
        result = self.run_cli()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(path.read_bytes(), before)

    def test_corrupt_photo_is_reported(self):
        self.photo()
        (self.folder / "bad.jpg").write_text("not a photo")
        result = self.run_cli("-j", "2")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Warning:", result.stderr)
        self.assertIn("更新 1 张", result.stdout)

    def test_write_failure_is_counted(self):
        self.photo()
        self.folder.chmod(0o555)
        try:
            result = self.run_cli()
        finally:
            self.folder.chmod(0o755)
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("失败 1 张", result.stdout)

    def test_dry_run_does_not_write(self):
        path = self.photo()
        before = hashlib.sha256(path.read_bytes()).digest()
        result = self.run_cli("--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(hashlib.sha256(path.read_bytes()).digest(), before)
        self.assertFalse((self.root / "isolated-home/Library/Logs/geotag").exists())

    def test_backup_keeps_original(self):
        path = self.photo()
        before = path.read_bytes()
        result = self.run_cli("--backup")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(Path(str(path) + "_original").read_bytes(), before)

    def test_invalid_gpx_fails_before_writes(self):
        path = self.photo()
        before = path.read_bytes()
        for data in ("<broken", "<gpx/>", "<something/>", GPX.replace("2026-10-27T04:00:00Z", "bad").replace("2026-10-27T04:02:00Z", "bad")):
            self.gpx.write_text(data)
            result = self.run_cli()
            self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
            self.assertEqual(path.read_bytes(), before)

    def test_symlinks_backups_hidden_and_nonphotos_ignored(self):
        path = self.photo()
        (self.folder / "link.jpg").symlink_to(path)
        shutil.copy2(path, self.folder / "photo.jpg_original")
        shutil.copy2(path, self.folder / ".hidden.jpg")
        self.photo(".hidden-dir/photo.jpg")
        (self.folder / "video.mov").write_bytes(b"not a photo")
        self.assertEqual([p.path for p in app.scan_photos(self.folder)], [path])

    def test_newline_name_rejected_before_writes(self):
        path = self.photo("photo\n-injection.jpg")
        before = path.read_bytes()
        result = self.run_cli()
        self.assertEqual(result.returncode, 2)
        self.assertEqual(path.read_bytes(), before)

    def test_geosync_matches_original(self):
        path = self.photo(when="2026:10:27 12:00:00")
        result = self.run_cli("--geosync", "+60")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertAlmostEqual(self.read_tags(path)["GPSLatitude"], 31.0)

    def test_explicit_timezone(self):
        path = self.photo()
        self.exif("-overwrite_original", "-OffsetTimeOriginal=+00:00", path)
        result = self.run_cli("--timezone", "+08:00")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertAlmostEqual(self.read_tags(path)["GPSLatitude"], 31.0)
        self.assertEqual(self.read_tags(path)["OffsetTimeOriginal"], "+00:00")

    def test_network_mount_detection_uses_longest_mount(self):
        output = "/dev/root on / (apfs, local)\n//nas/share on /Volumes/照片 NAS (smbfs, nodev)\n/dev/ssd on /Volumes/T7 (exfat, local)\n"
        with patch.object(app.sys, "platform", "darwin"), patch.object(app.subprocess, "run", return_value=subprocess.CompletedProcess([], 0, output)):
            self.assertEqual(app.filesystem_type(Path("/Volumes/照片 NAS/旅行")), "smbfs")
            self.assertEqual(app.filesystem_type(Path("/Volumes/T7/旅行")), "exfat")


if __name__ == "__main__":
    unittest.main()
