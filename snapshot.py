#!/usr/bin/env python3
"""win-health-snapshot: Lightweight Windows system health snapshot tool.

Provides a sleek Rich terminal dashboard (default), a modern dark-mode Tkinter
desktop GUI (--gui), structured JSON output (--json), and Markdown reports
(--md -o report.md). Single-file with only psutil and rich as dependencies.
"""

from __future__ import annotations

import argparse
import ctypes
import getpass
import json
import os
import platform
import queue
import socket
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psutil
from rich import box
from rich.console import Console, Group
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

__version__ = "1.1.0"

# Shared palette (slate midnight + sky / indigo / emerald / amber / rose)
PALETTE = {
    "bg": "#0b1120",
    "card": "#111827",
    "card_alt": "#162032",
    "border": "#1f2c40",
    "border_strong": "#334155",
    "track": "#1e293b",
    "text": "#f1f5f9",
    "text_soft": "#cbd5e1",
    "muted": "#94a3b8",
    "dim": "#64748b",
    "accent": "#38bdf8",
    "indigo": "#818cf8",
    "healthy": "#34d399",
    "healthy_bg": "#064e3b",
    "elevated": "#fbbf24",
    "elevated_bg": "#451a03",
    "warning": "#f87171",
    "warning_bg": "#450a0a",
}

SPARK_BLOCKS = "▁▂▃▄▅▆▇█"


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------

