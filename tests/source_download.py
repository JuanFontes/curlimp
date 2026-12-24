"""Focused checks for verified source-cache reuse, with no network access."""
import hashlib
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/fetch-verified.sh"
ENGINE = SCRIPT.parents[1] / "vendor/engine"


class SourceDownloads(unittest.TestCase):
    def run_download(self, path, digest):
        return subprocess.run(["sh", str(SCRIPT), "https://unreachable.invalid/source.tar.gz",
                               digest, str(path)], capture_output=True, timeout=5)

    def test_verified_cached_archive_does_not_require_network(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "source.tar.gz"
            content = b"exact source archive bytes"
            archive.write_bytes(content)
            result = self.run_download(archive, hashlib.sha256(content).hexdigest())
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(archive.read_bytes(), content)

    def test_corrupt_cached_archive_is_rejected_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / "source.tar.gz"
            archive.write_bytes(b"corrupt archive")
            result = self.run_download(archive, hashlib.sha256(b"expected source").hexdigest())
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(b"SHA-256 mismatch", result.stderr)
            self.assertEqual(archive.read_bytes(), b"corrupt archive")

    @unittest.skipUnless(shutil.which("cmake") and ENGINE.is_dir(), "requires the source build environment")
    def test_zlib_download_retries_and_verifies_each_source(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            build = root / "build"
            subprocess.run(["cmake", "-S", str(ENGINE), "-B", str(build), "-DUSE_LIBIDN2=OFF"],
                           check=True, stdout=subprocess.DEVNULL, timeout=30)
            # Exercise the real ExternalProject download step without accessing
            # the network. Substitute only its URLs and expected archive digest.
            script, = build.rglob("download-zlib.cmake")
            download = script.read_text()
            first, second = re.findall(r"https://[A-Za-z0-9./_-]+\.tar\.gz", download)
            primary = root / "primary"
            mirror = root / "mirror"
            download = download.replace(first, primary.as_uri()).replace(second, mirror.as_uri())
            self.assertNotRegex(download, r"(?m)^[^#\n]*https?://")
            recipe = (ENGINE / "CMakeLists.txt").read_text()
            pinned = re.search(r'set\(ZLIB_URL_HASH "SHA256=([0-9a-f]{64})"\)', recipe)[1]
            good = b"verified archive"
            script.write_text(download.replace(pinned, hashlib.sha256(good).hexdigest()))

            def run():
                return subprocess.run(["cmake", "-P", str(script)], capture_output=True, timeout=10)

            mirror.write_bytes(b"wrong digest")
            self.assertNotEqual(run().returncode, 0)
            mirror.write_bytes(good)
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            archive, = build.rglob("zlib-*.tar.gz")
            self.assertEqual(archive.read_bytes(), good)
            archive.unlink()
            primary.write_bytes(b"wrong digest")
            result = run()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(archive.read_bytes(), good)


if __name__ == "__main__":
    unittest.main(verbosity=2)
