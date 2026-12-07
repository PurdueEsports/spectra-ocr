import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from tests import REPO

import project
import spectra


class ProjectTests(unittest.TestCase):
    def test_bundled_files_exist(self):
        for path in (project.SPIKE_TEMPLATE, project.TEMPLATES / "spike.LICENSE", project.VAL26_PATCH,
                     project.POSTGAME_PAGE, REPO / "examples/roster.json"):
            with self.subTest(path=path):
                self.assertTrue(path.is_file())

    def test_patch_digest_ignores_line_endings(self):
        with tempfile.TemporaryDirectory() as folder:
            lf, crlf = Path(folder) / "lf.patch", Path(folder) / "crlf.patch"
            lf.write_bytes(b"a\nb\n")
            crlf.write_bytes(b"a\r\nb\r\n")
            with mock.patch.object(project, "VAL26_PATCH", lf):
                first = project.patch_digest()
            with mock.patch.object(project, "VAL26_PATCH", crlf):
                self.assertEqual(project.patch_digest(), first)

    def test_build_status(self):
        with tempfile.TemporaryDirectory() as folder:
            dist = Path(folder) / "dist/browser"
            ok, detail = project.frontend_build_status(dist)
            self.assertFalse(ok)
            self.assertIn("spectra.py setup", detail)
            dist.mkdir(parents=True)
            (dist / "index.html").write_text("", encoding="utf-8")
            self.assertTrue(project.frontend_build_status(dist)[0])
            stamp = project.build_stamp(dist)
            stamp.write_text(json.dumps({"patch": "old"}), encoding="utf-8")
            self.assertFalse(project.frontend_build_status(dist)[0])
            stamp.write_text(json.dumps({"patch": project.patch_digest(), "built": "today"}), encoding="utf-8")
            self.assertEqual(project.frontend_build_status(dist), (True, f"{dist} (built today)"))


class LauncherTests(unittest.TestCase):
    def test_patch_files_lists_every_patched_path(self):
        files = spectra.patch_files()
        self.assertIn("src/app/services/observer-reader.ts", files)
        self.assertTrue(all(not name.startswith("b/") for name in files))

    def test_replay_uses_the_panel_reader_flags(self):
        source = (REPO / "reader/operator_panel.py").read_text(encoding="utf-8")
        for flag in spectra.READER_FLAGS:
            self.assertIn(f'"{flag}"', source)


if __name__ == "__main__":
    unittest.main()
