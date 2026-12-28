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


    def test_user_category_overrides_default_and_extends(self):
        conf = self.dl / "tidy.toml"
        conf.write_text('[categories]\nImages = ["pdf"]\nDocuments = ["org"]\n', encoding="utf-8")
        cfg = tidy.Config.load(conf, self.dl)
        m = cfg.ext_map()
        self.assertEqual(m["pdf"], "Images")       # override beats the built-in Documents
        self.assertEqual(m["org"], "Documents")    # extending keeps the built-ins
        self.assertEqual(m["docx"], "Documents")
        self.assertIn("pdf", tidy.DEFAULT_CATEGORIES["Documents"])  # defaults not mutated

    def test_replace_default_categories(self):
        conf = self.dl / "tidy.toml"
        conf.write_text('replace_default_categories = true\n[categories]\nStuff = ["pdf"]\n', encoding="utf-8")
        cfg = tidy.Config.load(conf, self.dl)
        self.assertEqual(cfg.ext_map(), {"pdf": "Stuff"})

    def test_example_config_loads_with_every_option_uncommented(self):
        example = Path(tidy.__file__).with_name("tidy.example.toml").read_text(encoding="utf-8")
        uncommented = "\n".join(l[2:] if l.startswith("# ") and "=" in l.split("#")[1] else l
                                 for l in example.splitlines())
        conf = self.dl / "tidy.toml"
        conf.write_text(uncommented, encoding="utf-8")
        cfg = tidy.Config.load(conf, self.dl)
        self.assertEqual(cfg.ext_map()["epub"], "Books")
        self.assertNotIn("Documents", cfg.categories)  # replace_default_categories took effect

    def test_config_is_read_as_utf8(self):
        conf = self.dl / "tidy.toml"
        conf.write_bytes('[categories]\n"Fotos ünd Bilder" = ["raw"]\n'.encode("utf-8"))
        self.assertEqual(tidy.Config.load(conf, self.dl).ext_map()["raw"], "Fotos ünd Bilder")

    def test_relative_source_is_resolved(self):
        touch(self.dl / "Documents" / self.month / "keep.pdf", b"already sorted")
        touch(self.dl / "new.pdf", b"different")
        cwd = os.getcwd()
        try:
            os.chdir(self.dl.parent)
            cfg = tidy.Config.load(None, Path(self.dl.name))
        finally:
            os.chdir(cwd)
        self.assertTrue(cfg.source.is_absolute())
        moves = tidy.plan(cfg)
        self.assertEqual([m.reason for m in moves], ["Documents"])  # not a false duplicate

    def test_undo_keeps_records_it_could_not_restore(self):
        touch(self.dl / "a.pdf", b"a")
        touch(self.dl / "b.pdf", b"b")
        self.sort()
        touch(self.dl / "a.pdf", b"new file in the way")
        out = quiet(tidy.cmd_undo, self.cfg)
        self.assertIn("Restored 1", out)
        (self.dl / "a.pdf").unlink()
        out = quiet(tidy.cmd_undo, self.cfg)
        self.assertIn("Restored 1", out)
        self.assertEqual((self.dl / "a.pdf").read_bytes(), b"a")

    def test_file_vanishing_during_planning_is_skipped(self):
        touch(self.dl / "stays.pdf", b"1")
        gone = touch(self.dl / "gone.pdf", b"2")
        real_stat, real_iterdir = Path.stat, Path.iterdir
        listed = {"yes": False}

        def iterdir(path):
            items = list(real_iterdir(path))
            listed["yes"] = listed["yes"] or path == self.dl
            return iter(items)

        def stat(path, *a, **kw):
            result = real_stat(path, *a, **kw)
            if listed["yes"] and path == gone and os.path.lexists(gone):
                gone.unlink()  # listed and looked at once, then gone before the next look
            return result

        Path.stat, Path.iterdir = stat, iterdir
        try:
            moves = tidy.plan(self.cfg)
        finally:
            Path.stat, Path.iterdir = real_stat, real_iterdir
        self.assertEqual([m.src.name for m in moves], ["stays.pdf"])


    def test_undo_drops_records_for_deleted_files_and_moves_on(self):
        touch(self.dl / "older.pdf", b"o")
        self.sort()
        touch(self.dl / "newer.pdf", b"n")
        self.sort()
        (self.dl / "Documents" / self.month / "newer.pdf").unlink()  # user deleted it
        out = quiet(tidy.cmd_undo, self.cfg)
        self.assertIn("can't restore newer.pdf", out)
        quiet(tidy.cmd_undo, self.cfg)  # must reach the older run, not get stuck
        self.assertTrue((self.dl / "older.pdf").exists())

    def test_settle_check_uses_fresh_mtime(self):
        f = touch(self.dl / "growing.pdf", b"1")
        real_iterdir = Path.iterdir

        def iterdir(path):
            items = list(real_iterdir(path))
            if path == self.dl:
                os.utime(f)  # written to again right after being listed
            return iter(items)

        Path.iterdir = iterdir
        try:
            moves = tidy.plan(self.cfg)
        finally:
            Path.iterdir = real_iterdir
        self.assertEqual(moves, [])


if __name__ == "__main__":
    unittest.main()