def fmt_bytes(num_bytes: float) -> str:
    """Format byte counts into concise binary units."""
    value = float(max(0.0, num_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if value < 1024.0 or unit == "PB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{value:.1f} PB"


def fmt_rate(bytes_per_sec: float) -> str:
    """Format network throughput rate."""
    return f"{fmt_bytes(bytes_per_sec)}/s"


def fmt_uptime(seconds: float) -> str:
    """Format uptime seconds as a compact string."""
    total = max(0, int(seconds))
    days, rem = divmod(total, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, secs = divmod(rem, 60)
    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    if minutes or hours or days:
        parts.append(f"{minutes}m")
    if not parts:
        parts.append(f"{secs}s")
    return " ".join(parts)


def fmt_battery_time(secs_left: int) -> str:
    """Format psutil battery time remaining."""
    if secs_left == psutil.POWER_TIME_UNLIMITED:
        return "Charging / AC"
    if secs_left == psutil.POWER_TIME_UNKNOWN or secs_left < 0:
        return "Estimating..."
    hours, rem = divmod(int(secs_left), 3600)
    minutes = rem // 60
    if hours:
        return f"{hours}h {minutes}m left"
    return f"{minutes}m left"


def metric_status(percent: float, elevated: float = 75.0, warning: float = 90.0) -> str:
    """Map a utilization percentage to a status key."""
    if percent >= warning:
        return "warning"
    if percent >= elevated:
        return "elevated"
    return "healthy"


def status_color(status: str) -> str:
    """Return hex color for a status key."""
    return PALETTE.get(status, PALETTE["accent"])


def unicode_bar(percent: float, width: int = 18) -> str:
    """Render a crisp fixed-width Unicode bar."""
    clamped = max(0.0, min(100.0, percent))
    filled = int(round((clamped / 100.0) * width))
    return "█" * filled + "░" * (width - filled)


def fmt_link_speed(speed_mbps: int) -> str:
    """Format NIC link speed, hiding Windows UINT32_MAX/1e6 virtual placeholder."""
    if speed_mbps <= 0 or speed_mbps >= 4294:
        return "—"
    return f"{speed_mbps} Mb"


def fmt_refresh_label(seconds: float) -> str:
    """Format refresh interval cleanly without trailing .0 or banker's rounding."""
    return f"{seconds:.1f}".rstrip("0").rstrip(".") + "s"


def md_escape(text: str) -> str:
    """Escape pipes and newlines for Markdown tables."""
    return str(text).replace("|", "\\|").replace("\r", " ").replace("\n", " ")


def truncate(text: str, max_len: int) -> str:
    """Truncate text cleanly with an ellipsis."""
    if len(text) <= max_len:
        return text
    return text[: max(1, max_len - 1)].rstrip() + "…"


# ---------------------------------------------------------------------------
# System metadata helpers
# ---------------------------------------------------------------------------

def _detect_os_name() -> tuple[str, str]:
    """Return friendly OS name and build string (handles Windows 11 accurately)."""
    sys_name = platform.system()
    if sys_name == "Windows":
        try:
            ver = sys.getwindowsversion()
            build = int(ver.build)
            friendly = "Windows 11" if ver.major == 10 and build >= 22000 else f"Windows {platform.release()}"
            return friendly, f"Build {build}"
        except Exception:
            return f"Windows {platform.release()}", platform.version()
    return f"{sys_name} {platform.release()}", platform.version()


def _detect_cpu_model() -> str:
    """Read a friendly CPU model name from Windows registry when available."""
    if platform.system() == "Windows":
        try:
            import winreg

            key_path = r"HARDWARE\DESCRIPTION\System\CentralProcessor\0"
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, key_path) as key:
                value, _ = winreg.QueryValueEx(key, "ProcessorNameString")
                cleaned = " ".join(str(value).split())
                if cleaned:
                    return cleaned
        except Exception:
            pass
    fallback = platform.processor().strip()
    return fallback or "Unknown CPU"


def _safe_username() -> str:
    """Return current user name safely in non-interactive shells."""
    try:
        return getpass.getuser()
    except Exception:
        return os.environ.get("USERNAME") or os.environ.get("USER") or "unknown"


def _safe_swap_memory() -> dict[str, Any]:
    """Read swap/pagefile metrics, handling disabled Windows PDH counters."""
    try:
        sw = psutil.swap_memory()
        return {
            "total_bytes": int(sw.total),
            "used_bytes": int(sw.used),
            "free_bytes": int(sw.free),
            "percent": round(float(sw.percent), 1),
            "unavailable": False,
        }
    except (RuntimeError, OSError, NotImplementedError):
        return {
            "total_bytes": 0,
            "used_bytes": 0,
            "free_bytes": 0,
            "percent": 0.0,
            "unavailable": True,
        }


# ---------------------------------------------------------------------------
# Core snapshot collector
# ---------------------------------------------------------------------------

def collect_snapshot(top_n: int = 5, interval: float = 0.4) -> dict[str, Any]:
    """Collect a single JSON-serializable system health snapshot."""
    top_n = max(1, min(50, int(top_n)))
    interval = max(0.0, min(5.0, float(interval)))

    # Prime CPU and per-process CPU delta counters before the single sampling wait.
    psutil.cpu_percent(interval=None)
    psutil.cpu_percent(interval=None, percpu=True)

    primed_procs: list[psutil.Process] = []
    total_processes = 0
    for proc in psutil.process_iter(["pid", "name"]):
        if proc.pid == 0:  # Skip Windows System Idle Process
            continue
        total_processes += 1
        try:
            proc.cpu_percent(interval=None)
            primed_procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    if interval > 0:
        time.sleep(interval)

    now_local = datetime.now().astimezone()
    now_utc = now_local.astimezone(timezone.utc)

    # System
    os_name, os_build = _detect_os_name()
    boot_ts = psutil.boot_time()
    boot_dt = datetime.fromtimestamp(boot_ts).astimezone()
    uptime_secs = max(0.0, time.time() - boot_ts)

    # CPU
    cpu_percent = round(float(psutil.cpu_percent(interval=None)), 1)
    per_core = [round(float(v), 1) for v in psutil.cpu_percent(interval=None, percpu=True)]
    logical_cores = psutil.cpu_count(logical=True) or len(per_core) or 1
    physical_cores = psutil.cpu_count(logical=False) or logical_cores

    freq_info: dict[str, float | None] = {"current_mhz": None, "min_mhz": None, "max_mhz": None}
    try:
        freq = psutil.cpu_freq()
        if freq:
            freq_info = {
                "current_mhz": round(float(freq.current), 1) if freq.current else None,
                "min_mhz": round(float(freq.min), 1) if freq.min else None,
                "max_mhz": round(float(freq.max), 1) if freq.max else None,
            }
    except (NotImplementedError, OSError):
        pass

    # Memory & swap
    vm = psutil.virtual_memory()
    swap_data = _safe_swap_memory()

    # Disks
    disks: list[dict[str, Any]] = []
    seen_mounts: set[str] = set()
    for part in psutil.disk_partitions(all=False):
        mount = part.mountpoint
        if mount in seen_mounts:
            continue
        opts_lower = (part.opts or "").lower()
        if "cdrom" in opts_lower or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(mount)
        except (PermissionError, OSError):
            continue
        seen_mounts.add(mount)
        disks.append(
            {
                "device": part.device,
                "mountpoint": mount,
                "fstype": part.fstype,
                "total_bytes": int(usage.total),
                "used_bytes": int(usage.used),
                "free_bytes": int(usage.free),
                "percent": round(float(usage.percent), 1),
            }
        )
    disks.sort(key=lambda d: d["mountpoint"].lower())

    disk_io: dict[str, int] | None = None
    try:
        dio = psutil.disk_io_counters()
        if dio:
            disk_io = {
                "read_bytes": int(dio.read_bytes),
                "write_bytes": int(dio.write_bytes),
                "read_count": int(dio.read_count),
                "write_count": int(dio.write_count),
            }
    except (RuntimeError, OSError):
        disk_io = None

    # Network
    net_io: dict[str, int] | None = None
    try:
        nio = psutil.net_io_counters()
        if nio:
            net_io = {
                "bytes_sent": int(nio.bytes_sent),
                "bytes_recv": int(nio.bytes_recv),
                "packets_sent": int(nio.packets_sent),
                "packets_recv": int(nio.packets_recv),
                "errin": int(nio.errin),
                "errout": int(nio.errout),
                "dropin": int(nio.dropin),
                "dropout": int(nio.dropout),
            }
    except (RuntimeError, OSError):
        net_io = None

    interfaces: list[dict[str, Any]] = []
    try:
        stats_map = psutil.net_if_stats()
        addrs_map = psutil.net_if_addrs()
        for iface_name, stats in stats_map.items():
            ipv4_addrs = [
                addr.address
                for addr in addrs_map.get(iface_name, [])
                if addr.family == socket.AF_INET and not addr.address.startswith("127.")
            ]
            if not stats.isup or not ipv4_addrs:
                continue
            interfaces.append(
                {
                    "name": iface_name,
                    "is_up": bool(stats.isup),
                    "speed_mbps": int(stats.speed) if stats.speed else 0,
                    "ipv4": ipv4_addrs[0],
                }
            )
        interfaces.sort(
            key=lambda i: (-(0 if i["speed_mbps"] >= 4294 else i["speed_mbps"]), i["name"].lower())
        )
    except OSError:
        interfaces = []

    # Battery
    battery: dict[str, Any] | None = None
    try:
        bat = psutil.sensors_battery()
        if bat is not None:
            secs_left = int(bat.secsleft)
            battery = {
                "percent": round(float(bat.percent), 1),
                "power_plugged": bool(bat.power_plugged),
                "secs_left": secs_left,
                "time_label": fmt_battery_time(secs_left),
            }
    except (NotImplementedError, OSError):
        battery = None

    # Top processes
    proc_entries: list[dict[str, Any]] = []
    for proc in primed_procs:
        try:
            with proc.oneshot():
                name = proc.name() or f"pid-{proc.pid}"
                raw_cpu = proc.cpu_percent(interval=None) or 0.0
                mem_pct = proc.memory_percent() or 0.0
                mem_rss = proc.memory_info().rss
            norm_cpu = round(min(100.0, max(0.0, float(raw_cpu) / logical_cores)), 1)
            proc_entries.append(
                {
                    "pid": int(proc.pid),
                    "name": name,
                    "cpu_percent": norm_cpu,
                    "memory_percent": round(float(mem_pct), 1),
                    "memory_rss_bytes": int(mem_rss),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue

    top_cpu = sorted(
        proc_entries,
        key=lambda p: (p["cpu_percent"], p["memory_rss_bytes"]),
        reverse=True,
    )[:top_n]
    top_memory = sorted(
        proc_entries,
        key=lambda p: (p["memory_rss_bytes"], p["cpu_percent"]),
        reverse=True,
    )[:top_n]

    # Health evaluation & transparent score
    alerts: list[dict[str, str]] = []
    score = 100

    if cpu_percent >= 90:
        score -= 30
        alerts.append({"level": "warning", "message": f"CPU usage critical ({cpu_percent:.1f}%)"})
    elif cpu_percent >= 75:
        score -= 15
        alerts.append({"level": "elevated", "message": f"CPU usage elevated ({cpu_percent:.1f}%)"})

    ram_pct = round(float(vm.percent), 1)
    if ram_pct >= 90:
        score -= 30
        alerts.append({"level": "warning", "message": f"Memory usage critical ({ram_pct:.1f}%)"})
    elif ram_pct >= 80:
        score -= 15
        alerts.append({"level": "elevated", "message": f"Memory usage elevated ({ram_pct:.1f}%)"})

    for disk in disks:
        dp = disk["percent"]
        if dp >= 92:
            score -= 20
            alerts.append({"level": "warning", "message": f"Disk {disk['mountpoint']} nearly full ({dp:.1f}%)"})
        elif dp >= 85:
            score -= 10
            alerts.append({"level": "elevated", "message": f"Disk {disk['mountpoint']} high ({dp:.1f}%)"})

    if battery and not battery["power_plugged"]:
        bp = battery["percent"]
        if bp <= 15:
            score -= 20
            alerts.append({"level": "warning", "message": f"Battery critical ({bp:.0f}%)"})
        elif bp <= 25:
            score -= 10
            alerts.append({"level": "elevated", "message": f"Battery low ({bp:.0f}%)"})

    score = max(0, min(100, score))
    if any(a["level"] == "warning" for a in alerts):
        overall_status = "warning"
    elif any(a["level"] == "elevated" for a in alerts):
        overall_status = "elevated"
    else:
        overall_status = "healthy"

    return {
        "schema_version": "1.0",
        "timestamp_utc": now_utc.isoformat(),
        "timestamp_local": now_local.strftime("%Y-%m-%d %H:%M:%S"),
        "health": {
            "status": overall_status,
            "label": overall_status.capitalize(),
            "score": score,
            "alerts": alerts,
        },
        "system": {
            "hostname": socket.gethostname(),
            "username": _safe_username(),
            "os_name": os_name,
            "os_build": os_build,
            "architecture": platform.machine() or "unknown",
            "python_version": platform.python_version(),
            "boot_time": boot_dt.isoformat(timespec="seconds"),
            "uptime_seconds": int(uptime_secs),
            "uptime_human": fmt_uptime(uptime_secs),
            "process_count": total_processes,
        },
        "cpu": {
            "model": _detect_cpu_model(),
            "percent": cpu_percent,
            "per_core_percent": per_core,
            "physical_cores": physical_cores,
            "logical_cores": logical_cores,
            "frequency": freq_info,
        },
        "memory": {
            "total_bytes": int(vm.total),
            "used_bytes": int(vm.used),
            "available_bytes": int(vm.available),
            "percent": ram_pct,
        },
        "swap": swap_data,
        "disks": disks,
        "disk_io": disk_io,
        "network": {
            "io": net_io,
            "interfaces": interfaces,
        },
        "battery": battery,
        "processes": {
            "top_cpu": top_cpu,
            "top_memory": top_memory,
        },
    }


# ---------------------------------------------------------------------------
# Rich terminal renderer
# ---------------------------------------------------------------------------

def _styled_bar(percent: float, width: int = 20, status_override: str | None = None) -> Text:
    """Create a sleek color-coded Unicode progress bar as Rich Text."""
    st = status_override or metric_status(percent)
    color = status_color(st)
    clamped = max(0.0, min(100.0, percent))
    filled = int(round((clamped / 100.0) * width))
    text = Text()
    text.append("█" * filled, style=color)
    text.append("░" * (width - filled), style=PALETTE["track"])
    return text


def render_terminal(snap: dict[str, Any], console: Console | None = None) -> None:
    """Render a sleek, modern system health dashboard in the terminal."""
    if console is None:
        console = Console(highlight=False)

    sys_info = snap["system"]
    health = snap["health"]
    cpu = snap["cpu"]
    mem = snap["memory"]
    swap = snap["swap"]
    disks = snap["disks"]
    net = snap["network"]
    battery = snap["battery"]
    procs = snap["processes"]

    h_color = status_color(health["status"])

    # --- Header Banner ---
    hdr_grid = Table.grid(expand=True)
    hdr_grid.add_column(ratio=1)
    hdr_grid.add_column(width=2)
    hdr_grid.add_column(justify="right", no_wrap=True)

    title_line = Text()
    title_line.append("◆ ", style=f"bold {PALETTE['accent']}")
    title_line.append("win-health-snapshot", style=f"bold {PALETTE['text']}")
    title_line.append(f"  v{__version__}", style=PALETTE["dim"])

    meta_line = Text()
    meta_line.append(f"{sys_info['hostname']}", style=f"bold {PALETTE['text_soft']}")
    meta_line.append(" · ", style=PALETTE["dim"])
    meta_line.append(f"{sys_info['os_name']} ({sys_info['os_build']})", style=PALETTE["muted"])
    meta_line.append(" · ", style=PALETTE["dim"])
    meta_line.append(f"Up {sys_info['uptime_human']}", style=PALETTE["accent"])
    meta_line.append(" · ", style=PALETTE["dim"])
    meta_line.append(f"Py {sys_info['python_version']}", style=PALETTE["muted"])

    badge = Text()
    badge.append(f"● {health['label'].upper()}  ", style=f"bold {h_color}")
    badge.append(f"{health['score']}/100", style=f"bold {PALETTE['text']}")
    badge_sub = Text(snap["timestamp_local"], style=PALETTE["dim"])

    hdr_grid.add_row(Group(title_line, meta_line), "", Group(badge, badge_sub))
    console.print(
        Panel(
            hdr_grid,
            box=box.ROUNDED,
            border_style=PALETTE["border_strong"],
            padding=(0, 2),
        )
    )

    def _pair_row(left: Panel, right: Panel, wide_threshold: int = 104) -> None:
        """Display two panels side-by-side on wide terminals, or full-width stacked on narrow ones."""
        if console.size.width >= wide_threshold:
            grid = Table.grid(expand=True)
            grid.add_column(ratio=1)
            grid.add_column(width=1)
            grid.add_column(ratio=1)
            grid.add_row(left, "", right)
            console.print(grid)
        else:
            console.print(left)
            console.print(right)

    # --- Row 1: CPU & Memory cards ---
    is_wide = console.size.width >= 104
    card_inner = max(24, (console.size.width // 2) - 6) if is_wide else max(28, console.size.width - 6)
    main_bar_w = max(16, min(72, card_inner))

    cpu_pct = cpu["percent"]
    cpu_st = metric_status(cpu_pct)
    cpu_top = Table.grid(expand=True)
    cpu_top.add_column(ratio=1)
    cpu_top.add_column(justify="right")
    cpu_top.add_row(
        Text(truncate(cpu["model"], max(28, card_inner - 10)), style=PALETTE["muted"]),
        Text(f"{cpu_pct:5.1f}%", style=f"bold {status_color(cpu_st)}"),
    )

    freq = cpu["frequency"]["current_mhz"]
    freq_str = f"{freq / 1000:.2f} GHz" if freq else "N/A"
    cpu_specs = Text()
    cpu_specs.append(f"{cpu['physical_cores']}C / {cpu['logical_cores']}T", style=PALETTE["text_soft"])
    cpu_specs.append("  ·  ", style=PALETTE["dim"])
    cpu_specs.append(f"Clock {freq_str}", style=PALETTE["muted"])
    cpu_specs.append("  ·  ", style=PALETTE["dim"])
    cpu_specs.append(f"{sys_info['process_count']} procs", style=PALETTE["muted"])

    core_line = Text()
    core_line.append("Cores  ", style=PALETTE["dim"])
    for val in cpu["per_core_percent"][:32]:
        idx = int(round((max(0.0, min(100.0, val)) / 100.0) * (len(SPARK_BLOCKS) - 1)))
        core_line.append(SPARK_BLOCKS[idx], style=status_color(metric_status(val)))
    if len(cpu["per_core_percent"]) > 32:
        core_line.append(f" +{len(cpu['per_core_percent']) - 32}", style=PALETTE["dim"])

    cpu_panel = Panel(
        Group(cpu_top, _styled_bar(cpu_pct, width=main_bar_w, status_override=cpu_st), Text(""), cpu_specs, core_line),
        title=f"[bold {PALETTE['accent']}]CPU[/]",
        title_align="left",
        box=box.ROUNDED,
        border_style=PALETTE["border_strong"],
        padding=(0, 1),
    )

    ram_pct = mem["percent"]
    ram_st = metric_status(ram_pct, elevated=80.0, warning=90.0)
    mem_top = Table.grid(expand=True)
    mem_top.add_column(ratio=1)
    mem_top.add_column(justify="right")
    mem_top.add_row(
        Text(f"{fmt_bytes(mem['used_bytes'])} / {fmt_bytes(mem['total_bytes'])}", style=PALETTE["muted"]),
        Text(f"{ram_pct:5.1f}%", style=f"bold {status_color(ram_st)}"),
    )

    mem_avail = Text()
    mem_avail.append("Available  ", style=PALETTE["dim"])
    mem_avail.append(fmt_bytes(mem["available_bytes"]), style=PALETTE["text_soft"])

    if swap.get("unavailable"):
        swap_line = Text("Swap       Unavailable (PDH counters disabled)", style=PALETTE["dim"])
    elif swap["total_bytes"] > 0:
        sw_st = metric_status(swap["percent"], elevated=75.0, warning=90.0)
        swap_line = Text()
        swap_line.append("Swap       ", style=PALETTE["dim"])
        swap_line.append_text(_styled_bar(swap["percent"], width=14, status_override=sw_st))
        swap_line.append(
            f"  {swap['percent']:.1f}% ({fmt_bytes(swap['used_bytes'])}/{fmt_bytes(swap['total_bytes'])})",
            style=PALETTE["muted"],
        )
    else:
        swap_line = Text("Swap       Not configured", style=PALETTE["dim"])

    mem_panel = Panel(
        Group(mem_top, _styled_bar(ram_pct, width=main_bar_w, status_override=ram_st), Text(""), mem_avail, swap_line),
        title=f"[bold {PALETTE['indigo']}]MEMORY[/]",
        title_align="left",
        box=box.ROUNDED,
        border_style=PALETTE["border_strong"],
        padding=(0, 1),
    )

    _pair_row(cpu_panel, mem_panel)

    # --- Row 2: Storage & Network/Power ---
    disk_table = Table(box=None, expand=True, show_header=True, header_style=f"bold {PALETTE['dim']}", pad_edge=False)
    disk_table.add_column("Drive", no_wrap=True)
    disk_table.add_column("Usage", no_wrap=True)
    disk_table.add_column("Used / Total", justify="right", no_wrap=True)
    disk_table.add_column("Free", justify="right", no_wrap=True)

    if disks:
        for d in disks:
            dst = metric_status(d["percent"], elevated=85.0, warning=92.0)
            bar_cell = Text()
            bar_cell.append_text(_styled_bar(d["percent"], width=10, status_override=dst))
            bar_cell.append(f" {d['percent']:4.1f}%", style=f"bold {status_color(dst)}")
            disk_table.add_row(
                Text(f"{d['mountpoint']} ", style=f"bold {PALETTE['text_soft']}")
                + Text(d["fstype"], style=PALETTE["dim"]),
                bar_cell,
                Text(f"{fmt_bytes(d['used_bytes'])} / {fmt_bytes(d['total_bytes'])}", style=PALETTE["muted"]),
                Text(fmt_bytes(d["free_bytes"]), style=PALETTE["text_soft"]),
            )
    else:
        disk_table.add_row("—", Text("No accessible drives", style=PALETTE["dim"]), "—", "—")

    dio = snap["disk_io"]
    disk_group: list[Any] = [disk_table]
    if dio:
        io_line = Text()
        io_line.append("\nI/O  ", style=PALETTE["dim"])
        io_line.append(f"Read {fmt_bytes(dio['read_bytes'])}", style=PALETTE["muted"])
        io_line.append("  ·  ", style=PALETTE["dim"])
        io_line.append(f"Write {fmt_bytes(dio['write_bytes'])}", style=PALETTE["muted"])
        disk_group.append(io_line)

    # Balance panel heights in both directions when rendered side-by-side.
    net_est_lines = (2 if net["io"] else 1) + (1 + min(4, len(net["interfaces"])) if net["interfaces"] else 0) + 2
    disk_est_lines = 1 + max(1, len(disks)) + (2 if dio else 0)
    if console.size.width >= 124 and disk_est_lines < net_est_lines:
        disk_group.extend(Text("") for _ in range(net_est_lines - disk_est_lines))

    storage_panel = Panel(
        Group(*disk_group),
        title=f"[bold {PALETTE['healthy']}]STORAGE[/]",
        title_align="left",
        box=box.ROUNDED,
        border_style=PALETTE["border_strong"],
        padding=(0, 1),
    )

    net_group: list[Any] = []
    nio = net["io"]
    if nio:
        io_stats = Text()
        io_stats.append("↑ Sent  ", style=PALETTE["accent"])
        io_stats.append(fmt_bytes(nio["bytes_sent"]), style=f"bold {PALETTE['text_soft']}")
        io_stats.append("    ↓ Recv  ", style=PALETTE["indigo"])
        io_stats.append(fmt_bytes(nio["bytes_recv"]), style=f"bold {PALETTE['text_soft']}")
        net_group.append(io_stats)

        errs = nio["errin"] + nio["errout"] + nio["dropin"] + nio["dropout"]
        err_line = Text()
        err_line.append("Errors / Drops  ", style=PALETTE["dim"])
        err_line.append(str(errs), style=PALETTE["healthy"] if errs == 0 else PALETTE["elevated"])
        net_group.append(err_line)
    else:
        net_group.append(Text("Network I/O counters unavailable", style=PALETTE["dim"]))

    if net["interfaces"]:
        iface_table = Table(box=None, expand=True, show_header=False, pad_edge=False, padding=(0, 1))
        iface_table.add_column("Interface", style=PALETTE["text_soft"])
        iface_table.add_column("IPv4", justify="right", style=PALETTE["muted"])
        iface_table.add_column("Link", justify="right", style=PALETTE["dim"])
        for iface in net["interfaces"][:4]:
            iface_table.add_row(truncate(iface["name"], 20), iface["ipv4"], fmt_link_speed(iface["speed_mbps"]))
        net_group.append(Text(""))
        net_group.append(iface_table)

    bat_line = Text()
    if battery:
        b_st = "healthy" if battery["power_plugged"] else metric_status(100.0 - battery["percent"], elevated=75.0, warning=85.0)
        bat_line.append("\nPower  ", style=PALETTE["dim"])
        bat_line.append_text(_styled_bar(battery["percent"], width=10, status_override=b_st))
        state_lbl = "Plugged in" if battery["power_plugged"] else battery["time_label"]
        bat_line.append(f" {battery['percent']:.0f}% · {state_lbl}", style=PALETTE["muted"])
    else:
        bat_line.append("\nPower  AC / Desktop (no battery)", style=PALETTE["dim"])
    net_group.append(bat_line)

    if console.size.width >= 124 and net_est_lines < disk_est_lines:
        net_group.extend(Text("") for _ in range(disk_est_lines - net_est_lines))

    network_panel = Panel(
        Group(*net_group),
        title=f"[bold {PALETTE['accent']}]NETWORK & POWER[/]",
        title_align="left",
        box=box.ROUNDED,
        border_style=PALETTE["border_strong"],
        padding=(0, 1),
    )

    _pair_row(storage_panel, network_panel, wide_threshold=124)

    # --- Row 3: Top Processes ---
    def _build_proc_table(rows: list[dict[str, Any]], mode: str) -> Table:
        tbl = Table(box=None, expand=True, show_header=True, header_style=f"bold {PALETTE['dim']}", pad_edge=False)
        tbl.add_column("PID", style=PALETTE["dim"], justify="right", width=6, no_wrap=True)
        tbl.add_column("Process", ratio=1)
        if mode == "cpu":
            tbl.add_column("CPU %", justify="right", width=7, no_wrap=True)
            tbl.add_column("Mem", justify="right", width=9, no_wrap=True)
        else:
            tbl.add_column("Mem", justify="right", width=9, no_wrap=True)
            tbl.add_column("Mem %", justify="right", width=7, no_wrap=True)
        for idx, p in enumerate(rows):
            name_style = f"bold {PALETTE['text']}" if idx == 0 else PALETTE["text_soft"]
            if mode == "cpu":
                val_color = status_color(metric_status(p["cpu_percent"], elevated=40.0, warning=75.0))
                tbl.add_row(
                    str(p["pid"]),
                    Text(truncate(p["name"], 24), style=name_style),
                    Text(f"{p['cpu_percent']:5.1f}%", style=val_color),
                    Text(fmt_bytes(p["memory_rss_bytes"]), style=PALETTE["muted"]),
                )
            else:
                tbl.add_row(
                    str(p["pid"]),
                    Text(truncate(p["name"], 24), style=name_style),
                    Text(fmt_bytes(p["memory_rss_bytes"]), style=PALETTE["indigo"] if idx == 0 else PALETTE["text_soft"]),
                    Text(f"{p['memory_percent']:5.1f}%", style=PALETTE["muted"]),
                )
        return tbl

    cpu_proc_panel = Panel(
        _build_proc_table(procs["top_cpu"], "cpu"),
        title=f"[bold {PALETTE['text_soft']}]TOP CPU PROCESSES[/]",
        title_align="left",
        box=box.ROUNDED,
        border_style=PALETTE["border"],
        padding=(0, 1),
    )
    mem_proc_panel = Panel(
        _build_proc_table(procs["top_memory"], "mem"),
        title=f"[bold {PALETTE['text_soft']}]TOP MEMORY PROCESSES[/]",
        title_align="left",
        box=box.ROUNDED,
        border_style=PALETTE["border"],
        padding=(0, 1),
    )
    _pair_row(cpu_proc_panel, mem_proc_panel)

    # --- Alerts & Footer ---
    if health["alerts"]:
        alert_lines = []
        for alert in health["alerts"]:
            col = status_color(alert["level"])
            icon = "▲" if alert["level"] == "warning" else "●"
            alert_lines.append(Text(f"{icon}  {alert['message']}", style=col))
        console.print(
            Panel(
                Group(*alert_lines),
                title="[bold]HEALTH NOTES[/]",
                title_align="left",
                box=box.ROUNDED,
                border_style=h_color,
                padding=(0, 1),
            )
        )
    else:
        note = Text()
        note.append("✓ ", style=f"bold {PALETTE['healthy']}")
        note.append("All monitored thresholds within healthy range.", style=PALETTE["muted"])
        if console.size.width >= 96:
            note.append("    Flags: ", style=PALETTE["dim"])
        else:
            note.append("\n  Flags: ", style=PALETTE["dim"])
        note.append("--json  --md -o report.md  --gui", style=PALETTE["text_soft"])
        console.print(note)


# ---------------------------------------------------------------------------
# Markdown & JSON formatters
# ---------------------------------------------------------------------------

def render_markdown(snap: dict[str, Any]) -> str:
    """Render a clean GitHub-Flavored Markdown health report."""
    s = snap["system"]
    h = snap["health"]
    cpu = snap["cpu"]
    mem = snap["memory"]
    swap = snap["swap"]
    disks = snap["disks"]
    dio = snap["disk_io"]
    net = snap["network"]
    battery = snap["battery"]
    procs = snap["processes"]

    status_badge = {"healthy": "HEALTHY", "elevated": "ELEVATED", "warning": "WARNING"}.get(
        h["status"], h["label"].upper()
    )
    freq_mhz = cpu["frequency"]["current_mhz"]
    freq_str = f"{freq_mhz / 1000:.2f} GHz" if freq_mhz else "N/A"

    lines: list[str] = [
        f"# Windows Health Snapshot — `{s['hostname']}`",
        "",
        f"> **Status:** `{status_badge}` · **Score:** `{h['score']}/100` · **Captured:** `{snap['timestamp_local']}`",
        "",
    ]

    if h["alerts"]:
        lines.append("### Health Alerts")
        lines.append("")
        for alert in h["alerts"]:
            lines.append(f"- **{alert['level'].upper()}**: {alert['message']}")
        lines.append("")

    lines += [
        "## System",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Hostname | `{md_escape(s['hostname'])}` |",
        f"| User | `{md_escape(s['username'])}` |",
        f"| OS | {md_escape(s['os_name'])} ({md_escape(s['os_build'])}) |",
        f"| Architecture | `{md_escape(s['architecture'])}` |",
        f"| Uptime | {md_escape(s['uptime_human'])} (boot `{md_escape(s['boot_time'])}`) |",
        f"| Processes | {s['process_count']} |",
        f"| Python | `{md_escape(s['python_version'])}` |",
        "",
        "## CPU & Memory",
        "",
        "| Metric | Usage | Details |",
        "| --- | --- | --- |",
        f"| **CPU** | `{unicode_bar(cpu['percent'], 12)}` **{cpu['percent']:.1f}%** | {md_escape(cpu['model'])} · {cpu['physical_cores']}C/{cpu['logical_cores']}T · {freq_str} |",
        f"| **Memory** | `{unicode_bar(mem['percent'], 12)}` **{mem['percent']:.1f}%** | {fmt_bytes(mem['used_bytes'])} / {fmt_bytes(mem['total_bytes'])} ({fmt_bytes(mem['available_bytes'])} free) |",
    ]

    if swap.get("unavailable"):
        lines.append("| **Swap** | — | Unavailable (PDH counters disabled) |")
    elif swap["total_bytes"] > 0:
        lines.append(
            f"| **Swap** | `{unicode_bar(swap['percent'], 12)}` **{swap['percent']:.1f}%** | {fmt_bytes(swap['used_bytes'])} / {fmt_bytes(swap['total_bytes'])} |"
        )
    else:
        lines.append("| **Swap** | — | Not configured |")

    lines += ["", "## Storage", ""]
    if disks:
        lines += [
            "| Drive | FS | Usage | Used | Free | Total |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        for d in disks:
            lines.append(
                f"| `{md_escape(d['mountpoint'])}` | {md_escape(d['fstype'])} | `{unicode_bar(d['percent'], 10)}` {d['percent']:.1f}% | {fmt_bytes(d['used_bytes'])} | {fmt_bytes(d['free_bytes'])} | {fmt_bytes(d['total_bytes'])} |"
            )
    else:
        lines.append("_No accessible drives found._")

    if dio:
        lines += [
            "",
            f"Cumulative Disk I/O: **{fmt_bytes(dio['read_bytes'])}** read · **{fmt_bytes(dio['write_bytes'])}** written.",
        ]

    lines += ["", "## Network & Power", ""]
    nio = net["io"]
    if nio:
        errs = nio["errin"] + nio["errout"] + nio["dropin"] + nio["dropout"]
        lines.append(
            f"- **Totals:** {fmt_bytes(nio['bytes_sent'])} sent · {fmt_bytes(nio['bytes_recv'])} received · {errs} errors/drops"
        )
    if battery:
        state_lbl = "Plugged in" if battery["power_plugged"] else battery["time_label"]
        lines.append(f"- **Battery:** {battery['percent']:.0f}% ({state_lbl})")
    else:
        lines.append("- **Power:** AC / Desktop (no battery)")

    if net["interfaces"]:
        lines += [
            "",
            "| Interface | IPv4 | Link Speed |",
            "| --- | --- | --- |",
        ]
        for iface in net["interfaces"]:
            raw_spd = iface["speed_mbps"]
            speed = f"{raw_spd} Mbps" if 0 < raw_spd < 4294 else "—"
            lines.append(f"| {md_escape(iface['name'])} | `{md_escape(iface['ipv4'])}` | {speed} |")

    lines += [
        "",
        "## Top Processes (CPU)",
        "",
        "| PID | Name | CPU % | Memory |",
        "| --- | --- | ---: | ---: |",
    ]
    for p in procs["top_cpu"]:
        lines.append(
            f"| {p['pid']} | `{md_escape(p['name'])}` | {p['cpu_percent']:.1f}% | {fmt_bytes(p['memory_rss_bytes'])} |"
        )

    lines += [
        "",
        "## Top Processes (Memory)",
        "",
        "| PID | Name | Memory | Memory % |",
        "| --- | --- | ---: | ---: |",
    ]
    for p in procs["top_memory"]:
        lines.append(
            f"| {p['pid']} | `{md_escape(p['name'])}` | {fmt_bytes(p['memory_rss_bytes'])} | {p['memory_percent']:.1f}% |"
        )

    lines += ["", f"_Generated by `win-health-snapshot` v{__version__}._", ""]
    return "\n".join(lines)


def render_json(snap: dict[str, Any]) -> str:
    """Serialize snapshot to pretty UTF-8 JSON."""
    return json.dumps(snap, indent=2, ensure_ascii=False) + "\n"


def _write_output(content: str, output_path: Path) -> None:
    """Write UTF-8 report content, creating parent directories if needed."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(content, encoding="utf-8")


# ---------------------------------------------------------------------------
# Modern dark-mode Tkinter GUI (--gui)
# ---------------------------------------------------------------------------

def _enable_windows_dpi_and_dark_titlebar(hwnd: int | None = None) -> None:
    """Enable high-DPI rendering and Windows 10/11 dark title bar safely."""
    if platform.system() != "Windows":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    if hwnd:
        try:
            get_parent = ctypes.windll.user32.GetParent
            target = get_parent(hwnd) or hwnd
            value = ctypes.c_int(1)
            # DWMWA_USE_IMMERSIVE_DARK_MODE (20 on Win11/20H1+, 19 on older Win10)
            for attr in (20, 19):
                res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    target, attr, ctypes.byref(value), ctypes.sizeof(value)
                )
                if res == 0:
                    break
        except Exception:
            pass


def launch_gui(top_n: int = 5, interval: float = 0.4, refresh_sec: float = 2.0) -> int:
    """Launch the sleek modern dark-mode desktop dashboard using built-in tkinter."""
    try:
        import tkinter as tk
        from tkinter import filedialog, font as tkfont
    except ImportError as exc:
        print(f"Error: tkinter is not available in this Python installation ({exc}).", file=sys.stderr)
        return 1

    clamped_refresh = max(1.0, min(60.0, float(refresh_sec)))
    refresh_label = fmt_refresh_label(clamped_refresh)

    _enable_windows_dpi_and_dark_titlebar()

    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"Error: unable to open GUI display ({exc}).", file=sys.stderr)
        return 1

    class PillButton(tk.Canvas):
        """Flat rounded pill button with hover states."""

        def __init__(
            self,
            parent: Any,
            text: str,
            command: Any,
            *,
            bg_fill: str = PALETTE["track"],
            hover_fill: str = "#2a3950",
            fg: str = PALETTE["text"],
            border: str = PALETTE["border_strong"],
            width: int = 98,
            height: int = 32,
            font_tuple: tuple[Any, ...] = ("Segoe UI", 9, "bold"),
        ) -> None:
            super().__init__(
                parent,
                width=width,
                height=height,
                bg=PALETTE["bg"],
                highlightthickness=0,
                bd=0,
                cursor="hand2",
            )
            self._text = text
            self._command = command
            self._bg_fill = bg_fill
            self._hover_fill = hover_fill
            self._fg = fg
            self._border = border
            self._hovered = False
            self._font = font_tuple
            fobj = tkfont.Font(font=font_tuple)
            self._btn_w = max(width, fobj.measure(text) + 28)
            self._btn_h = max(height, fobj.metrics("linespace") + 14)
            self.configure(width=self._btn_w, height=self._btn_h)
            self._draw()
            self.bind("<Enter>", lambda _e: self._set_hover(True))
            self.bind("<Leave>", lambda _e: self._set_hover(False))
            self.bind("<Button-1>", self._on_click)

        def configure_style(
            self,
            *,
            text: str | None = None,
            bg_fill: str | None = None,
            hover_fill: str | None = None,
            fg: str | None = None,
            border: str | None = None,
        ) -> None:
            if text is not None:
                self._text = text
                fobj = tkfont.Font(font=self._font)
                needed_w = fobj.measure(text) + 28
                if needed_w > self._btn_w:
                    self._btn_w = needed_w
                    self.configure(width=self._btn_w)
            if bg_fill is not None:
                self._bg_fill = bg_fill
            if hover_fill is not None:
                self._hover_fill = hover_fill
            if fg is not None:
                self._fg = fg
            if border is not None:
                self._border = border
            self._draw()

        def _set_hover(self, state: bool) -> None:
            self._hovered = state
            self._draw()

        def _on_click(self, _event: Any) -> None:
            if self._command:
                self._command()

        def _draw(self) -> None:
            self.delete("all")
            fill = self._hover_fill if self._hovered else self._bg_fill
            r = self._btn_h // 2
            _round_rect(self, 1, 1, self._btn_w - 1, self._btn_h - 1, r, fill=fill, outline=self._border, width=1)
            self.create_text(
                self._btn_w / 2,
                self._btn_h / 2,
                text=self._text,
                fill=self._fg,
                font=self._font,
            )

    def _round_rect(
        canvas: tk.Canvas,
        x1: float,
        y1: float,
        x2: float,
        y2: float,
        r: float,
        **kwargs: Any,
    ) -> int:
        r = max(0.0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
        pts = [
            x1 + r, y1,
            x2 - r, y1,
            x2, y1,
            x2, y1 + r,
            x2, y2 - r,
            x2, y2,
            x2 - r, y2,
            x1 + r, y2,
            x1, y2,
            x1, y2 - r,
            x1, y1 + r,
            x1, y1,
        ]
        return canvas.create_polygon(pts, smooth=True, splinesteps=32, **kwargs)

    class HealthDashboardApp:
        """Sleek rounded-card system health dashboard rendered on Tkinter Canvas."""

        def __init__(self, window: tk.Tk) -> None:
            self.root = window
            self.root.title(f"win-health-snapshot  ·  v{__version__}")
            self.root.configure(bg=PALETTE["bg"])
            self.root.geometry("1120x770")
            self.root.minsize(920, 660)

            families = set(tkfont.families())
            self.ui_font = "Segoe UI" if "Segoe UI" in families else "TkDefaultFont"
            if "Cascadia Mono" in families:
                self.mono_font = "Cascadia Mono"
            elif "Cascadia Code" in families:
                self.mono_font = "Cascadia Code"
            elif "Consolas" in families:
                self.mono_font = "Consolas"
            else:
                self.mono_font = "TkFixedFont"

            self.top_n = max(1, min(50, int(top_n)))
            self.interval = max(0.0, min(5.0, float(interval)))
            self.refresh_sec = clamped_refresh
            self.refresh_ms = int(round(self.refresh_sec * 1000))
            self.auto_refresh = True
            self.snapshot: dict[str, Any] | None = None
            self.cpu_history: list[float] = []
            self.prev_net: tuple[float, int, int] | None = None
            self.net_rates: tuple[float, float] = (0.0, 0.0)
            self._busy = False
            self._closing = False
            self._refresh_job: str | None = None
            self._poll_job: str | None = None
            self._toast_text = ""
            self._toast_job: str | None = None
            self._queue: queue.Queue[dict[str, Any] | Exception] = queue.Queue()

            # Build layout
            self._build_header()
            self.canvas = tk.Canvas(
                self.root,
                bg=PALETTE["bg"],
                highlightthickness=0,
                bd=0,
            )
            self.canvas.pack(fill="both", expand=True, padx=18, pady=(0, 14))
            self.canvas.bind("<Configure>", lambda _e: self.redraw())

            self.root.protocol("WM_DELETE_WINDOW", self._on_close)
            self.root.update_idletasks()
            _enable_windows_dpi_and_dark_titlebar(self.root.winfo_id())

            # Start initial collection + queue poll
            self.redraw()
            self.request_snapshot()
            self._poll_job = self.root.after(100, self._poll_queue)

        def _build_header(self) -> None:
            bar = tk.Frame(self.root, bg=PALETTE["bg"], height=64)
            bar.pack(fill="x", padx=22, pady=(14, 10))

            left = tk.Frame(bar, bg=PALETTE["bg"])
            left.pack(side="left", fill="y")

            title_row = tk.Frame(left, bg=PALETTE["bg"])
            title_row.pack(anchor="w")
            tk.Label(
                title_row,
                text="◆",
                bg=PALETTE["bg"],
                fg=PALETTE["accent"],
                font=(self.ui_font, 14, "bold"),
            ).pack(side="left", padx=(0, 6))
            tk.Label(
                title_row,
                text="win-health-snapshot",
                bg=PALETTE["bg"],
                fg=PALETTE["text"],
                font=(self.ui_font, 14, "bold"),
            ).pack(side="left")
            tk.Label(
                title_row,
                text=f"v{__version__}",
                bg=PALETTE["bg"],
                fg=PALETTE["dim"],
                font=(self.ui_font, 9),
            ).pack(side="left", padx=(8, 0), pady=(3, 0))

            self.subtitle_lbl = tk.Label(
                left,
                text="Gathering system metrics…",
                bg=PALETTE["bg"],
                fg=PALETTE["muted"],
                font=(self.ui_font, 9),
            )
            self.subtitle_lbl.pack(anchor="w", pady=(2, 0))

            right = tk.Frame(bar, bg=PALETTE["bg"])
            right.pack(side="right", fill="y", pady=6)

            self.btn_refresh = PillButton(
                right,
                "↻ Refresh",
                self.request_snapshot,
                bg_fill=PALETTE["card_alt"],
                hover_fill="#22334d",
                border=PALETTE["border_strong"],
                width=92,
                font_tuple=(self.ui_font, 9, "bold"),
            )
            self.btn_refresh.pack(side="left", padx=(0, 8))

            self.btn_auto = PillButton(
                right,
                f"● Live {refresh_label}",
                self._toggle_auto,
                bg_fill=PALETTE["healthy_bg"],
                hover_fill="#065f46",
                fg=PALETTE["healthy"],
                border=PALETTE["healthy"],
                width=92,
                font_tuple=(self.ui_font, 9, "bold"),
            )
            self.btn_auto.pack(side="left", padx=(0, 8))

            self.btn_md = PillButton(
                right,
                "Export MD",
                self._export_md,
                width=90,
                font_tuple=(self.ui_font, 9, "bold"),
            )
            self.btn_md.pack(side="left", padx=(0, 8))

            self.btn_json = PillButton(
                right,
                "Export JSON",
                self._export_json,
                width=98,
                font_tuple=(self.ui_font, 9, "bold"),
            )
            self.btn_json.pack(side="left", padx=(0, 8))

            self.btn_copy = PillButton(
                right,
                "Copy",
                self._copy_summary,
                width=68,
                font_tuple=(self.ui_font, 9, "bold"),
            )
            self.btn_copy.pack(side="left")

        def _show_toast(self, message: str) -> None:
            self._toast_text = message
            self.redraw()
            if self._toast_job:
                self.root.after_cancel(self._toast_job)
            self._toast_job = self.root.after(2600, self._clear_toast)

        def _clear_toast(self) -> None:
            self._toast_text = ""
            self._toast_job = None
            self.redraw()

        def _toggle_auto(self) -> None:
            self.auto_refresh = not self.auto_refresh
            if self.auto_refresh:
                self.btn_auto.configure_style(
                    text=f"● Live {refresh_label}",
                    bg_fill=PALETTE["healthy_bg"],
                    hover_fill="#065f46",
                    fg=PALETTE["healthy"],
                    border=PALETTE["healthy"],
                )
                self._schedule_next()
            else:
                self.btn_auto.configure_style(
                    text="❚❚ Paused",
                    bg_fill=PALETTE["track"],
                    hover_fill="#2a3950",
                    fg=PALETTE["muted"],
                    border=PALETTE["border_strong"],
                )
                if self._refresh_job:
                    self.root.after_cancel(self._refresh_job)
                    self._refresh_job = None

        def _schedule_next(self) -> None:
            if self._closing or not self.auto_refresh:
                return
            if self._refresh_job:
                self.root.after_cancel(self._refresh_job)
            self._refresh_job = self.root.after(self.refresh_ms, self.request_snapshot)

        def request_snapshot(self) -> None:
            if self._busy or self._closing:
                return
            self._busy = True
            self.btn_refresh.configure_style(text="Scanning…", fg=PALETTE["accent"])

            def _worker() -> None:
                try:
                    data = collect_snapshot(top_n=self.top_n, interval=self.interval)
                    self._queue.put(data)
                except Exception as exc:
                    self._queue.put(exc)

            threading.Thread(target=_worker, daemon=True).start()

        def _poll_queue(self) -> None:
            if self._closing:
                return
            try:
                item = self._queue.get_nowait()
                self._busy = False
                self.btn_refresh.configure_style(text="↻ Refresh", fg=PALETTE["text"])
                if isinstance(item, Exception):
                    self._show_toast(f"Scan error: {item}")
                else:
                    self._apply_snapshot(item)
                self._schedule_next()
            except queue.Empty:
                pass
            self._poll_job = self.root.after(100, self._poll_queue)

        def _apply_snapshot(self, snap: dict[str, Any]) -> None:
            now_mono = time.monotonic()
            nio = snap["network"]["io"]
            if nio:
                sent = nio["bytes_sent"]
                recv = nio["bytes_recv"]
                if self.prev_net is not None:
                    prev_t, prev_s, prev_r = self.prev_net
                    dt = max(0.1, now_mono - prev_t)
                    self.net_rates = (max(0.0, (sent - prev_s) / dt), max(0.0, (recv - prev_r) / dt))
                self.prev_net = (now_mono, sent, recv)

            self.snapshot = snap
            self.cpu_history.append(snap["cpu"]["percent"])
            if len(self.cpu_history) > 36:
                self.cpu_history = self.cpu_history[-36:]

            s = snap["system"]
            self.subtitle_lbl.configure(
                text=f"{s['hostname']}  ·  {s['os_name']} ({s['os_build']})  ·  Uptime {s['uptime_human']}  ·  {s['process_count']} processes"
            )
            self.redraw()

        def _export_md(self) -> None:
            if not self.snapshot:
                return
            path = filedialog.asksaveasfilename(
                parent=self.root,
                title="Save Markdown Health Report",
                defaultextension=".md",
                initialfile="report.md",
                filetypes=[("Markdown files", "*.md"), ("All files", "*.*")],
            )
            if path:
                try:
                    _write_output(render_markdown(self.snapshot), Path(path))
                    self._show_toast(f"Saved Markdown → {Path(path).name}")
                except OSError as exc:
                    self._show_toast(f"Save failed: {exc.strerror or exc}")

        def _export_json(self) -> None:
            if not self.snapshot:
                return
            path = filedialog.asksaveasfilename(
                parent=self.root,
                title="Save JSON Health Snapshot",
                defaultextension=".json",
                initialfile="snapshot.json",
                filetypes=[("JSON files", "*.json"), ("All files", "*.*")],
            )
            if path:
                try:
                    _write_output(render_json(self.snapshot), Path(path))
                    self._show_toast(f"Saved JSON → {Path(path).name}")
                except OSError as exc:
                    self._show_toast(f"Save failed: {exc.strerror or exc}")

        def _copy_summary(self) -> None:
            if not self.snapshot:
                return
            s = self.snapshot["system"]
            h = self.snapshot["health"]
            cpu = self.snapshot["cpu"]
            mem = self.snapshot["memory"]
            text = (
                f"{s['hostname']} ({s['os_name']}) | Health {h['label']} {h['score']}/100 | "
                f"CPU {cpu['percent']:.1f}% | RAM {mem['percent']:.1f}% "
                f"({fmt_bytes(mem['used_bytes'])}/{fmt_bytes(mem['total_bytes'])}) | "
                f"Uptime {s['uptime_human']}"
            )
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self._show_toast("Copied summary to clipboard")

        def _on_close(self) -> None:
            self._closing = True
            for job in (self._refresh_job, self._toast_job, self._poll_job):
                if job:
                    self.root.after_cancel(job)
            self.root.destroy()

        # --- Canvas Drawing Primitives ---

        def _draw_card(self, x: float, y: float, w: float, h: float, title: str, accent: str) -> tuple[float, float, float, float]:
            c = self.canvas
            _round_rect(c, x, y, x + w, y + h, 14, fill=PALETTE["card"], outline=PALETTE["border"], width=1)
            # Subtle top accent dot + crisp uppercase card title
            c.create_oval(x + 18, y + 18, x + 25, y + 25, fill=accent, outline="")
            c.create_text(
                x + 33,
                y + 21.5,
                text=title,
                anchor="w",
                fill=PALETTE["muted"],
                font=(self.ui_font, 8, "bold"),
            )
            return (x + 18, y + 40, w - 36, h - 54)

        def _draw_arc_gauge(self, cx: float, cy: float, radius: float, percent: float, color: str, subtitle: str) -> None:
            c = self.canvas
            bbox = (cx - radius, cy - radius, cx + radius, cy + radius)
            c.create_arc(*bbox, start=225, extent=-270, style="arc", width=11, outline=PALETTE["track"])
            clamped = max(0.0, min(100.0, percent))
            if clamped > 0.5:
                c.create_arc(*bbox, start=225, extent=-(270.0 * clamped / 100.0), style="arc", width=11, outline=color)
            c.create_text(cx, cy - 4, text=f"{clamped:.0f}%", fill=PALETTE["text"], font=(self.ui_font, 18, "bold"))
            c.create_text(cx, cy + 17, text=subtitle, fill=PALETTE["dim"], font=(self.ui_font, 8, "bold"))

        def _draw_progress_bar(self, x: float, y: float, w: float, h: float, percent: float, color: str) -> None:
            c = self.canvas
            r = h / 2.0
            _round_rect(c, x, y, x + w, y + h, r, fill=PALETTE["track"], outline="")
            fill_w = max(0.0, min(w, w * (max(0.0, min(100.0, percent)) / 100.0)))
            if fill_w >= h:
                _round_rect(c, x, y, x + fill_w, y + h, r, fill=color, outline="")
            elif fill_w > 1:
                c.create_oval(x, y, x + h, y + h, fill=color, outline="")

        def _draw_sparkline(self, x: float, y: float, w: float, h: float, values: list[float], color: str) -> None:
            c = self.canvas
            _round_rect(c, x, y, x + w, y + h, 8, fill=PALETTE["bg"], outline=PALETTE["border"], width=1)
            for frac in (0.25, 0.5, 0.75):
                gy = y + h * frac
                c.create_line(x + 8, gy, x + w - 8, gy, fill="#162032", dash=(2, 4))
            if len(values) == 1:
                val = max(0.0, min(100.0, values[0]))
                py = y + h - 8 - ((h - 16) * val / 100.0)
                c.create_oval(x + w / 2 - 3, py - 3, x + w / 2 + 3, py + 3, fill=color, outline="")
                return
            if not values:
                c.create_text(x + w / 2, y + h / 2, text="Waiting for samples…", fill=PALETTE["dim"], font=(self.ui_font, 8))
                return
            pts: list[float] = []
            step = (w - 16) / max(1, len(values) - 1)
            for idx, val in enumerate(values):
                px = x + 8 + idx * step
                py = y + h - 8 - ((h - 16) * max(0.0, min(100.0, val)) / 100.0)
                pts.extend([px, py])
            poly_pts = [x + 8, y + h - 4] + pts + [pts[-2], y + h - 4]
            c.create_polygon(poly_pts, fill="#10253a", outline="")
            c.create_line(*pts, fill=color, width=2, smooth=False)
            c.create_oval(pts[-2] - 3.5, pts[-1] - 3.5, pts[-2] + 3.5, pts[-1] + 3.5, fill=color, outline=PALETTE["bg"], width=1.5)

        # --- Main Render ---

        def redraw(self) -> None:
            c = self.canvas
            c.delete("all")
            width = max(720, c.winfo_width())
            height = max(560, c.winfo_height())

            gap = 14
            pad = 4
            usable_w = width - pad * 2
            col_w = (usable_w - gap) / 2.0

            if self.snapshot is None:
                _round_rect(c, pad, pad, pad + usable_w, height - pad, 14, fill=PALETTE["card"], outline=PALETTE["border"], width=1)
                c.create_text(width / 2, height / 2 - 8, text="Scanning Windows system health…", fill=PALETTE["text"], font=(self.ui_font, 13, "bold"))
                c.create_text(width / 2, height / 2 + 18, text="Sampling CPU cores, memory, drives, network & top processes", fill=PALETTE["muted"], font=(self.ui_font, 9))
                return

            snap = self.snapshot
            h_info = snap["health"]
            cpu = snap["cpu"]
            mem = snap["memory"]
            swap = snap["swap"]
            disks = snap["disks"]
            dio = snap["disk_io"]
            net = snap["network"]
            battery = snap["battery"]
            procs = snap["processes"]

            # Row heights adapt cleanly to window size
            footer_h = 34
            body_h = height - pad * 2 - footer_h - gap * 2
            row1_h = max(210.0, body_h * 0.35)
            row2_h = max(172.0, body_h * 0.30)
            row3_h = max(168.0, body_h - row1_h - row2_h)

            y1 = pad
            y2 = y1 + row1_h + gap
            y3 = y2 + row2_h + gap
            yf = y3 + row3_h + 10

            # --- Card 1: CPU ---
            ix, iy, iw, ih = self._draw_card(pad, y1, col_w, row1_h, "PROCESSOR", PALETTE["accent"])
            cpu_st = metric_status(cpu["percent"])
            cpu_col = status_color(cpu_st)
            gauge_r = min(56.0, ih * 0.40)
            self._draw_arc_gauge(ix + gauge_r + 6, iy + ih * 0.50, gauge_r, cpu["percent"], cpu_col, "CPU")

            rx = ix + gauge_r * 2 + 28
            rw = max(120.0, iw - (rx - ix))
            c.create_text(rx, iy + 8, text=truncate(cpu["model"], 40), anchor="nw", fill=PALETTE["text"], font=(self.ui_font, 10, "bold"))
            freq_mhz = cpu["frequency"]["current_mhz"]
            freq_lbl = f"{freq_mhz / 1000:.2f} GHz" if freq_mhz else "N/A"
            c.create_text(
                rx,
                iy + 29,
                text=f"{cpu['physical_cores']} Cores / {cpu['logical_cores']} Threads  ·  {freq_lbl}",
                anchor="nw",
                fill=PALETTE["muted"],
                font=(self.ui_font, 9),
            )
            spark_h = max(46.0, ih - 84)
            self._draw_sparkline(rx, iy + 52, rw, spark_h, self.cpu_history, cpu_col)

            # Per-core mini bar strip along bottom of right section
            cores = cpu["per_core_percent"][:24]
            if cores:
                bar_y = iy + 52 + spark_h + 8
                bar_h_max = max(14.0, ih - (bar_y - iy) - 2)
                cgap = 3
                bw = max(3.0, (rw - cgap * (len(cores) - 1)) / len(cores))
                for idx, val in enumerate(cores):
                    bx = rx + idx * (bw + cgap)
                    c.create_rectangle(bx, bar_y, bx + bw, bar_y + bar_h_max, fill=PALETTE["track"], outline="")
                    fh = max(2.0, bar_h_max * max(0.0, min(100.0, val)) / 100.0)
                    c.create_rectangle(bx, bar_y + bar_h_max - fh, bx + bw, bar_y + bar_h_max, fill=status_color(metric_status(val)), outline="")

            # --- Card 2: Memory & Swap ---
            ix, iy, iw, ih = self._draw_card(pad + col_w + gap, y1, col_w, row1_h, "MEMORY & SWAP", PALETTE["indigo"])
            ram_st = metric_status(mem["percent"], elevated=80.0, warning=90.0)
            ram_col = status_color(ram_st)
            self._draw_arc_gauge(ix + gauge_r + 6, iy + ih * 0.50, gauge_r, mem["percent"], ram_col, "RAM")

            rx = ix + gauge_r * 2 + 28
            rw = max(120.0, iw - (rx - ix))
            c.create_text(
                rx,
                iy + 10,
                text=f"{fmt_bytes(mem['used_bytes'])}  used of  {fmt_bytes(mem['total_bytes'])}",
                anchor="nw",
                fill=PALETTE["text"],
                font=(self.ui_font, 10, "bold"),
            )
            c.create_text(
                rx,
                iy + 33,
                text=f"Available: {fmt_bytes(mem['available_bytes'])}",
                anchor="nw",
                fill=PALETTE["muted"],
                font=(self.ui_font, 9),
            )
            self._draw_progress_bar(rx, iy + 54, rw, 10, mem["percent"], ram_col)

            # Swap section
            sw_y = iy + 78
            if swap.get("unavailable"):
                c.create_text(rx, sw_y, text="Swap / Pagefile: Unavailable (PDH disabled)", anchor="nw", fill=PALETTE["dim"], font=(self.ui_font, 9))
            elif swap["total_bytes"] > 0:
                sw_st = metric_status(swap["percent"], elevated=75.0, warning=90.0)
                c.create_text(rx, sw_y, text="Swap / Pagefile", anchor="nw", fill=PALETTE["text_soft"], font=(self.ui_font, 9, "bold"))
                c.create_text(
                    rx + rw,
                    sw_y,
                    text=f"{swap['percent']:.1f}%  ({fmt_bytes(swap['used_bytes'])} / {fmt_bytes(swap['total_bytes'])})",
                    anchor="ne",
                    fill=PALETTE["muted"],
                    font=(self.ui_font, 8),
                )
                self._draw_progress_bar(rx, sw_y + 20, rw, 8, swap["percent"], status_color(sw_st))
            else:
                c.create_text(rx, sw_y, text="Swap / Pagefile: Not configured", anchor="nw", fill=PALETTE["dim"], font=(self.ui_font, 9))

            # Health score pill inside Memory card bottom-right for instant glanceability
            pill_y = iy + ih - 30
            h_col = status_color(h_info["status"])
            h_bg = PALETTE.get(f"{h_info['status']}_bg", PALETTE["track"])
            _round_rect(c, rx, pill_y, rx + rw, pill_y + 28, 14, fill=h_bg, outline=h_col, width=1)
            c.create_text(
                rx + 14,
                pill_y + 14,
                text=f"●  HEALTH: {h_info['label'].upper()}",
                anchor="w",
                fill=h_col,
                font=(self.ui_font, 8, "bold"),
            )
            c.create_text(
                rx + rw - 14,
                pill_y + 14,
                text=f"SCORE  {h_info['score']} / 100",
                anchor="e",
                fill=PALETTE["text"],
                font=(self.mono_font, 9, "bold"),
            )

            # --- Card 3: Storage ---
            ix, iy, iw, ih = self._draw_card(pad, y2, col_w, row2_h, "STORAGE DRIVES", PALETTE["healthy"])
            max_drives = max(1, int((ih - (40 if dio else 18)) / 34))
            dy = iy + 6
            for d in disks[:max_drives]:
                dst = metric_status(d["percent"], elevated=85.0, warning=92.0)
                dcol = status_color(dst)
                mount_id = c.create_text(ix, dy, text=d["mountpoint"], anchor="nw", fill=PALETTE["text"], font=(self.mono_font, 9, "bold"))
                bbox = c.bbox(mount_id)
                fs_x = (bbox[2] + 10) if bbox else (ix + 48)
                c.create_text(fs_x, dy + 1, text=d["fstype"], anchor="nw", fill=PALETTE["dim"], font=(self.ui_font, 8))
                c.create_text(
                    ix + iw,
                    dy,
                    text=f"{fmt_bytes(d['used_bytes'])} / {fmt_bytes(d['total_bytes'])}  ({d['percent']:.1f}%)",
                    anchor="ne",
                    fill=PALETTE["muted"],
                    font=(self.ui_font, 8),
                )
                self._draw_progress_bar(ix, dy + 19, iw, 7, d["percent"], dcol)
                dy += 34
            if not disks:
                c.create_text(ix, dy + 10, text="No accessible drives detected.", anchor="nw", fill=PALETTE["dim"], font=(self.ui_font, 9))
            if dio:
                c.create_text(
                    ix,
                    iy + ih - 4,
                    text=f"Cumulative I/O  ·  Read {fmt_bytes(dio['read_bytes'])}   |   Write {fmt_bytes(dio['write_bytes'])}",
                    anchor="sw",
                    fill=PALETTE["dim"],
                    font=(self.ui_font, 8),
                )

            # --- Card 4: Network & Power ---
            ix, iy, iw, ih = self._draw_card(pad + col_w + gap, y2, col_w, row2_h, "NETWORK & POWER", PALETTE["accent"])
            nio = net["io"]
            ny = iy + 4
            if nio:
                up_rate, down_rate = self.net_rates
                box_w = (iw - 10) / 2.0
                _round_rect(c, ix, ny, ix + box_w, ny + 44, 9, fill=PALETTE["bg"], outline=PALETTE["border"], width=1)
                c.create_text(ix + 12, ny + 9, text="↑  SENT", anchor="nw", fill=PALETTE["accent"], font=(self.ui_font, 7, "bold"))
                c.create_text(ix + 12, ny + 23, text=fmt_bytes(nio["bytes_sent"]), anchor="nw", fill=PALETTE["text"], font=(self.ui_font, 10, "bold"))
                c.create_text(ix + box_w - 10, ny + 25, text=fmt_rate(up_rate), anchor="ne", fill=PALETTE["muted"], font=(self.mono_font, 7))

                bx2 = ix + box_w + 10
                _round_rect(c, bx2, ny, bx2 + box_w, ny + 44, 9, fill=PALETTE["bg"], outline=PALETTE["border"], width=1)
                c.create_text(bx2 + 12, ny + 9, text="↓  RECEIVED", anchor="nw", fill=PALETTE["indigo"], font=(self.ui_font, 7, "bold"))
                c.create_text(bx2 + 12, ny + 23, text=fmt_bytes(nio["bytes_recv"]), anchor="nw", fill=PALETTE["text"], font=(self.ui_font, 10, "bold"))
                c.create_text(bx2 + box_w - 10, ny + 25, text=fmt_rate(down_rate), anchor="ne", fill=PALETTE["muted"], font=(self.mono_font, 7))
                ny += 54

            ifaces = net["interfaces"][: max(1, int((ih - 84) / 20))]
            for iface in ifaces:
                speed = fmt_link_speed(iface["speed_mbps"])
                if speed != "—":
                    speed = f"{speed}/s"
                spd_id = c.create_text(ix + iw, ny, text=speed, anchor="ne", fill=PALETTE["dim"], font=(self.ui_font, 8))
                spd_bbox = c.bbox(spd_id)
                ip_right = (spd_bbox[0] - 14) if spd_bbox else (ix + iw - 76)
                ip_id = c.create_text(ip_right, ny, text=iface["ipv4"], anchor="ne", fill=PALETTE["muted"], font=(self.mono_font, 8))
                ip_bbox = c.bbox(ip_id)
                max_name_px = max(60.0, (ip_bbox[0] - 12 - (ix + 2)) if ip_bbox else (iw * 0.45))
                name_chars = max(10, int(max_name_px / 6.2))
                c.create_text(ix + 2, ny, text=truncate(iface["name"], name_chars), anchor="nw", fill=PALETTE["text_soft"], font=(self.ui_font, 8))
                ny += 19
            if not ifaces:
                c.create_text(ix + 2, ny, text="No active IPv4 interfaces", anchor="nw", fill=PALETTE["dim"], font=(self.ui_font, 8))

            # Battery footer strip
            by = iy + ih - 14
            if battery:
                b_st = "healthy" if battery["power_plugged"] else metric_status(100.0 - battery["percent"], elevated=75.0, warning=85.0)
                lbl = "Plugged in" if battery["power_plugged"] else battery["time_label"]
                c.create_text(ix, by, text=f"Battery {battery['percent']:.0f}% · {lbl}", anchor="w", fill=PALETTE["muted"], font=(self.ui_font, 8))
                self._draw_progress_bar(ix + iw - 120, by - 4, 120, 7, battery["percent"], status_color(b_st))
            else:
                c.create_text(ix, by, text="Power: AC / Desktop (no battery detected)", anchor="w", fill=PALETTE["dim"], font=(self.ui_font, 8))

            # --- Card 5: Top Processes (side-by-side CPU & Memory) ---
            ix, iy, iw, ih = self._draw_card(pad, y3, usable_w, row3_h, "TOP PROCESSES", PALETTE["text_soft"])
            sub_gap = 28
            pane_w = (iw - sub_gap) / 2.0
            c.create_line(ix + pane_w + sub_gap / 2, iy + 2, ix + pane_w + sub_gap / 2, iy + ih - 4, fill=PALETTE["border"])

            def _draw_proc_pane(px: float, heading: str, rows: list[dict[str, Any]], mode: str) -> None:
                val_col_x = px + pane_w - 78
                c.create_text(px, iy + 2, text=heading, anchor="nw", fill=PALETTE["accent"] if mode == "cpu" else PALETTE["indigo"], font=(self.ui_font, 8, "bold"))
                c.create_text(val_col_x, iy + 2, text="CPU %" if mode == "cpu" else "RAM", anchor="ne", fill=PALETTE["dim"], font=(self.ui_font, 7, "bold"))
                c.create_text(px + pane_w, iy + 2, text="RAM" if mode == "cpu" else "RAM %", anchor="ne", fill=PALETTE["dim"], font=(self.ui_font, 7, "bold"))

                ry = iy + 22
                if not rows:
                    c.create_text(px + 2, ry + 8, text="No accessible processes", anchor="nw", fill=PALETTE["dim"], font=(self.ui_font, 8))
                    return

                row_h = max(21.0, min(26.0, (ih - 24) / max(1, len(rows))))
                name_x = px + 54
                for idx, p in enumerate(rows):
                    if ry + row_h - 4 > iy + ih:
                        break
                    cy_text = ry + row_h / 2 - 3
                    if idx % 2 == 0:
                        _round_rect(c, px - 6, ry - 2, px + pane_w + 6, ry + row_h - 4, 6, fill=PALETTE["card_alt"], outline="")
                    c.create_text(px + 2, cy_text, text=f"{p['pid']}", anchor="w", fill=PALETTE["dim"], font=(self.mono_font, 8))
                    if mode == "cpu":
                        vcol = status_color(metric_status(p["cpu_percent"], elevated=40.0, warning=75.0))
                        left_val_id = c.create_text(val_col_x, cy_text, text=f"{p['cpu_percent']:5.1f}%", anchor="e", fill=vcol, font=(self.mono_font, 8, "bold"))
                        c.create_text(px + pane_w, cy_text, text=fmt_bytes(p["memory_rss_bytes"]), anchor="e", fill=PALETTE["muted"], font=(self.mono_font, 8))
                    else:
                        left_val_id = c.create_text(val_col_x, cy_text, text=fmt_bytes(p["memory_rss_bytes"]), anchor="e", fill=PALETTE["indigo"] if idx == 0 else PALETTE["text_soft"], font=(self.mono_font, 8, "bold"))
                        c.create_text(px + pane_w, cy_text, text=f"{p['memory_percent']:5.1f}%", anchor="e", fill=PALETTE["muted"], font=(self.mono_font, 8))
                    lv_bbox = c.bbox(left_val_id)
                    avail_name_px = max(48.0, (lv_bbox[0] - 12 - name_x) if lv_bbox else (val_col_x - 62 - name_x))
                    max_chars = max(8, int(avail_name_px / 6.5))
                    c.create_text(name_x, cy_text, text=truncate(p["name"], max_chars), anchor="w", fill=PALETTE["text"] if idx == 0 else PALETTE["text_soft"], font=(self.ui_font, 8, "bold" if idx == 0 else "normal"))
                    ry += row_h

            _draw_proc_pane(ix, "BY CPU USAGE", procs["top_cpu"], "cpu")
            _draw_proc_pane(ix + pane_w + sub_gap, "BY MEMORY USAGE", procs["top_memory"], "mem")

            # --- Footer strip ---
            if self._toast_text:
                c.create_text(pad + 6, yf + 10, text=f"✓  {self._toast_text}", anchor="w", fill=PALETTE["accent"], font=(self.ui_font, 9, "bold"))
            elif h_info["alerts"]:
                summary = "   ·   ".join(a["message"] for a in h_info["alerts"][:2])
                c.create_text(pad + 6, yf + 10, text=f"▲  {summary}", anchor="w", fill=h_col, font=(self.ui_font, 9))
            else:
                c.create_text(pad + 6, yf + 10, text="✓  All monitored thresholds within healthy range", anchor="w", fill=PALETTE["healthy"], font=(self.ui_font, 9))

            c.create_text(
                pad + usable_w - 6,
                yf + 10,
                text=f"Updated {snap['timestamp_local']}",
                anchor="e",
                fill=PALETTE["dim"],
                font=(self.mono_font, 8),
            )

    HealthDashboardApp(root)
    root.mainloop()
    return 0


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------

def _launched_from_explorer() -> bool:
    """Return True when a frozen Windows .exe owns its own standalone console window."""
    if not getattr(sys, "frozen", False) or platform.system() != "Windows":
        return False
    if not sys.stdin or not sys.stdin.isatty():
        return False
    try:
        arr = (ctypes.c_uint32 * 2)()
        count = ctypes.windll.kernel32.GetConsoleProcessList(arr, 2)
        return count == 1
    except Exception:
        return False


def build_parser() -> argparse.ArgumentParser:
    prog_name = Path(sys.executable).name if getattr(sys, "frozen", False) else "snapshot.py"
    parser = argparse.ArgumentParser(
        prog=prog_name,
        description="Lightweight Windows system health snapshot (Rich TUI, Tkinter GUI, JSON, Markdown).",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="Output snapshot as formatted JSON")
    mode.add_argument("--md", action="store_true", help="Output snapshot as a Markdown report")
    mode.add_argument("--gui", action="store_true", help="Launch the modern dark-mode desktop GUI")
    parser.add_argument("-o", "--output", type=Path, help="Write --json or --md output to a file path")
    parser.add_argument("--top", type=int, default=5, help="Top processes per category (default: 5, range 1-50)")
    parser.add_argument("--interval", type=float, default=0.4, help="CPU sampling window in seconds (default: 0.4, range 0.0-5.0)")
    parser.add_argument("--refresh", type=float, default=2.0, help="GUI auto-refresh interval in seconds (default: 2.0, range 1.0-60.0)")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if args.output and not (args.json or args.md):
        parser.error("-o/--output requires --json or --md")

    if args.gui:
        return launch_gui(top_n=args.top, interval=args.interval, refresh_sec=args.refresh)

    # Ensure UTF-8 console output on Windows codepages (e.g. cp1252 / cp1253).
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    snap = collect_snapshot(top_n=args.top, interval=args.interval)

    if args.json:
        payload = render_json(snap)
        if args.output:
            try:
                _write_output(payload, args.output)
            except OSError as exc:
                print(f"Error: could not write JSON snapshot to {args.output}: {exc}", file=sys.stderr)
                return 1
            print(f"Wrote JSON snapshot to {args.output}")
        else:
            sys.stdout.write(payload)
        return 0

    if args.md:
        payload = render_markdown(snap)
        if args.output:
            try:
                _write_output(payload, args.output)
            except OSError as exc:
                print(f"Error: could not write Markdown report to {args.output}: {exc}", file=sys.stderr)
                return 1
            print(f"Wrote Markdown report to {args.output}")
        else:
            sys.stdout.write(payload)
        return 0

    render_terminal(snap)
    if _launched_from_explorer():
        try:
            input("\nPress Enter to close...")
        except EOFError:
            pass
    return 0

def _launched_from_explorer() -> bool:
    """Return True when a frozen Windows .exe owns its own standalone console window."""
    if not getattr(sys, "frozen", False) or platform.system() != "Windows":
        return False
    if not sys.stdin or not sys.stdin.isatty():
        return False
    try:
        buf_len = 8
        arr = (ctypes.c_uint32 * buf_len)()
        count = ctypes.windll.kernel32.GetConsoleProcessList(arr, buf_len)
        if count <= 0 or count > buf_len:
            return False
        if count == 1:
            return True

        # In PyInstaller --onefile, the bootloader parent and Python child share
        # the console and point to the same executable path. If a shell (cmd /
        # powershell / pwsh) is attached, its exe path won't match.
        my_exe = os.path.normcase(os.path.realpath(sys.executable))
        for pid in arr[:count]:
            try:
                proc_exe = os.path.normcase(os.path.realpath(psutil.Process(int(pid)).exe()))
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                return False
            if proc_exe != my_exe:
                return False
        return True
    except Exception:
        return False

if __name__ == "__main__":
    raise SystemExit(main())
