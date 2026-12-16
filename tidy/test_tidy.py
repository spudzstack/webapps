import contextlib
import io
import os
import tempfile
import time
import unittest
from pathlib import Path

import tidy

OLD = time.time() - 3600  # an hour ago: past the "still downloading" window


def touch(path: Path, content: bytes = b"x", mtime: float = OLD) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    os.utime(path, (mtime, mtime))
    return path


def quiet(fn, *a):
    with contextlib.redirect_stdout(io.StringIO()) as out:
        fn(*a)
    return out.getvalue()


class TidyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dl = Path(self.tmp.name)
        self.cfg = tidy.Config(source=self.dl, dest=self.dl)
        self.month = time.strftime("%Y-%m", time.localtime(OLD))

    def tearDown(self):
        self.tmp.cleanup()

    def sort(self):
        moves = tidy.plan(self.cfg)
        tidy.apply(moves, self.cfg)
        return moves

    def test_sorts_by_category_and_month(self):
        touch(self.dl / "photo.JPG")
        touch(self.dl / "report.pdf", b"pdf")
        touch(self.dl / "backup.tar.gz", b"tgz")
        touch(self.dl / "mystery.xyz", b"?")
        self.sort()
        self.assertTrue((self.dl / "Images" / self.month / "photo.JPG").exists())
        self.assertTrue((self.dl / "Documents" / self.month / "report.pdf").exists())
        self.assertTrue((self.dl / "Archives" / self.month / "backup.tar.gz").exists())
        self.assertTrue((self.dl / "Other" / self.month / "mystery.xyz").exists())

    def test_skips_partial_hidden_and_fresh_files(self):
        touch(self.dl / "big.iso.part")
        touch(self.dl / "movie.mp4.crdownload")
        touch(self.dl / ".hidden")
        touch(self.dl / "just-landed.pdf", mtime=time.time())
        self.assertEqual(tidy.plan(self.cfg), [])

    def test_leaves_folders_alone(self):
        touch(self.dl / "my-project" / "main.py")
        self.assertEqual(tidy.plan(self.cfg), [])

    def test_name_collision_gets_numbered(self):
        touch(self.dl / "Documents" / self.month / "cv.pdf", b"old")
        touch(self.dl / "cv.pdf", b"new")
        self.sort()
        self.assertEqual((self.dl / "Documents" / self.month / "cv (1).pdf").read_bytes(), b"new")

    def test_duplicate_of_sorted_file_goes_to_duplicates(self):
        touch(self.dl / "Documents" / self.month / "invoice.pdf", b"same bytes")
        touch(self.dl / "invoice (1).pdf", b"same bytes")
        moves = self.sort()
        self.assertTrue(moves[0].reason.startswith("duplicate"))
        self.assertTrue((self.dl / "Duplicates" / "invoice (1).pdf").exists())

    def test_duplicates_within_one_run(self):
        touch(self.dl / "a.png", b"pixels")
        touch(self.dl / "b.png", b"pixels")
        self.sort()
        self.assertTrue((self.dl / "Images" / self.month / "a.png").exists())
        self.assertTrue((self.dl / "Duplicates" / "b.png").exists())

    def test_same_size_different_content_not_duplicate(self):
        touch(self.dl / "Documents" / self.month / "a.txt", b"aaaa")
        touch(self.dl / "b.txt", b"bbbb")
        self.sort()
        self.assertTrue((self.dl / "Documents" / self.month / "b.txt").exists())

    def test_keep_mode_sorts_duplicates_normally(self):
        self.cfg.duplicates = "keep"
        touch(self.dl / "a.png", b"pixels")
        touch(self.dl / "b.png", b"pixels")
        self.sort()
        self.assertTrue((self.dl / "Images" / self.month / "b.png").exists())

    def test_separate_dest(self):
        dest = self.dl / "sorted-elsewhere"
        self.cfg.dest = dest
        touch(self.dl / "song.mp3")
        self.sort()
        self.assertTrue((dest / "Audio" / self.month / "song.mp3").exists())

    def test_dry_run_changes_nothing(self):
        touch(self.dl / "photo.png")
        out = quiet(tidy.cmd_sort, self.cfg, True)
        self.assertIn("would move 1", out)
        self.assertTrue((self.dl / "photo.png").exists())

    def test_undo_restores_last_run_only(self):
        touch(self.dl / "first.pdf", b"1")
        self.sort()
        touch(self.dl / "second.png", b"2")
        touch(self.dl / "third.png", b"3")
        self.sort()
        quiet(tidy.cmd_undo, self.cfg)
        self.assertTrue((self.dl / "second.png").exists())
        self.assertTrue((self.dl / "third.png").exists())
        self.assertFalse((self.dl / "Images").exists())  # emptied folders removed
        self.assertTrue((self.dl / "Documents" / self.month / "first.pdf").exists())
        quiet(tidy.cmd_undo, self.cfg)
        self.assertTrue((self.dl / "first.pdf").exists())

    def test_config_file(self):
        conf = self.dl / "tidy.toml"
        conf.write_text('by_month = false\n[categories]\n"Books" = ["epub", ".mobi"]\n')
        cfg = tidy.Config.load(conf, self.dl)
        self.assertFalse(cfg.by_month)
        self.assertEqual(cfg.ext_map()["epub"], "Books")
        self.assertEqual(cfg.ext_map()["mobi"], "Books")
        self.assertEqual(cfg.ext_map()["pdf"], "Documents")

    def test_dupes_report(self):
        touch(self.dl / "x" / "a.bin", b"z" * 2048)
        touch(self.dl / "y" / "b.bin", b"z" * 2048)
        out = quiet(tidy.cmd_dupes, self.dl)
        self.assertIn("1 group(s), 2.0 KB reclaimable", out)


if __name__ == "__main__":
    unittest.main()
