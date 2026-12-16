# tidy

Sorts your Downloads folder into `Category/YYYY-MM/` folders, catches duplicates by content, and can undo. One file, standard library only, Python 3.11+.

```bash
python3 tidy.py sort --dry-run     # preview
python3 tidy.py sort               # do it
python3 tidy.py undo               # put the last run back
python3 tidy.py watch              # keep sorting as files arrive (polls every 3s)
python3 tidy.py dupes ~/Documents  # list duplicate files anywhere; changes nothing
```

- Only loose files in the top level are moved. Folders, hidden files and in-progress downloads (`.part`, `.crdownload`, or anything changed in the last 5s) are left alone.
- Duplicates are matched on SHA-256 content, not names. The oldest copy is sorted, and later copies go to `Duplicates/` for you to review. Nothing is ever deleted.
- Name clashes become `file (1).pdf`.
- Each move is logged to `.tidy-log.jsonl` in the destination, and `undo` reverses one run at a time.
- Settings: see `tidy.example.toml` (copy it to `~/.config/tidy.toml`).

Run it in the background with systemd: `~/.config/systemd/user/tidy.service`

```ini
[Service]
ExecStart=/usr/bin/python3 %h/bin/tidy/tidy.py watch
Restart=on-failure
[Install]
WantedBy=default.target
```
then `systemctl --user enable --now tidy`.

Tests: `python3 -m unittest test_tidy`
