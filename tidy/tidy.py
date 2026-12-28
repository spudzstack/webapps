#!/usr/bin/env python3
"""tidy — keep your Downloads folder sorted.

Moves files from a source folder into Category/YYYY-MM/ subfolders, spots
duplicates by content hash, can watch the folder continuously, and can undo
its last run. Standard library only (Python 3.11+).

    tidy.py sort [--dry-run]      sort what's there now
    tidy.py watch [--interval N]  keep sorting as new files land
    tidy.py dupes [PATH]          report duplicate files (changes nothing)
    tidy.py undo                  put back everything the last run moved
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import shutil
import stat
import sys
import time
import tomllib
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

LOG_NAME = ".tidy-log.jsonl"
DUPLICATES_DIR = "Duplicates"
OTHER = "Other"

DEFAULT_CATEGORIES: dict[str, list[str]] = {
    "Images": ["jpg", "jpeg", "png", "gif", "webp", "heic", "svg", "bmp", "tiff", "ico", "avif"],
    "Documents": ["pdf", "doc", "docx", "odt", "rtf", "txt", "md", "epub", "pages"],
    "Spreadsheets": ["xls", "xlsx", "ods", "csv", "tsv", "numbers"],
    "Slides": ["ppt", "pptx", "odp", "key"],
    "Archives": ["zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "rar", "zst"],
    "Installers": ["deb", "rpm", "appimage", "flatpak", "snap", "exe", "msi", "dmg", "pkg", "apk"],
    "Audio": ["mp3", "wav", "flac", "ogg", "m4a", "aac", "opus"],
    "Video": ["mp4", "mkv", "mov", "avi", "webm", "m4v"],
    "Code": ["py", "js", "ts", "json", "yaml", "yml", "toml", "sh", "ipynb", "html", "css", "sql", "xml"],
    "Fonts": ["ttf", "otf", "woff", "woff2"],
    "Disk Images": ["iso", "img", "qcow2", "vmdk"],
    "Torrents": ["torrent"],
}

# Browsers write these while a download is still in progress.
DEFAULT_IGNORE = ["*.part", "*.crdownload", "*.download", "*.tmp", "*.opdownload", "*.partial", ".*"]

# Multi-part extensions to recognise before falling back to the last suffix.
COMPOUND_EXTS = ("tar.gz", "tar.bz2", "tar.xz", "tar.zst")


@dataclass
class Config:
    source: Path
    dest: Path
    categories: dict[str, list[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_CATEGORIES.items()})
    by_month: bool = True
    duplicates: str = "move"  # "move" to Duplicates/, or "keep" (sort normally, just report)
    ignore: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORE))
    settle_seconds: float = 5.0  # skip files modified more recently than this (still downloading)

    @classmethod
    def load(cls, path: Path | None, source: Path | None = None) -> "Config":
        data: dict = {}
        if path and path.is_file():
            with path.open("rb") as f:  # TOML is always UTF-8; tomllib reads bytes
                data = tomllib.load(f)
        # Absolute, normalised paths: index comparisons and the undo log depend on it.
        src = Path(source or data.get("source") or Path.home() / "Downloads").expanduser().resolve()
        dest = Path(data.get("dest") or src).expanduser().resolve()
        cfg = cls(source=src, dest=dest)
        if data.get("replace_default_categories"):
            cfg.categories = {}
        for name, exts in data.get("categories", {}).items():
            exts = [e.lower().lstrip(".") for e in exts]
            # An extension the user assigns belongs to that category only, whichever
            # default category had it before.
            for other in cfg.categories.values():
                other[:] = [e for e in other if e not in exts]
            cfg.categories[name] = cfg.categories.get(name, []) + exts
        cfg.by_month = data.get("by_month", cfg.by_month)
        cfg.duplicates = data.get("duplicates", cfg.duplicates)
        if cfg.duplicates not in ("move", "keep"):
            raise SystemExit(f"config: duplicates must be 'move' or 'keep', not {cfg.duplicates!r}")
        cfg.ignore = cfg.ignore + data.get("ignore", [])
        cfg.settle_seconds = float(data.get("settle_seconds", cfg.settle_seconds))
        return cfg

    def ext_map(self) -> dict[str, str]:
        # Each extension is in one category (load() enforces this for user config).
        return {ext: name for name, exts in self.categories.items() for ext in exts}


# ---------------------------------------------------------------- helpers

def extension(path: Path) -> str:
    name = path.name.lower()
    for ext in COMPOUND_EXTS:
        if name.endswith("." + ext):
            return ext
    return path.suffix.lower().lstrip(".")


def file_hash(path: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while block := f.read(chunk):
            h.update(block)
    return h.hexdigest()


def free_name(target: Path, taken: set[Path] = frozenset()) -> Path:
    """Return target, or 'name (1).ext', 'name (2).ext'... if it already exists."""
    if not target.exists() and target not in taken:
        return target
    ext = extension(target)
    stem = target.name[: -(len(ext) + 1)] if ext else target.name
    suffix = f".{ext}" if ext else ""
    n = 1
    while True:
        candidate = target.with_name(f"{stem} ({n}){suffix}")
        if not candidate.exists() and candidate not in taken:
            return candidate
        n += 1


def rel(p: Path, cfg: Config) -> str:
    for base in (cfg.dest, cfg.source):
        if p.is_relative_to(base):
            return str(p.relative_to(base))
    return str(p)


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


class HashIndex:
    """Content index of files already sorted. Hashes only when sizes collide."""

    def __init__(self, root: Path, unsorted: Path):
        self.by_size: dict[int, list[Path]] = {}
        self.hashes: dict[Path, str] = {}
        if not root.exists():
            return
        for p in root.rglob("*"):
            # Files sitting loose in the source folder are the ones being sorted,
            # not the "already have it" set.
            if p.is_file() and not p.is_symlink() and p.parent != unsorted and p.name != LOG_NAME:
                try:
                    self.add(p)
                except FileNotFoundError:
                    pass  # removed while we were scanning

    def add(self, p: Path, digest: str | None = None, size: int | None = None) -> None:
        self.by_size.setdefault(p.stat().st_size if size is None else size, []).append(p)
        if digest:
            self.hashes[p] = digest

    def _hash(self, p: Path) -> str:
        if p not in self.hashes:
            self.hashes[p] = file_hash(p)
        return self.hashes[p]

    def find(self, p: Path) -> tuple[Path | None, str | None]:
        """Return (existing copy, hash of p) — hash is None if no size match."""
        candidates = [c for c in self.by_size.get(p.stat().st_size, []) if c.exists()]
        if not candidates:
            return None, None
        digest = file_hash(p)
        for c in candidates:
            try:
                if self._hash(c) == digest:
                    return c, digest
            except FileNotFoundError:
                continue
        return None, digest


# ---------------------------------------------------------------- sorting

@dataclass
class Move:
    src: Path
    dst: Path
    reason: str  # category name, or "duplicate of <path>"


def plan(cfg: Config, now: float | None = None) -> list[Move]:
    now = time.time() if now is None else now
    ext_map = cfg.ext_map()
    index = HashIndex(cfg.dest, unsorted=cfg.source)
    moves: list[Move] = []
    taken: set[Path] = set()

    files: list[tuple[Path, os.stat_result]] = []
    for p in cfg.source.iterdir():
        if p.is_symlink() or p.name == LOG_NAME:
            continue
        if any(fnmatch.fnmatch(p.name.lower(), pat.lower()) for pat in cfg.ignore):
            continue
        try:
            st = p.stat()
        except FileNotFoundError:
            continue  # vanished between listing and now (e.g. browser renamed a .part)
        if stat.S_ISREG(st.st_mode):
            files.append((p, st))

    # Oldest first, so between two new copies the original is kept and the later one is the duplicate.
    for p, listed_st in sorted(files, key=lambda f: (f[1].st_mtime, f[0].name)):
        try:
            st = p.stat()  # fresh look: it may have been written to since it was listed
        except FileNotFoundError:
            continue
        if now - st.st_mtime < cfg.settle_seconds:
            continue  # probably still being written
        try:
            existing, digest = index.find(p)
        except FileNotFoundError:
            continue
        if existing and cfg.duplicates == "move":
            dst = free_name(cfg.dest / DUPLICATES_DIR / p.name, taken)
            reason = f"duplicate of {rel(existing, cfg)}"
        else:
            ext = extension(p)  # "tar.gz" falls back to "gz" unless listed itself
            category = ext_map.get(ext) or ext_map.get(ext.rsplit(".", 1)[-1], OTHER)
            folder = cfg.dest / category
            if cfg.by_month:
                folder /= datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m")
            dst = free_name(folder / p.name, taken)
            reason = category + (f" (duplicate of {rel(existing, cfg)})" if existing else "")
            # Remember it, so an identical file later in this same run is caught.
            index.add(p, digest, st.st_size)
        taken.add(dst)
        moves.append(Move(p, dst, reason))
    return moves


def apply(moves: list[Move], cfg: Config) -> int:
    if not moves:
        return 0
    run_id = uuid.uuid4().hex[:8]
    log = cfg.dest / LOG_NAME
    cfg.dest.mkdir(parents=True, exist_ok=True)
    done = 0
    with log.open("a") as f:
        for m in moves:
            if not m.src.exists():
                continue
            m.dst.parent.mkdir(parents=True, exist_ok=True)
            dst = free_name(m.dst)  # re-check: something may have appeared since planning
            shutil.move(str(m.src), str(dst))
            f.write(json.dumps({"run": run_id, "ts": time.time(), "src": str(m.src),
                                "dst": str(dst), "reason": m.reason}) + "\n")
            done += 1
    return done


def print_moves(moves: list[Move], cfg: Config, dry: bool) -> None:
    verb = "would move" if dry else "moved"
    for m in moves:
        print(f"  {m.src.name}  →  {m.dst.relative_to(cfg.dest)}"
              + (f"   [{m.reason}]" if m.reason.startswith("duplicate") else ""))
    dupes = sum(1 for m in moves if m.reason.startswith("duplicate"))
    print(f"{verb} {len(moves)} file(s)" + (f", {dupes} duplicate(s)" if dupes else ""))


# ---------------------------------------------------------------- commands

def cmd_sort(cfg: Config, dry_run: bool) -> None:
    moves = plan(cfg)
    if not moves:
        print("Nothing to sort.")
        return
    print_moves(moves, cfg, dry_run)
    if not dry_run:
        apply(moves, cfg)
        print("Run `tidy.py undo` to put them back.")


def cmd_watch(cfg: Config, interval: float) -> None:
    sys.stdout.reconfigure(line_buffering=True)  # show up promptly in logs / journalctl
    print(f"Watching {cfg.source} every {interval:g}s — Ctrl+C to stop.")
    try:
        while True:
            moves = plan(cfg)
            if moves:
                print(datetime.now().strftime("[%H:%M:%S]"))
                print_moves(moves, cfg, dry=False)
                apply(moves, cfg)
            time.sleep(interval)
    except KeyboardInterrupt:
        print("\nStopped.")


def cmd_dupes(root: Path) -> None:
    by_size: dict[int, list[Path]] = {}
    for p in root.rglob("*"):
        if p.is_file() and not p.is_symlink() and p.name != LOG_NAME:
            try:
                by_size.setdefault(p.stat().st_size, []).append(p)
            except FileNotFoundError:
                pass
    groups: dict[str, list[Path]] = {}
    for size, paths in by_size.items():
        if len(paths) < 2 or size == 0:
            continue
        for p in paths:
            try:
                groups.setdefault(file_hash(p), []).append(p)
            except FileNotFoundError:
                pass
    groups = {h: ps for h, ps in groups.items() if len(ps) > 1}
    if not groups:
        print("No duplicates found.")
        return
    wasted = 0
    for ps in sorted(groups.values(), key=lambda ps: -ps[0].stat().st_size):
        size = ps[0].stat().st_size
        wasted += size * (len(ps) - 1)
        print(f"{human(size)} × {len(ps)}")
        for p in sorted(ps, key=lambda p: p.stat().st_mtime):
            print(f"    {p.relative_to(root)}")
    print(f"\n{len(groups)} group(s), {human(wasted)} reclaimable. Nothing was changed.")


def cmd_undo(cfg: Config) -> None:
    log = cfg.dest / LOG_NAME
    if not log.exists():
        print("Nothing to undo.")
        return
    entries = [json.loads(line) for line in log.read_text().splitlines() if line.strip()]
    if not entries:
        print("Nothing to undo.")
        return
    run = entries[-1]["run"]
    last = [e for e in entries if e["run"] == run]
    restored, conflicts, gone = 0, [], []
    for e in reversed(last):
        src, dst = Path(e["src"]), Path(e["dst"])
        if not dst.exists():
            gone.append(e)  # deleted or moved away since: nothing to restore
        elif src.exists():
            conflicts.append(e)  # something new sits at the original path
        else:
            src.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(dst), str(src))
            restored += 1
            # Tidy up folders we emptied.
            for d in (dst.parent, dst.parent.parent):
                if d != cfg.dest and d.is_dir() and not any(d.iterdir()):
                    d.rmdir()
    # Keep only conflicts, so a later undo can retry them once the way is clear.
    # Records for files that no longer exist are dropped, so undo can move on to older runs.
    keep = [e for e in entries if e["run"] != run or e in conflicts]
    log.write_text("".join(json.dumps(e) + "\n" for e in keep))
    print(f"Restored {restored} file(s) from run {run}.")
    for e in gone:
        print(f"  can't restore {Path(e['src']).name}: no longer at {e['dst']} (dropped from the log)")
    for e in conflicts:
        print(f"  skipped {Path(e['src']).name}: another file is now at {e['src']} "
              "(kept in the log; move that file and run undo again)")


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="tidy.py", description=__doc__.split("\n")[0])
    ap.add_argument("-c", "--config", type=Path,
                    default=Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "tidy.toml",
                    help="config file (default: ~/.config/tidy.toml)")
    ap.add_argument("-s", "--source", type=Path, help="folder to sort (default: ~/Downloads)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_sort = sub.add_parser("sort", help="sort files now")
    p_sort.add_argument("-n", "--dry-run", action="store_true", help="show what would move")
    p_watch = sub.add_parser("watch", help="keep sorting new files")
    p_watch.add_argument("-i", "--interval", type=float, default=3.0)
    p_dupes = sub.add_parser("dupes", help="report duplicates, change nothing")
    p_dupes.add_argument("path", nargs="?", type=Path)
    sub.add_parser("undo", help="undo the last sort run")
    args = ap.parse_args(argv)

    cfg = Config.load(args.config, args.source)
    if args.cmd != "dupes" and not cfg.source.is_dir():
        sys.exit(f"No such folder: {cfg.source}")
    if args.cmd == "sort":
        cmd_sort(cfg, args.dry_run)
    elif args.cmd == "watch":
        cmd_watch(cfg, args.interval)
    elif args.cmd == "dupes":
        cmd_dupes((args.path or cfg.dest).expanduser())
    elif args.cmd == "undo":
        cmd_undo(cfg)


if __name__ == "__main__":
    main()
