import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import mineru_downloader as app


class TestDownloader(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.log = self.root / "sample.log"
        self.url = f"https://{app.HOST}/demo.zip"
        self.zip = self.root / "demo.zip"
        self.enterContext(patch.object(app, "LOG", self.log))

    def test_tasks_only_accept_expected_host_and_deduplicate(self):
        def entry(url):
            return f"[2026-01-01 12:00:00]\n file_name: 'demo.pdf',\n full_zip_url: '{url}',\n"
        self.log.write_text(entry(self.url) * 2 + entry("https://example.org/demo.zip"), "utf8")
        self.assertEqual(app.tasks(), [("2026-01-01 12:00:00", "demo.pdf", self.url)])

    def test_extract_and_keep(self):
        with ZipFile(self.zip, "w") as z:
            z.writestr("images/demo.jpg", b"example")
        folder, _ = app.finish(self.zip, self.url, "demo.pdf", True, True, False)
        self.assertTrue(self.zip.exists())
        self.assertEqual((folder / "images/demo.jpg").read_bytes(), b"example")

    def test_remove_only_after_success(self):
        with ZipFile(self.zip, "w") as z:
            z.writestr("full.md", "example")
        folder, _ = app.finish(self.zip, self.url, "demo.pdf", True, False, False)
        self.assertTrue((folder / "full.md").exists())
        self.assertFalse(self.zip.exists())

    def test_unsafe_member_keeps_zip(self):
        with ZipFile(self.zip, "w") as z:
            z.writestr("../escape.txt", "x")
        saved, warning = app.finish(self.zip, self.url, "demo.pdf", True, False, False)
        self.assertTrue(warning and saved.exists())
        self.assertFalse((self.root / "escape.txt").exists())

    def test_cleanup_matches_only_empty_failed_task(self):
        uid = "00000000-0000-4000-8000-000000000000"
        key = "1234567890123" + uid
        tmp, out, unrelated = self.root / key, self.root / ("demo.pdf-" + uid), self.root / "other"
        for directory in (tmp, out, unrelated):
            directory.mkdir()
        (out / "keep").touch()
        self.log.write_text(f"temId {key} zipFilePath {tmp / 'demo.zip'}\n"
                            f"temId {key} outputDir {out}\ntemId {key} download failed: TLS\n", "utf8")
        app.clean_empty(self.url, "demo.pdf", self.root)
        self.assertFalse(tmp.exists())
        self.assertTrue((out / "keep").exists() and unrelated.exists())

    def test_existing_folder_is_preserved(self):
        (self.root / "demo-MinerU").mkdir()
        self.assertEqual(app.next_zip(self.root, "demo.pdf").name, "demo-MinerU (1).zip")


if __name__ == "__main__":
    unittest.main()
