# win-health-snapshot

Lightweight, single-file Windows system health snapshot tool powered by [`psutil`](https://github.com/giampaolo/psutil) and [`rich`](https://github.com/Textualize/rich) — available as a standalone `.exe` or Python script, with a sleek terminal dashboard, modern dark-mode desktop GUI (`--gui`), JSON export, and Markdown report generation.

## Preview

![win-health-snapshot terminal dashboard](assets/terminal-snapshot.svg)

<sub>Sample output with anonymized demo data. Run `--gui` for the dark-mode desktop dashboard.</sub>

## Features

- **System & Health Score** — Hostname, Windows build detection, Python version, uptime, and a weighted `0–100` health badge (`Healthy`, `Elevated`, `Warning`) with threshold alerts.
- **CPU** — Model name, core/thread count, clock speed, overall & per-core utilization sparkline, and rolling history chart in GUI mode.
- **Memory & Swap** — Used, available, total RAM, and swap utilization bars (handles disabled Windows PDH counters gracefully).
- **Storage** — Mounted fixed drives with inline usage bars, filesystem type, free space, and cumulative Disk I/O counters.
- **Network & Power** — Cumulative sent/received totals, live throughput rates in GUI mode, active IPv4 interfaces with accurate link speeds (hides Windows virtual-adapter `4294 Mb` placeholders), and battery status when present.
- **Top Processes** — Ranked by normalized CPU% and memory usage (System Idle Process excluded).
- **Zero extra GUI dependencies** — Optional `--gui` mode uses Python's built-in `tkinter` styled with a custom dark-mode canvas UI, high-DPI scaling, and Windows dark title bar support.
- **Standalone executable** — Packaged as a single `win-health-snapshot.exe` with no Python installation required (double-click pauses cleanly before closing).

## Quick Start

### Option 1: Download the `.exe` (No Python Required)

Download `win-health-snapshot.exe` from the [latest GitHub Release](https://github.com/ThodorisAvramis/win-health-snapshot/releases/latest).

- **Double-click** `win-health-snapshot.exe` in File Explorer to view a terminal health snapshot.
- Or run from PowerShell:

```powershell
.\win-health-snapshot.exe         # Terminal dashboard
.\win-health-snapshot.exe --gui   # Dark-mode desktop GUI
```

### Option 2: Run from Source (Python 3.10+)

```powershell
git clone https://github.com/ThodorisAvramis/win-health-snapshot.git
cd win-health-snapshot

python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt

python snapshot.py                # Terminal dashboard
python snapshot.py --gui          # Dark-mode desktop GUI
```

> Inside `--gui`, `Export MD`, `Export JSON`, and `Copy` are available as clickable buttons — no command-line flags needed.

## Optional Exports & Advanced Usage

Use either `.\win-health-snapshot.exe` or `python snapshot.py` with any flag below:

```powershell
# Structured JSON (stdout or file)
python snapshot.py --json
python snapshot.py --json -o snapshot.json

# Markdown report (omit -o to print to stdout)
python snapshot.py --md -o report.md
```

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

## Build the `.exe` Yourself

```powershell
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt pyinstaller
pyinstaller --onefile --console --clean --name win-health-snapshot --collect-submodules rich._unicode_data snapshot.py
```

The standalone binary is written to `dist\win-health-snapshot.exe`.

## Project Structure

```text
win-health-snapshot/
├── snapshot.py                  # Single-file collector, Rich TUI, Tkinter GUI, JSON/MD exporters
├── requirements.txt             # psutil and rich (runtime dependencies)
├── assets/
│   └── terminal-snapshot.svg    # README terminal preview
├── .gitignore                   # Python, PyInstaller, and generated report ignores
└── README.md
```
