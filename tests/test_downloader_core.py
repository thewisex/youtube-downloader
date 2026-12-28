#!/usr/bin/env python3

import importlib.util
import tempfile
import unittest
from pathlib import Path


MODULE_PATH = Path(__file__).parents[1] / "payloads_youtube_downloader.py"
spec = importlib.util.spec_from_file_location("payloads_youtube_downloader", MODULE_PATH)
module = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(module)


class DownloadWorkerTests(unittest.TestCase):
    def make_worker(self, urls):
        return module.DownloadWorker({
            "urls": urls,
            "output_directory": tempfile.mkdtemp(),
            "browser": "None",
            "quality": "Best available",
            "container": "MP4",
            "playlist_enabled": True,
            "parallel_downloads": 1,
            "concurrent_fragments": 1,
        })

    def test_appending_urls_creates_unique_jobs(self):
        worker = self.make_worker(["https://www.youtube.com/watch?v=one"])

        worker.add_urls([
            "https://www.youtube.com/playlist?list=two",
            "https://www.youtube.com/watch?v=three",
        ])

        self.assertEqual(len(worker.job_ids), 3)
        self.assertEqual(len(set(worker.job_ids)), 3)
        self.assertEqual(len(worker.options["urls"]), 3)
        self.assertEqual(worker.total_jobs, 3)

    def test_command_enables_ejs_and_javascript_runtime(self):
        worker = self.make_worker(["https://www.youtube.com/watch?v=one"])

        command = worker.build_command("https://www.youtube.com/watch?v=one")

        self.assertIn("--remote-components", command)
        self.assertIn("ejs:github", command)
        self.assertIn("--js-runtimes", command)
        self.assertTrue(any(runtime.startswith("node:") or runtime.startswith("deno:")
                            for runtime in command))

    def test_command_uses_download_archive_when_duplicate_detection_is_enabled(self):
        worker = self.make_worker(["https://www.youtube.com/watch?v=one"])
        worker.options["archive"] = True

        command = worker.build_command("https://www.youtube.com/watch?v=one")

        archive_index = command.index("--download-archive")
        self.assertTrue(command[archive_index + 1].endswith(".payloads-download-archive.txt"))

    def test_failed_url_list_excludes_completed_jobs(self):
        worker = self.make_worker([
            "https://www.youtube.com/watch?v=failed",
            "https://www.youtube.com/watch?v=completed",
        ])
        worker.jobs[worker.job_ids[0]].status = module.DownloadStatus.FAILED
        worker.jobs[worker.job_ids[1]].status = module.DownloadStatus.COMPLETED

        self.assertEqual(
            worker.get_failed_urls(),
            ["https://www.youtube.com/watch?v=failed"],
        )

    def test_aggregate_stats_sums_parallel_jobs(self):
        worker = self.make_worker([
            "https://www.youtube.com/watch?v=one",
            "https://www.youtube.com/watch?v=two",
        ])
        worker.jobs[worker.job_ids[0]].downloaded_bytes = 1024
        worker.jobs[worker.job_ids[0]].total_bytes_value = 4096
        worker.jobs[worker.job_ids[0]].speed_bytes = 512
        worker.jobs[worker.job_ids[1]].downloaded_bytes = 2048
        worker.jobs[worker.job_ids[1]].total_bytes_value = 8192
        worker.jobs[worker.job_ids[1]].speed_bytes = 1024
        values = []
        worker.aggregate_stats.connect(
            lambda size, speed, eta: values.append((size, speed, eta))
        )

        worker.emit_aggregate_stats()

        self.assertEqual(values, [("3.0 KB / 12.0 KB", "1.5 KB/s", "00:06")])

    def test_unknown_progress_values_are_accepted(self):
        worker = self.make_worker(["https://www.youtube.com/watch?v=one"])
        progress_lines = []
        worker.progress.connect(progress_lines.append)

        worker.parse_output("NA|NA|NA|NA|NA|1|1|Preparing", worker.job_ids[0])

        self.assertEqual(progress_lines, [0])


if __name__ == "__main__":
    unittest.main()
