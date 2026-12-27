# win-health-snapshot

Lightweight, single-file Windows system health snapshot tool powered by [`psutil`](https://github.com/giampaolo/psutil) and [`rich`](https://github.com/Textualize/rich) — with a sleek terminal dashboard, modern dark-mode desktop GUI (`--gui`), JSON export, and Markdown report generation.

## Preview

> **Terminal screenshot placeholder** — capture a screenshot of `python snapshot.py` and save it as `assets/terminal-snapshot.png`, then uncomment the line below.
>
> <!-- ![win-health-snapshot terminal UI](assets/terminal-snapshot.png) -->

<!-- Optional GUI preview: ![win-health-snapshot desktop GUI](assets/gui-snapshot.png) -->

## Features

- **System & Health Score** — Hostname, Windows build detection, Python version, uptime, and a weighted `0–100` health badge (`Healthy`, `Elevated`, `Warning`) with threshold alerts.
- **CPU** — Model name, core/thread count, clock speed, overall & per-core utilization sparkline, and rolling history chart in GUI mode.
- **Memory & Swap** — Used, available, total RAM, and swap utilization bars.
- **Storage** — Mounted fixed drives with inline usage bars, filesystem type, free space, and cumulative Disk I/O counters.
- **Network & Power** — Cumulative sent/received totals, live throughput rates in GUI mode, active IPv4 interfaces with link speeds, and battery status when present.
- **Top Processes** — Ranked by normalized CPU% and memory usage (System Idle Process excluded).
- **Zero extra GUI dependencies** — Optional `--gui` mode uses Python's built-in `tkinter` styled with a custom dark-mode canvas UI, high-DPI scaling, and Windows dark title bar support.

## Installation

Requires **Python 3.10+** on Windows.

```powershell
git clone https://github.com/ThodorisAvramis/win-health-snapshot.git
cd win-health-snapshot

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Usage

### Sleek terminal snapshot (default)

```powershell
python snapshot.py
```

### JSON output

Print structured JSON to stdout (or save with `-o`):

```powershell
python snapshot.py --json
python snapshot.py --json -o snapshot.json
```

### Markdown report

Export a clean report directly to a file (or omit `-o` to print to stdout):

```powershell
python snapshot.py --md -o report.md
```

### Modern dark-mode desktop GUI

```powershell
python snapshot.py --gui
```

Includes live auto-refresh, CPU history sparkline, radial gauges, quick `Export MD` / `Export JSON` dialogs, and one-click `Copy Summary`.

### Options

| Flag | Default | Description |
| --- | --- | --- |
| `--json` | off | Output snapshot as formatted JSON |
| `--md` | off | Output snapshot as a Markdown report |
| `-o`, `--output PATH` | stdout | Write `--json` or `--md` output to a file |
| `--gui` | off | Launch the dark-mode desktop GUI |
| `--top N` | `5` | Number of top processes per category (`1–50`) |
| `--interval SEC` | `0.4` | CPU sampling window in seconds (`0.0–5.0`) |
| `--refresh SEC` | `2.0` | Auto-refresh interval in `--gui` mode (`1.0–60.0`) |
| `--version` | — | Show version and exit |

## Project Structure

```text
win-health-snapshot/
├── snapshot.py        # Single-file collector, Rich TUI, Tkinter GUI, JSON/MD exporters
├── requirements.txt   # psutil and rich
├── .gitignore         # Standard Python ignores
└── README.md
```
