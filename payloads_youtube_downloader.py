#!/usr/bin/env python3
"""
Payloads Downloader
A polished, robust yt-dlp GUI with automatic browser cookie detection,
excellent playlist / large-file handling, and clear error recovery.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from PyQt6.QtCore import (
    QObject,
    QSettings,
    QSize,
    Qt,
    QThread,
    QTimer,
    QUrl,
    pyqtSignal,
    pyqtSlot,
)
from PyQt6.QtGui import QAction, QColor, QDesktopServices, QFont, QIcon, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QStatusBar,
    QStyle,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

APP_NAME = "Payloads Downloader"
ORGANIZATION = "Payloads"
DEFAULT_DOWNLOAD_DIR = str(Path.home() / "Downloads" / "Payloads")
BROWSER_HANDOFF_HOST = "127.0.0.1"
BROWSER_HANDOFF_PORT = 48292

# Preferred order when auto-detecting browser cookies
BROWSER_PRIORITY = ["chrome", "chromium", "brave", "edge", "firefox", "opera", "vivaldi"]


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class DownloadStatus(Enum):
    PENDING = "Pending"
    DOWNLOADING = "Downloading"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"
    SKIPPED = "Skipped"


@dataclass
class DownloadJob:
    url: str
    status: DownloadStatus = DownloadStatus.PENDING
    title: str = ""
    progress: int = 0
    speed: str = ""
    eta: str = ""
    downloaded_size: str = ""
    total_size: str = ""
    downloaded_bytes: float = 0.0
    total_bytes_value: float = 0.0
    speed_bytes: float = 0.0
    output_path: str = ""
    error: str = ""
    playlist_index: int = 0
    playlist_count: int = 0


def human_size(value: float) -> str:
    value = float(value or 0)
    units = ["B", "KB", "MB", "GB", "TB"]
    for unit in units:
        if value < 1024 or unit == units[-1]:
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return "0 B"


def human_seconds(seconds: float) -> str:
    seconds = max(0, int(seconds or 0))
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def clean_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*[A-Za-z]", "", text)


def detect_available_browsers() -> List[str]:
    """Return list of browsers that yt-dlp can extract cookies from on this system."""
    available = []
    # yt-dlp supports these names
    candidates = {
        "chrome": ["google-chrome", "chrome", "chromium", "google-chrome-stable"],
        "chromium": ["chromium", "chromium-browser"],
        "brave": ["brave", "brave-browser"],
        "edge": ["microsoft-edge", "msedge", "edge"],
        "firefox": ["firefox"],
        "opera": ["opera"],
        "vivaldi": ["vivaldi"],
    }
    for name, binaries in candidates.items():
        for binary in binaries:
            if shutil.which(binary):
                available.append(name)
                break
    # Also check common cookie DB locations even if binary not in PATH
    home = Path.home()
    extra_checks = {
        "chrome": [
            home / ".config/google-chrome",
            home / "Library/Application Support/Google/Chrome",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google/Chrome",
        ],
        "chromium": [home / ".config/chromium"],
        "brave": [
            home / ".config/BraveSoftware/Brave-Browser",
            home / "Library/Application Support/BraveSoftware/Brave-Browser",
        ],
        "firefox": [
            home / ".mozilla/firefox",
            home / "Library/Application Support/Firefox",
        ],
        "edge": [
            home / ".config/microsoft-edge",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Microsoft/Edge",
        ],
    }
    for name, paths in extra_checks.items():
        if name not in available and any(p.exists() for p in paths):
            available.append(name)
    return available


def auto_select_browser() -> str:
    """Pick the best available browser for cookies (priority order)."""
    available = detect_available_browsers()
    for preferred in BROWSER_PRIORITY:
        if preferred in available:
            return preferred
    return "None"


# ---------------------------------------------------------------------------
# Download Worker
# ---------------------------------------------------------------------------

class DownloadCancelled(Exception):
    pass


class DownloadWorker(QObject):
    progress = pyqtSignal(int)
    status = pyqtSignal(str)
    details = pyqtSignal(str)
    speed = pyqtSignal(str)
    eta = pyqtSignal(str)
    current_item = pyqtSignal(str)
    item_counter = pyqtSignal(str)
    log = pyqtSignal(str)
    completed = pyqtSignal(str)
    failed = pyqtSignal(str)
    cancelled = pyqtSignal()
    job_added = pyqtSignal(dict)
    job_updated = pyqtSignal(dict)
    queue_progress = pyqtSignal(int, int, int, int)  # completed, failed, active, total
    aggregate_stats = pyqtSignal(str, str, str)  # size, speed, eta
    failed_urls = pyqtSignal(list)

    def __init__(self, options: dict):
        super().__init__()
        self.options = options
        self.processes: Dict[str, subprocess.Popen] = {}
        self.lock = threading.Lock()
        self.cancel_requested = False
        self.jobs: Dict[str, DownloadJob] = {}
        self.job_ids: List[str] = []
        self.completed_jobs = 0
        self.failed_jobs = 0
        self.total_jobs = max(1, len(options.get("urls", [])))

        for url in options.get("urls", []):
            self.add_job(url)

    def add_job(self, url: str):
        job_id = f"job_{id(self)}_{len(self.job_ids)}"
        self.job_ids.append(job_id)
        job = DownloadJob(url=url, title=f"Queued: {url[:70]}...")
        self.jobs[job_id] = job
        self.job_added.emit({
            "id": job_id,
            "url": url,
            "title": job.title,
            "status": DownloadStatus.PENDING.value,
        })

    def add_urls(self, urls: List[str]):
        with self.lock:
            self.options.setdefault("urls", []).extend(urls)
            self.total_jobs = len(self.options["urls"])
            for url in urls:
                self.add_job(url)

    def get_failed_urls(self) -> List[str]:
        return [j.url for j in self.jobs.values() if j.status == DownloadStatus.FAILED]

    def emit_queue_progress(self):
        with self.lock:
            active = len(self.processes)
        self.queue_progress.emit(self.completed_jobs, self.failed_jobs, active, self.total_jobs)

    def emit_aggregate_stats(self):
        downloaded = sum(j.downloaded_bytes for j in self.jobs.values())
        total = sum(j.total_bytes_value for j in self.jobs.values())
        speed = sum(j.speed_bytes for j in self.jobs.values())
        total_text = human_size(total) if total else "Calculating..."
        remaining = max(0.0, total - downloaded)
        eta = human_seconds(remaining / speed) if speed and total else "Calculating..."
        self.aggregate_stats.emit(
            f"{human_size(downloaded)} / {total_text}",
            f"{human_size(speed)}/s" if speed else "—",
            eta,
        )

    def request_cancel(self):
        self.cancel_requested = True
        with self.lock:
            procs = list(self.processes.values())
        for proc in procs:
            try:
                if proc.poll() is None:
                    os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.terminate()
                except Exception:
                    pass

    def build_command(
        self, url: str, safe_mode: bool = False, use_browser_cookies: bool = True
    ) -> List[str]:
        executable = shutil.which("yt-dlp")
        venv_yt = Path(sys.executable).parent / "yt-dlp"
        if not executable and venv_yt.is_file():
            executable = str(venv_yt)
        if not executable:
            raise FileNotFoundError(
                "yt-dlp is not installed.\n"
                "Install with:  python -m pip install -U \"yt-dlp[default]\""
            )

        out_dir = Path(self.options["output_directory"])
        out_dir.mkdir(parents=True, exist_ok=True)

        # Organized output: PlaylistOrChannel / 01 - Title [id].ext
        output_template = str(
            out_dir
            / "%(playlist_title,channel,uploader|Downloads)s"
            / "%(playlist_index&{} - |)s%(title).180B [%(id)s].%(ext)s"
        )

        cmd: List[str] = [
            executable,
            "--newline",
            "--progress",
            "--no-colors",
            "--no-overwrites",
            "--continue",
            "--no-cache-dir",          # avoid permission / stale cache issues
            "--lazy-playlist",
            "--windows-filenames",
            "--trim-filenames", "180",
            "--retries", "15",
            "--fragment-retries", "15",
            "--extractor-retries", "8",
            "--retry-sleep", "http:linear=3::8",
            "--retry-sleep", "fragment:linear=1::4",
            "--socket-timeout", "30",
            "--output", output_template,
            "--progress-template",
            (
                "download:"
                "%(progress.downloaded_bytes)s|"
                "%(progress.total_bytes)s|"
                "%(progress.total_bytes_estimate)s|"
                "%(progress.speed)s|"
                "%(progress.eta)s|"
                "%(info.playlist_index)s|"
                "%(info.playlist_count)s|"
                "%(info.title)s"
            ),
            "--print", "before_dl:PAYLOADS_ITEM:%(playlist_index)s|%(playlist_count)s|%(title)s",
            "--print", "after_move:PAYLOADS_FILE:%(filepath)s",
        ]

        # Safe mode for stubborn YouTube 403 / bot checks
        if safe_mode:
            cmd.extend([
                "--extractor-args", "youtube:player_client=android,web",
                "--force-ipv4",
            ])

        # JavaScript runtime (helps with modern YouTube challenges)
        js_runtime = None
        for candidate in [
            shutil.which("deno"),
            str(Path.home() / ".deno" / "bin" / "deno"),
            shutil.which("node"),
        ]:
            if candidate and Path(candidate).is_file() and os.access(candidate, os.X_OK):
                name = "deno" if "deno" in candidate else "node"
                js_runtime = f"{name}:{candidate}"
                break
        if js_runtime:
            cmd.extend(["--js-runtimes", js_runtime])

        # ---- Browser cookies (auto or user-selected) ----
        if use_browser_cookies:
            browser = self.options.get("browser", "Auto")
            if browser == "Auto":
                browser = auto_select_browser()
            if browser and browser.lower() != "none":
                cmd.extend(["--cookies-from-browser", browser.lower()])

        # Audio-only
        if self.options.get("audio_only"):
            fmt = self.options.get("audio_format", "mp3").lower()
            quality = self.options.get("audio_quality", "320")
            cmd.extend([
                "--extract-audio",
                "--audio-format", fmt,
                "--audio-quality", f"{quality}K",
            ])
        else:
            quality = self.options.get("quality", "1080p")
            format_map = {
                "Best available": "bv*+ba/b",
                "2160p (4K)": "bv*[height<=2160]+ba/b[height<=2160]/bv*+ba/b",
                "1440p (2K)": "bv*[height<=1440]+ba/b[height<=1440]/bv*+ba/b",
                "1080p": "bv*[height<=1080]+ba/b[height<=1080]/bv*+ba/b",
                "720p": "bv*[height<=720]+ba/b[height<=720]/bv*+ba/b",
                "480p": "bv*[height<=480]+ba/b[height<=480]/bv*+ba/b",
                "360p": "bv*[height<=360]+ba/b[height<=360]/bv*+ba/b",
            }
            selected = format_map.get(quality, format_map["1080p"])
            container = self.options.get("container", "mp4").lower()
            cmd.extend(["--format", selected, "--merge-output-format", container])

        # Subtitles
        if self.options.get("subtitles"):
            langs = self.options.get("subtitle_languages", "en.*,en")
            cmd.extend([
                "--write-subs", "--write-auto-subs",
                "--sub-langs", langs, "--embed-subs",
            ])

        if self.options.get("thumbnail"):
            cmd.append("--write-thumbnail")
        if self.options.get("metadata_json"):
            cmd.append("--write-info-json")

        # Archive (skip already downloaded)
        if self.options.get("archive"):
            archive = out_dir / ".payloads-download-archive.txt"
            cmd.extend(["--download-archive", str(archive)])

        # Playlist controls
        start = int(self.options.get("playlist_start", 1))
        if start > 1:
            cmd.extend(["--playlist-start", str(start)])
        limit = int(self.options.get("playlist_limit", 0))
        if limit > 0:
            cmd.extend(["--playlist-end", str(start + limit - 1)])
        if self.options.get("reverse_playlist"):
            cmd.append("--playlist-reverse")
        if self.options.get("playlist_enabled", True):
            cmd.append("--yes-playlist")
        else:
            cmd.append("--no-playlist")

        # Concurrent fragments (safer for large files)
        fragments = int(self.options.get("concurrent_fragments", 4))
        cap = 2 if safe_mode else 8
        cmd.extend(["--concurrent-fragments", str(max(1, min(fragments, cap)))])

        cmd.append(url)
        return cmd

    def parse_number(self, value: str) -> float:
        value = (value or "").strip()
        if value in {"", "NA", "None", "N/A"}:
            return 0.0
        try:
            return float(value)
        except ValueError:
            return 0.0

    def update_job(self, job_id: str, **kwargs):
        with self.lock:
            if job_id not in self.jobs:
                return
            job = self.jobs[job_id]
            for k, v in kwargs.items():
                if hasattr(job, k):
                    setattr(job, k, v)
            payload = {"id": job_id}
            for k in kwargs:
                payload[k] = getattr(job, k)
            # Always send current status / title etc. for UI consistency
            payload.setdefault("status", job.status.value if isinstance(job.status, DownloadStatus) else job.status)
            payload.setdefault("title", job.title)
            payload.setdefault("progress", job.progress)
            payload.setdefault("speed", job.speed)
            payload.setdefault("eta", job.eta)
            payload.setdefault("downloaded_size", job.downloaded_size)
            payload.setdefault("total_size", job.total_size)
            self.job_updated.emit(payload)

    def parse_output(self, line: str, job_id: str):
        line = clean_ansi(line.strip())
        if not line:
            return

        self.log.emit(f"[{job_id[-8:]}] {line}")

        if line.startswith("PAYLOADS_ITEM:"):
            parts = line[len("PAYLOADS_ITEM:"):].split("|", 2)
            index = parts[0] if parts else "?"
            count = parts[1] if len(parts) > 1 else "?"
            title = parts[2] if len(parts) > 2 else "Preparing..."
            self.update_job(
                job_id,
                title=f"[{index}/{count}] {title}" if index != "?" else title,
                playlist_index=int(index) if index.isdigit() else 0,
                playlist_count=int(count) if count.isdigit() else 0,
            )
            self.current_item.emit(title[:80])
            return

        if line.startswith("PAYLOADS_FILE:"):
            path = line[len("PAYLOADS_FILE:"):]
            self.update_job(
                job_id,
                status=DownloadStatus.COMPLETED,
                output_path=path,
                progress=100,
            )
            self.details.emit(f"Saved → {Path(path).name}")
            return

        # Progress lines
        if re.match(r"^(?:\d+(?:\.\d+)?|NA|N/A|None)\|", line, re.I):
            parts = line.split("|", 7)
            if len(parts) < 8:
                return
            downloaded = self.parse_number(parts[0])
            total = self.parse_number(parts[1]) or self.parse_number(parts[2])
            speed = self.parse_number(parts[3])
            eta_s = self.parse_number(parts[4])
            title = parts[7]

            pct = int(min(100, max(0, downloaded / total * 100))) if total > 0 else 0
            self.update_job(
                job_id,
                progress=pct,
                speed=f"{human_size(speed)}/s" if speed else "—",
                eta=human_seconds(eta_s) if eta_s else "—",
                downloaded_size=human_size(downloaded),
                total_size=human_size(total) if total else "—",
                downloaded_bytes=downloaded,
                total_bytes_value=total,
                speed_bytes=speed,
                status=DownloadStatus.DOWNLOADING,
                title=title or self.jobs[job_id].title,
            )
            self.emit_aggregate_stats()
            self.progress.emit(pct)
            self.speed.emit(f"{human_size(speed)}/s" if speed else "—")
            self.eta.emit(human_seconds(eta_s) if eta_s else "—")
            return

        lower = line.lower()
        if "merging formats into" in lower:
            self.status.emit("Merging video + audio")
            self.details.emit("Creating final file…")
        elif "extractaudio" in lower:
            self.status.emit("Converting audio")
        elif "embedding" in lower:
            self.status.emit("Embedding metadata / thumbnail")
        elif "already been downloaded" in lower or "already been recorded in the archive" in lower:
            self.update_job(job_id, status=DownloadStatus.SKIPPED, progress=100)
            self.status.emit("Skipped (already downloaded)")
            self.details.emit("This video is already in the archive.")

        if line.startswith("ERROR:"):
            self.update_job(job_id, error=line)

    def run_job(self, job_id: str, url: str):
        try:
            safe_mode = False
            use_browser_cookies = True
            attempt = 0
            max_attempts = 3  # normal + cookie fallback + optional safe-mode retry

            while attempt < max_attempts:
                attempt += 1
                local_forbidden = local_rate = local_auth = local_ejs = False
                local_secretstorage_error = False
                local_error = ""

                cmd = self.build_command(
                    url, safe_mode=safe_mode, use_browser_cookies=use_browser_cookies
                )
                self.status.emit("Starting…" if not safe_mode else "Retrying in safe mode…")
                self.log.emit(f"Job {job_id[-8:]} → {url[:70]}")

                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    bufsize=1,
                    start_new_session=True,
                )
                with self.lock:
                    self.processes[job_id] = proc
                self.emit_queue_progress()

                assert proc.stdout is not None
                for line in iter(proc.stdout.readline, ""):
                    if self.cancel_requested:
                        raise DownloadCancelled
                    cleaned = clean_ansi(line).lower()
                    if "http error 429" in cleaned or "too many requests" in cleaned:
                        local_rate = True
                    if "http error 403" in cleaned or "403 forbidden" in cleaned:
                        local_forbidden = True
                    if "sign in to confirm" in cleaned or "not a bot" in cleaned:
                        local_auth = True
                    if "ejs" in cleaned or "javascript runtime" in cleaned:
                        local_ejs = True
                    if "secretstorage" in cleaned and "dbus_init" in cleaned:
                        local_secretstorage_error = True
                    if line.startswith("ERROR:"):
                        local_error = clean_ansi(line).strip()
                    self.parse_output(line, job_id)

                rc = proc.wait()
                if self.cancel_requested:
                    raise DownloadCancelled

                if rc == 0:
                    self.update_job(job_id, status=DownloadStatus.COMPLETED, progress=100)
                    self.completed_jobs += 1
                    self.status.emit("Completed")
                    break

                # Older yt-dlp releases call secretstorage.dbus_init(), which was
                # removed from newer SecretStorage versions. Retry without browser
                # cookies so public videos can still download successfully.
                if local_secretstorage_error and use_browser_cookies:
                    use_browser_cookies = False
                    self.details.emit(
                        "Browser cookie support is incompatible; retrying without cookies…"
                    )
                    self.log.emit(
                        "SecretStorage dbus_init error; retrying without browser cookies"
                    )
                    continue

                # Retry once in safe mode on 403
                if local_forbidden and not safe_mode:
                    safe_mode = True
                    self.details.emit("403 detected – retrying with safer settings…")
                    self.log.emit("Switching to safe mode (android client + IPv4)")
                    continue

                # Permanent failure
                if local_rate:
                    err = "Rate limited (HTTP 429). Try again later or reduce parallel downloads."
                elif local_auth:
                    err = (
                        "YouTube requires authentication.\n"
                        "Select your browser in Settings → Browser cookies (or use Auto)\n"
                        "and make sure you are logged into YouTube in that browser."
                    )
                elif local_ejs:
                    err = "JavaScript challenge failed. Install Deno or Node.js for better success rate."
                elif local_forbidden:
                    err = "Forbidden (HTTP 403). Cookies may be expired or IP blocked."
                elif local_error:
                    err = local_error
                else:
                    err = f"yt-dlp exited with code {rc}"

                self.update_job(job_id, status=DownloadStatus.FAILED, error=err)
                self.failed_jobs += 1
                self.log.emit(f"FAILED: {err}")
                break

            self.emit_queue_progress()

        except DownloadCancelled:
            self.update_job(job_id, status=DownloadStatus.CANCELLED)
            self.status.emit("Cancelled")
            raise
        except Exception as exc:
            self.update_job(job_id, status=DownloadStatus.FAILED, error=str(exc))
            self.failed_jobs += 1
            self.log.emit(f"Exception: {exc}")
            self.emit_queue_progress()
        finally:
            with self.lock:
                self.processes.pop(job_id, None)

    @pyqtSlot()
    def run(self):
        urls = self.options.get("urls", [])
        parallel = max(1, min(int(self.options.get("parallel_downloads", 2)), 4))

        self.status.emit("Starting downloads…")
        self.item_counter.emit(f"0 / {self.total_jobs}")

        try:
            index = 0
            while index < len(urls):
                if self.cancel_requested:
                    raise DownloadCancelled

                batch = []
                for _ in range(parallel):
                    if index >= len(urls):
                        break
                    job_id = self.job_ids[index]
                    url = urls[index]
                    t = threading.Thread(target=self.run_job, args=(job_id, url), daemon=True)
                    batch.append(t)
                    index += 1

                for t in batch:
                    t.start()
                for t in batch:
                    t.join()

            if self.cancel_requested:
                raise DownloadCancelled

            self.finish_queue()

        except DownloadCancelled:
            self.status.emit("Cancelled by user")
            self.cancelled.emit()

    def finish_queue(self):
        self.failed_urls.emit(self.get_failed_urls())
        if self.failed_jobs == 0:
            self.completed.emit(self.options["output_directory"])
            return

        errors = []
        for job in self.jobs.values():
            if job.status == DownloadStatus.FAILED:
                detail = job.error.strip() or "No details from yt-dlp"
                errors.append(f"{job.url}\n→ {detail}")

        summary = "\n\n".join(errors[:4])
        if len(errors) > 4:
            summary += f"\n\n… and {len(errors) - 4} more. See Activity log."

        if self.completed_jobs:
            self.completed.emit(self.options["output_directory"])
            self.failed.emit(f"Finished with {self.failed_jobs} failure(s).\n\n{summary}")
        else:
            self.failed.emit(f"All {self.failed_jobs} download(s) failed.\n\n{summary}")


# ---------------------------------------------------------------------------
# UI Components
# ---------------------------------------------------------------------------

class DownloadQueueWidget(QWidget):
    def __init__(self):
        super().__init__()
        self.filter_query = ""
        self._build()

    def _build(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Status", "Title", "Progress", "Speed", "Size", "ETA"]
        )
        header = self.table.horizontalHeader()
        if header:
            header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
            header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.table.setAlternatingRowColors(True)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setShowGrid(False)
        self.table.verticalHeader().setVisible(False)
        self.table.verticalHeader().setDefaultSectionSize(32)
        self.table.setMinimumHeight(180)
        layout.addWidget(self.table)

    def add_job(self, data: dict):
        row = self.table.rowCount()
        self.table.insertRow(row)
        items = [
            data.get("status", "Pending"),
            data.get("title", ""),
            "0%",
            "—",
            "—",
            "—",
        ]
        for col, text in enumerate(items):
            item = QTableWidgetItem(str(text))
            if col == 0:
                item.setData(Qt.ItemDataRole.UserRole, data.get("id", ""))
            self.table.setItem(row, col, item)
        self.apply_filter()

    def update_job(self, data: dict):
        job_id = data.get("id")
        for row in range(self.table.rowCount()):
            status_item = self.table.item(row, 0)
            if not status_item or status_item.data(Qt.ItemDataRole.UserRole) != job_id:
                continue
            values = [
                data.get("status", status_item.text()),
                data.get("title", self.table.item(row, 1).text() if self.table.item(row, 1) else ""),
                f"{data.get('progress', 0)}%",
                data.get("speed", "—"),
                f"{data.get('downloaded_size', '0 B')} / {data.get('total_size', '—')}",
                data.get("eta", "—"),
            ]
            for col, val in enumerate(values):
                item = self.table.item(row, col)
                if item:
                    item.setText(str(val))
            break
        self.apply_filter()

    def set_filter(self, query: str):
        self.filter_query = query.strip().lower()
        self.apply_filter()

    def apply_filter(self):
        for row in range(self.table.rowCount()):
            texts = []
            for col in range(self.table.columnCount()):
                item = self.table.item(row, col)
                if item:
                    texts.append(item.text())
            searchable = " ".join(texts).lower()
            self.table.setRowHidden(
                row, bool(self.filter_query) and self.filter_query not in searchable
            )


class StatCard(QFrame):
    def __init__(self, title: str, value: str = "—"):
        super().__init__()
        self.setObjectName("StatCard")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(14, 10, 14, 10)
        layout.setSpacing(2)
        t = QLabel(title)
        t.setObjectName("StatTitle")
        self.value_label = QLabel(value)
        self.value_label.setObjectName("StatValue")
        layout.addWidget(t)
        layout.addWidget(self.value_label)

    def set_value(self, value: str):
        self.value_label.setText(value)


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------

class DownloaderWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.settings = QSettings(ORGANIZATION, APP_NAME)
        self.thread: Optional[QThread] = None
        self.worker: Optional[DownloadWorker] = None
        self.retry_urls: List[str] = []
        self.mix_limit_applied = False

        self.setWindowTitle(APP_NAME)
        self.setMinimumSize(780, 680)
        self.resize(920, 760)

        self._build_ui()
        self._apply_styles()
        self._load_settings()
        self._update_mode_controls()
        self._update_url_state()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        root = QWidget()
        self.setCentralWidget(root)
        main = QVBoxLayout(root)
        main.setContentsMargins(24, 20, 24, 16)
        main.setSpacing(14)

        # Header
        header = QHBoxLayout()
        title_box = QVBoxLayout()
        title_box.setSpacing(1)
        title = QLabel("Payloads")
        title.setObjectName("MainTitle")
        subtitle = QLabel("Download videos, playlists & audio • Auto browser cookies")
        subtitle.setObjectName("Subtitle")
        title_box.addWidget(title)
        title_box.addWidget(subtitle)
        header.addLayout(title_box)
        header.addStretch()

        self.settings_btn = QPushButton("⚙  Settings")
        self.settings_btn.setObjectName("SecondaryButton")
        self.settings_btn.clicked.connect(self._show_settings)
        header.addWidget(self.settings_btn)
        main.addLayout(header)

        # URL card
        main.addWidget(self._create_url_card())

        # Progress card
        main.addWidget(self._create_progress_card())

        # Splitter: Queue + Log
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(self._create_queue_card())
        splitter.addWidget(self._create_log_card())
        splitter.setSizes([260, 160])
        main.addWidget(splitter, 1)

        # Status bar
        self.statusBar().showMessage(
            "Ready • Use only for content you are legally allowed to download"
        )

        self._create_settings_dialog()

    def _create_url_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        heading = QLabel("Video or Playlist URL")
        heading.setObjectName("SectionTitle")
        layout.addWidget(heading)

        row = QHBoxLayout()
        self.url_input = QTextEdit()
        self.url_input.setPlaceholderText(
            "Paste one or more YouTube (or other supported) URLs — one per line"
        )
        self.url_input.setMinimumHeight(72)
        self.url_input.setMaximumHeight(110)
        self.url_input.textChanged.connect(self._update_url_state)

        btn_col = QVBoxLayout()
        paste_btn = QPushButton("Paste")
        paste_btn.setObjectName("SecondaryButton")
        paste_btn.clicked.connect(self._paste_url)
        clear_btn = QPushButton("Clear")
        clear_btn.setObjectName("SecondaryButton")
        clear_btn.clicked.connect(self.url_input.clear)
        btn_col.addWidget(paste_btn)
        btn_col.addWidget(clear_btn)
        btn_col.addStretch()

        row.addWidget(self.url_input, 1)
        row.addLayout(btn_col)
        layout.addLayout(row)

        self.url_hint = QLabel("Paste complete URLs starting with https://")
        self.url_hint.setObjectName("Hint")
        self.url_hint.setWordWrap(True)
        layout.addWidget(self.url_hint)
        return card

    def _create_progress_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(10)

        header = QHBoxLayout()
        title = QLabel("Progress")
        title.setObjectName("SectionTitle")
        self.item_counter = QLabel("Idle")
        self.item_counter.setObjectName("Badge")
        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.item_counter)
        layout.addLayout(header)

        self.current_title = QLabel("Paste a URL and press Download")
        self.current_title.setObjectName("CurrentTitle")
        self.current_title.setWordWrap(True)
        layout.addWidget(self.current_title)

        self.status_label = QLabel("Ready")
        self.status_label.setObjectName("StatusLabel")
        layout.addWidget(self.status_label)

        self.progress_bar = QProgressBar()
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setTextVisible(True)
        self.progress_bar.setFormat("%p%")
        self.progress_bar.setMinimumHeight(18)
        layout.addWidget(self.progress_bar)

        self.detail_label = QLabel("No active download")
        self.detail_label.setObjectName("Hint")
        self.detail_label.setWordWrap(True)
        layout.addWidget(self.detail_label)

        stats = QHBoxLayout()
        self.speed_card = StatCard("Speed")
        self.eta_card = StatCard("ETA")
        self.size_card = StatCard("Downloaded")
        stats.addWidget(self.speed_card)
        stats.addWidget(self.eta_card)
        stats.addWidget(self.size_card)
        layout.addLayout(stats)

        btns = QHBoxLayout()
        self.download_btn = QPushButton("Download")
        self.download_btn.setObjectName("PrimaryButton")
        self.download_btn.setMinimumHeight(44)
        self.download_btn.clicked.connect(self.start_download)

        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setObjectName("DangerButton")
        self.cancel_btn.setMinimumHeight(44)
        self.cancel_btn.setEnabled(False)
        self.cancel_btn.clicked.connect(self.cancel_download)

        btns.addWidget(self.download_btn, 2)
        btns.addWidget(self.cancel_btn, 1)
        layout.addLayout(btns)
        return card

    def _create_queue_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(8)

        header = QHBoxLayout()
        title = QLabel("Download Queue")
        title.setObjectName("SectionTitle")
        self.queue_filter = QLineEdit()
        self.queue_filter.setPlaceholderText("Filter…")
        self.queue_filter.setClearButtonEnabled(True)
        self.queue_filter.setMaximumWidth(180)
        self.queue_filter.textChanged.connect(self._filter_queue)

        self.retry_btn = QPushButton("Retry Failed")
        self.retry_btn.setObjectName("SmallButton")
        self.retry_btn.setEnabled(False)
        self.retry_btn.clicked.connect(self._retry_failed)

        clear_btn = QPushButton("Clear Finished")
        clear_btn.setObjectName("SmallButton")
        clear_btn.clicked.connect(self._clear_finished)

        header.addWidget(title)
        header.addStretch()
        header.addWidget(self.queue_filter)
        header.addWidget(self.retry_btn)
        header.addWidget(clear_btn)
        layout.addLayout(header)

        self.queue_widget = DownloadQueueWidget()
        layout.addWidget(self.queue_widget)
        return card

    def _create_log_card(self) -> QFrame:
        card = QFrame()
        card.setObjectName("Card")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(6)

        header = QHBoxLayout()
        title = QLabel("Activity Log")
        title.setObjectName("SectionTitle")
        clear = QPushButton("Clear")
        clear.setObjectName("SmallButton")
        clear.clicked.connect(lambda: self.log_output.clear())
        header.addWidget(title)
        header.addStretch()
        header.addWidget(clear)
        layout.addLayout(header)

        self.log_output = QTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setMinimumHeight(100)
        layout.addWidget(self.log_output)
        return card

    def _create_settings_dialog(self):
        self.settings_dialog = QDialog(self)
        self.settings_dialog.setWindowTitle("Payloads • Settings")
        self.settings_dialog.setMinimumSize(560, 640)
        self.settings_dialog.resize(600, 700)

        root = QVBoxLayout(self.settings_dialog)
        root.setContentsMargins(16, 16, 16, 16)
        root.setSpacing(12)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        container = QWidget()
        form = QVBoxLayout(container)
        form.setSpacing(14)

        # Destination
        form.addWidget(self._make_section("Save Location", self._destination_widgets()))
        # Format
        form.addWidget(self._make_section("Format & Quality", self._format_widgets()))
        # Playlist
        form.addWidget(self._make_section("Playlist Options", self._playlist_widgets()))
        # Advanced
        form.addWidget(self._make_section("Advanced", self._advanced_widgets()))

        form.addStretch()
        scroll.setWidget(container)
        root.addWidget(scroll, 1)

        footer = QHBoxLayout()
        self.theme_btn = QPushButton("☀  Light Mode")
        self.theme_btn.setObjectName("SecondaryButton")
        self.theme_btn.setCheckable(True)
        self.theme_btn.clicked.connect(self._toggle_theme)
        done = QPushButton("Done")
        done.setObjectName("PrimaryButton")
        done.clicked.connect(self.settings_dialog.accept)
        footer.addWidget(self.theme_btn)
        footer.addStretch()
        footer.addWidget(done)
        root.addLayout(footer)

    def _make_section(self, title: str, content: QWidget) -> QFrame:
        frame = QFrame()
        frame.setObjectName("Card")
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        t = QLabel(title)
        t.setObjectName("SectionTitle")
        layout.addWidget(t)
        layout.addWidget(content)
        return frame

    def _destination_widgets(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(0, 0, 0, 0)
        row = QHBoxLayout()
        self.output_input = QLineEdit(DEFAULT_DOWNLOAD_DIR)
        browse = QPushButton("Browse")
        browse.setObjectName("SecondaryButton")
        browse.clicked.connect(self._select_folder)
        row.addWidget(self.output_input, 1)
        row.addWidget(browse)
        layout.addLayout(row)
        open_btn = QPushButton("Open Folder")
        open_btn.setObjectName("SecondaryButton")
        open_btn.clicked.connect(self._open_folder)
        layout.addWidget(open_btn)
        return w

    def _format_widgets(self) -> QWidget:
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        grid.addWidget(QLabel("Mode"), 0, 0)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["Video", "Audio only"])
        self.mode_combo.currentTextChanged.connect(self._update_mode_controls)
        grid.addWidget(self.mode_combo, 0, 1)

        self.quality_label = QLabel("Video quality")
        grid.addWidget(self.quality_label, 1, 0)
        self.quality_combo = QComboBox()
        self.quality_combo.addItems([
            "Best available", "2160p (4K)", "1440p (2K)",
            "1080p", "720p", "480p", "360p",
        ])
        self.quality_combo.setCurrentText("1080p")
        grid.addWidget(self.quality_combo, 1, 1)

        self.container_label = QLabel("Container")
        grid.addWidget(self.container_label, 2, 0)
        self.container_combo = QComboBox()
        self.container_combo.addItems(["MP4", "MKV", "WEBM"])
        grid.addWidget(self.container_combo, 2, 1)

        self.audio_format_label = QLabel("Audio format")
        grid.addWidget(self.audio_format_label, 3, 0)
        self.audio_format_combo = QComboBox()
        self.audio_format_combo.addItems(["MP3", "M4A", "OPUS", "FLAC", "WAV"])
        grid.addWidget(self.audio_format_combo, 3, 1)

        self.audio_quality_label = QLabel("Audio quality (kbps)")
        grid.addWidget(self.audio_quality_label, 4, 0)
        self.audio_quality_combo = QComboBox()
        self.audio_quality_combo.addItems(["320", "256", "192", "128"])
        grid.addWidget(self.audio_quality_combo, 4, 1)
        return w

    def _playlist_widgets(self) -> QWidget:
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        self.playlist_check = QCheckBox("Download entire playlist")
        self.playlist_check.setChecked(True)
        grid.addWidget(self.playlist_check, 0, 0, 1, 2)

        grid.addWidget(QLabel("Start from item"), 1, 0)
        self.playlist_start = QSpinBox()
        self.playlist_start.setRange(1, 99999)
        self.playlist_start.setValue(1)
        grid.addWidget(self.playlist_start, 1, 1)

        grid.addWidget(QLabel("Maximum items"), 2, 0)
        self.playlist_limit = QSpinBox()
        self.playlist_limit.setRange(0, 99999)
        self.playlist_limit.setSpecialValueText("No limit")
        self.playlist_limit.setValue(0)
        grid.addWidget(self.playlist_limit, 2, 1)

        self.reverse_check = QCheckBox("Reverse order")
        grid.addWidget(self.reverse_check, 3, 0, 1, 2)
        return w

    def _advanced_widgets(self) -> QWidget:
        w = QWidget()
        grid = QGridLayout(w)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12)
        grid.setVerticalSpacing(8)

        self.sub_check = QCheckBox("Download & embed subtitles")
        grid.addWidget(self.sub_check, 0, 0, 1, 2)

        grid.addWidget(QLabel("Subtitle languages"), 1, 0)
        self.sub_langs = QLineEdit("en.*,en")
        self.sub_langs.setPlaceholderText("en.*,en,hi,es")
        grid.addWidget(self.sub_langs, 1, 1)

        self.thumb_check = QCheckBox("Save thumbnail")
        grid.addWidget(self.thumb_check, 2, 0, 1, 2)

        self.meta_check = QCheckBox("Save info JSON")
        grid.addWidget(self.meta_check, 3, 0, 1, 2)

        self.archive_check = QCheckBox("Skip already downloaded (recommended)")
        self.archive_check.setChecked(True)
        self.archive_check.setToolTip(
            "Keeps a private archive file so the same video is never downloaded twice."
        )
        grid.addWidget(self.archive_check, 4, 0, 1, 2)

        grid.addWidget(QLabel("Browser cookies"), 5, 0)
        self.browser_combo = QComboBox()
        # Auto is first and recommended
        browsers = ["Auto"] + [b.title() for b in BROWSER_PRIORITY] + ["None"]
        self.browser_combo.addItems(browsers)
        self.browser_combo.setCurrentText("Auto")
        self.browser_combo.setToolTip(
            "Auto = detect the best installed browser that has YouTube cookies.\n"
            "Choose a specific browser if Auto fails."
        )
        grid.addWidget(self.browser_combo, 5, 1)

        grid.addWidget(QLabel("Parallel fragments"), 6, 0)
        self.fragments_spin = QSpinBox()
        self.fragments_spin.setRange(1, 8)
        self.fragments_spin.setValue(4)
        self.fragments_spin.setToolTip("Higher = faster for large files, but more aggressive")
        grid.addWidget(self.fragments_spin, 6, 1)

        grid.addWidget(QLabel("Parallel downloads"), 7, 0)
        self.parallel_spin = QSpinBox()
        self.parallel_spin.setRange(1, 4)
        self.parallel_spin.setValue(2)
        self.parallel_spin.setToolTip("How many videos to download at the same time")
        grid.addWidget(self.parallel_spin, 7, 1)
        return w

    # ------------------------------------------------------------------ Styles
    def _apply_styles(self):
        dark = """
        QMainWindow, QWidget { background: #0c1017; color: #e8edf5;
            font-family: "Inter", "Segoe UI", "Noto Sans", sans-serif; font-size: 13px; }
        QFrame#Card { background: #141a24; border: 1px solid #252e3d; border-radius: 12px; }
        QFrame#StatCard { background: #0f141d; border: 1px solid #273143; border-radius: 9px; }
        QLabel#MainTitle { font-size: 28px; font-weight: 800; color: #fff; }
        QLabel#Subtitle, QLabel#Hint { color: #8d99aa; font-size: 12.5px; }
        QLabel#SectionTitle { color: #fff; font-size: 14.5px; font-weight: 700; }
        QLabel#CurrentTitle { color: #f8fafc; font-size: 15px; font-weight: 700; }
        QLabel#StatusLabel { color: #38bdf8; font-weight: 700; }
        QLabel#Badge { background: #25203b; color: #c4b5fd; border: 1px solid #493d73;
            border-radius: 8px; padding: 4px 9px; font-weight: 700; }
        QLabel#StatTitle { color: #8995a7; font-size: 11px; }
        QLabel#StatValue { color: #f8fafc; font-weight: 700; font-size: 13.5px; }
        QLineEdit, QComboBox, QSpinBox, QTextEdit {
            background: #0d121a; color: #f0f4fa; border: 1px solid #303a4b;
            border-radius: 8px; padding: 8px 10px; selection-background-color: #7c3aed; }
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QTextEdit:focus { border-color: #8b5cf6; }
        QComboBox::drop-down { border: none; width: 26px; }
        QComboBox QAbstractItemView { background: #141a24; color: #f0f4fa;
            border: 1px solid #303a4b; selection-background-color: #6d28d9; }
        QPushButton { border: none; border-radius: 8px; padding: 8px 14px; font-weight: 700; }
        QPushButton#PrimaryButton { background: #7c3aed; color: white; }
        QPushButton#PrimaryButton:hover { background: #8b5cf6; }
        QPushButton#PrimaryButton:pressed { background: #6d28d9; }
        QPushButton#SecondaryButton, QPushButton#SmallButton {
            background: #202938; color: #e7ecf4; border: 1px solid #344054; }
        QPushButton#SecondaryButton:hover, QPushButton#SmallButton:hover { background: #293548; }
        QPushButton#DangerButton { background: #4b1f2a; color: #fecdd3; border: 1px solid #7f3042; }
        QPushButton#DangerButton:hover { background: #692738; }
        QPushButton:disabled { background: #222936; color: #626d7d; border-color: #2e3745; }
        QProgressBar { background: #242c39; border: none; border-radius: 7px; text-align: center; color: #e2e8f0; }
        QProgressBar::chunk { background: #14b8a6; border-radius: 7px; }
        QCheckBox { spacing: 8px; }
        QCheckBox::indicator { width: 17px; height: 17px; border-radius: 4px;
            border: 1px solid #48556a; background: #0d121a; }
        QCheckBox::indicator:checked { background: #7c3aed; border-color: #8b5cf6; }
        QTableWidget { background: #0d121a; border: 1px solid #252e3d; border-radius: 8px;
            gridline-color: #1a2330; }
        QTableWidget::item { padding: 5px 7px; }
        QTableWidget::item:selected { background: #123b49; }
        QHeaderView::section { background: #141a24; padding: 6px 8px; border: none;
            border-bottom: 1px solid #252e3d; font-weight: 700; color: #8d99aa; }
        QStatusBar { color: #8d99aa; background: #0c1017; }
        QScrollBar:vertical { background: transparent; width: 9px; margin: 2px; }
        QScrollBar::handle:vertical { background: #364154; border-radius: 4px; min-height: 28px; }
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
        QSplitter::handle { background: #252e3d; height: 2px; }
        """

        light = """
        QMainWindow, QWidget { background: #f3f5f9; color: #1b2430;
            font-family: "Inter", "Segoe UI", "Noto Sans", sans-serif; font-size: 13px; }
        QFrame#Card { background: #ffffff; border: 1px solid #dce2eb; border-radius: 12px; }
        QFrame#StatCard { background: #f7f8fb; border: 1px solid #dce2eb; border-radius: 9px; }
        QLabel#MainTitle { font-size: 28px; font-weight: 800; color: #141922; }
        QLabel#Subtitle, QLabel#Hint, QLabel#StatTitle { color: #687386; }
        QLabel#SectionTitle, QLabel#CurrentTitle, QLabel#StatValue { color: #141922; font-weight: 700; }
        QLabel#SectionTitle { font-size: 14.5px; }
        QLabel#CurrentTitle { font-size: 15px; }
        QLabel#StatusLabel { color: #0284c7; font-weight: 700; }
        QLabel#Badge { background: #ede9fe; color: #6d28d9; border: 1px solid #c4b5fd;
            border-radius: 8px; padding: 4px 9px; font-weight: 700; }
        QLineEdit, QComboBox, QSpinBox, QTextEdit {
            background: #fafbfc; color: #1b2430; border: 1px solid #cbd3df;
            border-radius: 8px; padding: 8px 10px; selection-background-color: #8b5cf6; }
        QLineEdit:focus, QComboBox:focus, QSpinBox:focus, QTextEdit:focus { border-color: #7c3aed; }
        QComboBox QAbstractItemView { background: white; color: #1b2430;
            selection-background-color: #ede9fe; }
        QPushButton { border: none; border-radius: 8px; padding: 8px 14px; font-weight: 700; }
        QPushButton#PrimaryButton { background: #7c3aed; color: white; }
        QPushButton#PrimaryButton:hover { background: #8b5cf6; }
        QPushButton#SecondaryButton, QPushButton#SmallButton {
            background: #eef1f6; color: #273244; border: 1px solid #d2d9e4; }
        QPushButton#DangerButton { background: #fee2e2; color: #991b1b; border: 1px solid #fecaca; }
        QPushButton:disabled { background: #e5e7eb; color: #9ca3af; }
        QProgressBar { background: #e4e7ec; border: none; border-radius: 7px; text-align: center; }
        QProgressBar::chunk { background: #0d9488; border-radius: 7px; }
        QCheckBox::indicator { width: 17px; height: 17px; border-radius: 4px;
            border: 1px solid #aeb8c7; background: white; }
        QCheckBox::indicator:checked { background: #7c3aed; border-color: #7c3aed; }
        QTableWidget { background: #fff; border: 1px solid #dce2eb; border-radius: 8px; }
        QTableWidget::item:selected { background: #ccfbf1; }
        QHeaderView::section { background: #f7f8fb; padding: 6px 8px; border: none;
            border-bottom: 1px solid #dce2eb; font-weight: 700; color: #687386; }
        QStatusBar { color: #687386; background: #f3f5f9; }
        QSplitter::handle { background: #dce2eb; height: 2px; }
        """

        is_light = self.settings.value("light_theme", False, type=bool)
        self.theme_btn.blockSignals(True)
        self.theme_btn.setChecked(is_light)
        self.theme_btn.setText("☾  Dark Mode" if is_light else "☀  Light Mode")
        self.theme_btn.blockSignals(False)
        self.setStyleSheet(light if is_light else dark)

    def _toggle_theme(self, checked: bool):
        self.settings.setValue("light_theme", checked)
        self._apply_styles()

    # ------------------------------------------------------------------ Settings persistence
    def _load_settings(self):
        self.output_input.setText(self.settings.value("output_directory", DEFAULT_DOWNLOAD_DIR))
        self.mode_combo.setCurrentText(self.settings.value("mode", "Video"))
        self.quality_combo.setCurrentText(self.settings.value("quality", "1080p"))
        self.container_combo.setCurrentText(self.settings.value("container", "MP4"))
        self.audio_format_combo.setCurrentText(self.settings.value("audio_format", "MP3"))
        self.audio_quality_combo.setCurrentText(self.settings.value("audio_quality", "320"))
        browser = self.settings.value("browser", "Auto")
        idx = self.browser_combo.findText(browser)
        self.browser_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self.fragments_spin.setValue(self.settings.value("fragments", 4, type=int))
        self.parallel_spin.setValue(self.settings.value("parallel_downloads", 2, type=int))
        self.archive_check.setChecked(self.settings.value("archive", True, type=bool))

    def _save_settings(self):
        self.settings.setValue("output_directory", self.output_input.text().strip())
        self.settings.setValue("mode", self.mode_combo.currentText())
        self.settings.setValue("quality", self.quality_combo.currentText())
        self.settings.setValue("container", self.container_combo.currentText())
        self.settings.setValue("audio_format", self.audio_format_combo.currentText())
        self.settings.setValue("audio_quality", self.audio_quality_combo.currentText())
        self.settings.setValue("browser", self.browser_combo.currentText())
        self.settings.setValue("fragments", self.fragments_spin.value())
        self.settings.setValue("parallel_downloads", self.parallel_spin.value())
        self.settings.setValue("archive", self.archive_check.isChecked())

    # ------------------------------------------------------------------ Helpers
    def _show_settings(self):
        self.settings_dialog.exec()

    def _update_mode_controls(self):
        audio = self.mode_combo.currentText() == "Audio only"
        for w in (self.quality_label, self.quality_combo,
                  self.container_label, self.container_combo):
            w.setVisible(not audio)
        for w in (self.audio_format_label, self.audio_format_combo,
                  self.audio_quality_label, self.audio_quality_combo):
            w.setVisible(audio)

    def _update_url_state(self):
        urls = [ln.strip() for ln in self.url_input.toPlainText().splitlines() if ln.strip()]
        valid = bool(urls) and all(u.startswith(("http://", "https://")) for u in urls)

        if len(urls) > 1:
            self.url_hint.setText(
                f"{len(urls)} links detected → will be queued with parallel downloads."
            )
        elif urls and "list=RD" in urls[0]:
            self.url_hint.setText(
                "YouTube Mix detected (dynamic). Default limit of 20 items applied."
            )
            if self.playlist_limit.value() == 0 and not self.mix_limit_applied:
                self.playlist_limit.setValue(20)
                self.mix_limit_applied = True
        elif urls and "list=" in urls[0]:
            self.url_hint.setText(
                "Playlist detected. Keep “Download entire playlist” enabled for all items."
            )
        elif valid:
            self.url_hint.setText("Single video URL ready.")
        else:
            self.url_hint.setText("Paste complete URLs starting with https://")

        self.download_btn.setEnabled(valid)

    def _paste_url(self):
        clip = QApplication.clipboard()
        text = clip.text().strip() if clip else ""
        if text:
            existing = self.url_input.toPlainText().strip()
            self.url_input.setPlainText(f"{existing}\n{text}" if existing else text)

    def _select_folder(self):
        d = QFileDialog.getExistingDirectory(
            self, "Select download folder",
            self.output_input.text().strip() or DEFAULT_DOWNLOAD_DIR,
        )
        if d:
            self.output_input.setText(d)

    def _open_folder(self):
        path = Path(self.output_input.text().strip() or DEFAULT_DOWNLOAD_DIR)
        path.mkdir(parents=True, exist_ok=True)
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))

    def _filter_queue(self, q: str):
        self.queue_widget.set_filter(q)

    def _clear_finished(self):
        for row in range(self.queue_widget.table.rowCount() - 1, -1, -1):
            item = self.queue_widget.table.item(row, 0)
            if item and item.text() in {"Completed", "Failed", "Cancelled", "Skipped"}:
                self.queue_widget.table.removeRow(row)

    def _retry_failed(self):
        if self.worker or not self.retry_urls:
            return
        self.url_input.setPlainText("\n".join(self.retry_urls))
        self.start_download()

    # ------------------------------------------------------------------ Download control
    def collect_options(self) -> dict:
        return {
            "urls": [ln.strip() for ln in self.url_input.toPlainText().splitlines() if ln.strip()],
            "output_directory": self.output_input.text().strip() or DEFAULT_DOWNLOAD_DIR,
            "audio_only": self.mode_combo.currentText() == "Audio only",
            "quality": self.quality_combo.currentText(),
            "container": self.container_combo.currentText(),
            "audio_format": self.audio_format_combo.currentText(),
            "audio_quality": self.audio_quality_combo.currentText(),
            "playlist_enabled": self.playlist_check.isChecked(),
            "playlist_start": self.playlist_start.value(),
            "playlist_limit": self.playlist_limit.value(),
            "reverse_playlist": self.reverse_check.isChecked(),
            "subtitles": self.sub_check.isChecked(),
            "subtitle_languages": self.sub_langs.text().strip() or "en.*,en",
            "thumbnail": self.thumb_check.isChecked(),
            "metadata_json": self.meta_check.isChecked(),
            "archive": self.archive_check.isChecked(),
            "browser": self.browser_combo.currentText(),
            "concurrent_fragments": self.fragments_spin.value(),
            "parallel_downloads": self.parallel_spin.value(),
        }

    def validate_options(self, opts: dict) -> bool:
        if not opts["urls"]:
            QMessageBox.warning(self, "No URL", "Enter at least one complete video or playlist URL.")
            return False
        if any(not u.startswith(("http://", "https://")) for u in opts["urls"]):
            QMessageBox.warning(self, "Invalid URL", "Every line must start with http:// or https://")
            return False

        if not shutil.which("yt-dlp") and not (Path(sys.executable).parent / "yt-dlp").is_file():
            QMessageBox.critical(
                self, "yt-dlp missing",
                "yt-dlp is not installed.\n\n"
                "Install it with:\npython -m pip install -U \"yt-dlp[default]\"",
            )
            return False

        if shutil.which("ffmpeg") is None:
            r = QMessageBox.question(
                self, "FFmpeg not found",
                "FFmpeg is required to merge high-quality video + audio streams.\n\n"
                "Continue anyway? (audio-only mode still works)",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                return False

        try:
            Path(opts["output_directory"]).mkdir(parents=True, exist_ok=True)
        except OSError as e:
            QMessageBox.critical(self, "Folder error", f"Cannot create download folder:\n{e}")
            return False
        return True

    def start_download(self):
        opts = self.collect_options()
        if not self.validate_options(opts):
            return

        # If already running, just append
        if self.worker is not None:
            self.worker.add_urls(opts["urls"])
            self.url_input.clear()
            self.status_label.setText(f"Added {len(opts['urls'])} job(s) to running queue")
            self.detail_label.setText("New links will use current settings.")
            return

        # YouTube Mix safety
        if (len(opts["urls"]) == 1 and "list=RD" in opts["urls"][0]
                and opts["playlist_limit"] == 0):
            r = QMessageBox.question(
                self, "Dynamic Mix",
                "This is a YouTube Mix (can be very long).\n\n"
                "Download without a limit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                self.playlist_limit.setFocus()
                return

        self._save_settings()
        self.retry_urls.clear()
        self.retry_btn.setEnabled(False)

        n = len(opts["urls"])
        self.progress_bar.setValue(0)
        self.status_label.setText("Starting…")
        self.current_title.setText(f"Preparing {n} job(s)…")
        self.item_counter.setText(f"0 / {n}")
        self.detail_label.setText("Connecting…")
        self.speed_card.set_value("—")
        self.eta_card.set_value("—")
        self.size_card.set_value("—")
        self.log_output.clear()
        self.cancel_btn.setEnabled(True)
        self.url_input.clear()

        self.thread = QThread(self)
        self.worker = DownloadWorker(opts)
        self.worker.moveToThread(self.thread)

        self.thread.started.connect(self.worker.run)

        # Signals
        self.worker.progress.connect(self.progress_bar.setValue)
        self.worker.status.connect(self.status_label.setText)
        self.worker.details.connect(self.detail_label.setText)
        self.worker.current_item.connect(self.current_title.setText)
        self.worker.item_counter.connect(self.item_counter.setText)
        self.worker.queue_progress.connect(self._on_queue_progress)
        self.worker.aggregate_stats.connect(self._on_aggregate)
        self.worker.log.connect(self._append_log)
        self.worker.job_added.connect(self.queue_widget.add_job)
        self.worker.job_updated.connect(self.queue_widget.update_job)
        self.worker.completed.connect(self._on_completed)
        self.worker.failed.connect(self._on_failed)
        self.worker.cancelled.connect(self._on_cancelled)
        self.worker.failed_urls.connect(self._set_retry_urls)

        for sig in (self.worker.completed, self.worker.failed, self.worker.cancelled):
            sig.connect(self.thread.quit)

        self.thread.finished.connect(self._cleanup)
        self.thread.start()

    def cancel_download(self):
        if not self.worker:
            return
        r = QMessageBox.question(
            self, "Cancel",
            "Stop all active downloads?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if r == QMessageBox.StandardButton.Yes:
            self.cancel_btn.setEnabled(False)
            self.status_label.setText("Cancelling…")
            self.detail_label.setText("Stopping processes…")
            self.worker.request_cancel()

    def _on_queue_progress(self, completed: int, failed: int, active: int, total: int):
        done = completed + failed
        self.item_counter.setText(f"{done}/{total}  •  {active} active  •  {failed} failed")

    def _on_aggregate(self, size: str, speed: str, eta: str):
        self.speed_card.set_value(speed)
        self.eta_card.set_value(eta)
        self.size_card.set_value(size)

    def _append_log(self, text: str):
        ts = time.strftime("%H:%M:%S")
        self.log_output.append(f"[{ts}] {text}")
        sb = self.log_output.verticalScrollBar()
        if sb:
            sb.setValue(sb.maximum())

    def _on_completed(self, folder: str):
        self.status_label.setText("Completed")
        self.item_counter.setText("Finished")
        self.detail_label.setText(f"Saved in: {folder}")
        self.speed_card.set_value("Done")
        self.eta_card.set_value("00:00")
        QMessageBox.information(
            self, "Done",
            f"Download finished successfully.\n\nFiles are in:\n{folder}",
        )

    def _on_failed(self, msg: str):
        self.status_label.setText("Finished with errors")
        self.detail_label.setText(msg.split("\n")[0][:120])
        QMessageBox.critical(self, "Download problems", msg)

    def _set_retry_urls(self, urls: list):
        self.retry_urls = list(dict.fromkeys(urls))
        self.retry_btn.setEnabled(bool(self.retry_urls))

    def _on_cancelled(self):
        self.status_label.setText("Cancelled")
        self.item_counter.setText("Stopped")
        self.detail_label.setText("Cancelled. Partial files can usually be resumed later.")

    def _cleanup(self):
        if self.worker:
            self.worker.deleteLater()
        if self.thread:
            self.thread.deleteLater()
        self.worker = None
        self.thread = None
        self.cancel_btn.setEnabled(False)
        self._update_url_state()

    def closeEvent(self, event):
        if self.worker and self.thread:
            r = QMessageBox.question(
                self, "Download running",
                "A download is still active. Stop it and quit?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if r != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.worker.request_cancel()
            self.thread.quit()
            self.thread.wait(4000)
        self._save_settings()
        event.accept()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    app = QApplication(sys.argv)
    app.setApplicationName(APP_NAME)
    app.setOrganizationName(ORGANIZATION)
    app.setStyle("Fusion")
    window = DownloaderWindow()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
