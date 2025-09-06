#!/usr/bin/env python3

import gzip
import json
import logging
import math
import re
from argparse import ArgumentError, ArgumentParser, Namespace
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from functools import reduce
from multiprocessing import Queue, cpu_count
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

import httpx
import requests
from bs4 import BeautifulSoup
from bs4.filter import SoupStrainer
from tqdm import tqdm


class PackageStatistics:
    _a_element_filter = SoupStrainer("a")
    _contents_index_link_pattern: re.Pattern = re.compile(
        r"^Contents-(?P<architecture>[^\.]+).gz$"
    )
    _table_headers_pattern = re.compile(rb"\s*FILE\s+LOCATION")
    _table_row_pattern = re.compile(rb".+\s+(?P<packages>[^,\s]+(?:,[^,\s]+)*)")
    _progress_bar_format = "{l_bar}{bar} | Elapsed: {elapsed} | Remaining: {remaining}"
    _progress_spinner_format = "{l_bar} ... | Elapsed: {elapsed}"
    _workers_count = min(32, 2 * (cpu_count() * 2 if cpu_count() is not None else 1))
    _cache_directory = Path.cwd() / f".{Path(__file__).stem}_cache"
    _cache_TTL = timedelta(hours=12)
    _log_format = (
        "[%(asctime)s] %(levelname)s %(name)s %(filename)s:%(lineno)d - %(message)s"
    )

    def __init__(
        self, mirror: str, log_level: Optional[str] = None, disable_progress_bar=True
    ) -> None:
        self._logger = logging.getLogger("package_statistics")
        if log_level is not None:
            self._logger.setLevel(log_level)
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter(self._log_format))
            self._logger.addHandler(handler)

        else:
            self._logger.disabled = True

        self._disable_progress_bar = disable_progress_bar
        self.mirror_link = mirror.rstrip("/")

    def read_cached_results(
        self, architecture: str
    ) -> Optional[tuple[tuple[str, int], ...]]:
        parsed = urlparse(self.mirror_link)
        safe_directory_name = (
            (parsed.netloc + parsed.path).replace("/", "_").replace(":", "_")
        )
        cached_result_path = (
            self._cache_directory / Path(safe_directory_name) / architecture
        ).with_suffix(".json")

        if cached_result_path.is_file():
            self._logger.debug(f"Found cache {cached_result_path}")
            with cached_result_path.open() as cached_results_file:

                cached_resutls = json.load(cached_results_file)
                if (
                    datetime.now() - datetime.fromisoformat(cached_resutls["timestamp"])
                    < self._cache_TTL
                ):
                    return cached_resutls["results"]

                self._logger.debug(f"Cache is too old")
        else:
            self._logger.debug(f"Cache not found")

        return None

    def cache_results(self, architecture: str, results: tuple[tuple[str, int], ...]):
        cached_results = {
            "timestamp": datetime.now().isoformat(),
            "results": results,
        }

        parsed = urlparse(self.mirror_link)
        safe_directory_name = (
            (parsed.netloc + parsed.path).replace("/", "_").replace(":", "_")
        )
        cached_results_path = (
            self._cache_directory / Path(safe_directory_name) / architecture
        ).with_suffix(".json")

        cached_results_path.parent.mkdir(exist_ok=True, parents=True)

        self._logger.debug(f"Attempting to cache results to {cached_results_path}")

        with cached_results_path.open("w") as cached_results_file:
            json.dump(cached_results, cached_results_file)

    def get_top_packages(
        self, architecture: str, N: int = 10, ignore_cache: bool = False
    ) -> tuple[tuple[str, int], ...]:
        if (
            not ignore_cache
            and (cached_results := self.read_cached_results(architecture)) is not None
        ):
            return cached_results

        available_architectures = self.get_architecture_options()

        if architecture not in available_architectures:
            raise ValueError(
                f"Requested architecture '{architecture}'"
                f" isn't in the available options: {available_architectures}"
            )

        contents_index_name = Path(f"Contents-{architecture}")
        archived_contents_index_name = contents_index_name.with_suffix(".gz")

        self.download_mirror_file(
            archived_contents_index_name,
            threads_count=self._workers_count,
        )

        self._decompress_gzip_archive(archived_contents_index_name, contents_index_name)

        package_files_histogram = self.parse_contents_index(
            contents_index_name, processes_count=self._workers_count
        )

        results = package_files_histogram.most_common(packages_count)

        results = tuple(
            (package_name.decode(), files_counter)
            for package_name, files_counter in results
        )

        self.cache_results(architecture, results)

        return results

    def get_architecture_options(self) -> tuple[str]:
        response = requests.get(self.mirror_link)

        response.raise_for_status()

        html_parser = BeautifulSoup(
            response.text, "html.parser", parse_only=self._a_element_filter
        )
        contents_index_links = html_parser.find_all(
            "a", string=self._contents_index_link_pattern
        )

        architectures = tuple(
            self._contents_index_link_pattern.match(link.string)["architecture"]  # type: ignore
            for link in contents_index_links
        )

        self._logger.debug(f"{architectures = }")

        return architectures

    def _download_part(
        self,
        url: str,
        start: int,
        end: Optional[int],
        file_name: Path,
        progress_bar: tqdm,
    ) -> None:
        headers = {"Range": f"bytes={start}-{end or ''}"}

        with (
            httpx.Client(timeout=None) as client,
            client.stream("GET", url, headers=headers) as response,
        ):
            response.raise_for_status()

            with file_name.open("r+b") as downloaded_file:
                downloaded_file.seek(start)
                for chunk in response.iter_bytes(chunk_size=8192):
                    downloaded_file.write(chunk)
                    progress_bar.update(len(chunk))

                self._logger.debug(f"{end, downloaded_file.tell() = }")

    def _multithreaded_download(
        self,
        full_url: str,
        file_name: Path,
        file_size: int,
        threads_count: int,
        progress_bar: tqdm,
    ) -> None:
        part_size = math.ceil(file_size / threads_count)
        parts_metadata = tuple(
            (
                part_index * part_size,
                min((part_index + 1) * part_size - 1, file_size - 1),
            )
            for part_index in range(threads_count)
        )

        self._logger.debug(f"{parts_metadata = }")

        # preallocate file size on disk to avoid issues
        with file_name.open("wb") as downloaded_file:
            downloaded_file.truncate(file_size)

        # concurrently download different parts of the file, and concurrently write them to disk
        with ThreadPoolExecutor(max_workers=threads_count) as executor:
            wait(
                executor.submit(
                    self._download_part, full_url, start, end, file_name, progress_bar
                )
                for start, end in parts_metadata
            )

    def download_mirror_file(self, file_name: Path, threads_count: int = 4) -> None:
        full_url = f"{self.mirror_link}/{file_name}"

        with httpx.Client(timeout=None) as client:
            head_response = client.head(full_url)
            head_response.raise_for_status()

            file_size = head_response.headers.get("Content-Length")

        if file_size is not None:
            file_size = int(file_size)

            self._logger.debug(f"{file_size = }")

            progress_bar = tqdm(
                desc=f"Downloading {file_name}",
                total=file_size,
                bar_format=self._progress_bar_format,
                leave=False,
                disable=self._disable_progress_bar,
            )

            self._multithreaded_download(
                full_url, file_name, file_size, threads_count, progress_bar
            )
        else:
            progress_bar = tqdm(
                desc=f"Downloading {file_name}",
                bar_format=self._progress_spinner_format,
                leave=False,
                disable=self._disable_progress_bar,
            )

            self._download_part(full_url, 0, None, file_name, progress_bar)

    def _decompress_gzip_archive(
        self, archive_path: Path, target_file_path: Path
    ) -> None:
        with (
            gzip.open(archive_path, "rb") as compressed_file,
            target_file_path.open("wb") as uncompressed_file,
            tqdm(
                desc=f"Decompressing {archive_path}",
                bar_format=self._progress_spinner_format,
                leave=False,
                disable=self._disable_progress_bar,
            ) as progress_spinner,
        ):
            chunk_size_bytes = 1024 * 1024  # 1MiB

            while chunk := compressed_file.read(chunk_size_bytes):
                progress_spinner.update()
                uncompressed_file.write(chunk)

    def _worker_queue_initializer(self, _progress_bar_queue: Queue) -> None:
        global progress_bar_queue
        progress_bar_queue = _progress_bar_queue  # TODO check if better to use classmethod or static method

    def _parse_lines(
        self, start: int, end: int, contents_index_path: Path
    ) -> tuple[Counter, bool]:
        files_count_per_package = Counter()
        report_after_read = (end - start) // 10
        found_table_headers = False

        with contents_index_path.open("rb") as contents_index_file:
            contents_index_file.seek(start)
            current_offset = start
            parsed_bytes = 0

            while current_offset < end:
                line = contents_index_file.readline()
                parsed_bytes += len(line)
                current_offset += len(line)
                if parsed_bytes >= report_after_read:
                    progress_bar_queue.put(parsed_bytes)
                    parsed_bytes = 0

                if self._table_headers_pattern.match(line):
                    found_table_headers = True
                    self._logger.debug(
                        "Found the table headers."
                        f" Counter contents prior to reset: {files_count_per_package}"
                    )
                    files_count_per_package.clear()
                    break
                else:
                    if (matched := self._table_row_pattern.match(line)) is not None:
                        packages = matched["packages"].split(b",")
                        files_count_per_package.update(packages)

            while current_offset < end:
                line = contents_index_file.readline()
                parsed_bytes += len(line)
                current_offset += len(line)
                if parsed_bytes >= report_after_read:
                    progress_bar_queue.put(parsed_bytes)
                    parsed_bytes = 0

                if (matched := self._table_row_pattern.match(line)) is not None:
                    packages = matched["packages"].split(b",")
                    files_count_per_package.update(packages)

            progress_bar_queue.put(parsed_bytes)

        return files_count_per_package, found_table_headers

    def parse_contents_index(
        self, contents_index_path: Path, processes_count=4
    ) -> Counter[bytes]:
        file_size = contents_index_path.stat().st_size
        progress_bar_queue = Queue()

        with (
            contents_index_path.open("rb") as contents_index_file,
            tqdm(
                desc=f"Parsing {contents_index_path}",
                total=file_size,
                bar_format=self._progress_bar_format,
                leave=False,
                disable=self._disable_progress_bar,
            ) as progress_bar,
            ProcessPoolExecutor(
                max_workers=processes_count,
                initializer=self._worker_queue_initializer,
                initargs=(progress_bar_queue,),
            ) as executor,
        ):
            part_size = math.ceil(file_size / processes_count)
            part_offset_ranges = list()

            start = 0
            while start < file_size:
                end = min(start + part_size - 1, file_size - 1)
                contents_index_file.seek(end)
                end += len(contents_index_file.readline())
                part_offset_ranges.append((start, end))  # represents range [start, end)
                start = end

            self._logger.debug(f"{part_offset_ranges = }")

            contents_index_file.seek(0)

            futures = tuple(
                executor.submit(self._parse_lines, start, end, contents_index_path)
                for start, end in part_offset_ranges
            )

            total_parsed_bytes = 0
            while total_parsed_bytes < file_size:
                parsed_bytes: int = progress_bar_queue.get()
                total_parsed_bytes += parsed_bytes
                progress_bar.update(parsed_bytes)
            del progress_bar_queue

            files_count_per_package = Counter()
            for future in futures:
                part_files_counter, found_table_headers = future.result()
                if found_table_headers:
                    files_count_per_package.clear()
                files_count_per_package.update(part_files_counter)

            return files_count_per_package


def display_statistics(top_n_packages: tuple[tuple[str, int], ...]):
    index_column_width = math.ceil(math.log10(len(top_n_packages)))

    packages_column_width, file_count_column_width = reduce(
        lambda acc, pair: (
            max(len(pair[0]), acc[0]),
            max(math.log10(pair[1]), acc[1]),
        ),
        top_n_packages,
        (0, 0),
    )

    tab_size_in_spaces = 4
    packages_column_width += tab_size_in_spaces
    file_count_column_width = math.ceil(file_count_column_width)
    file_count_column_width += (
        file_count_column_width - 1
    ) // 3  # account for commas in representation

    for index, (package, files_count) in enumerate(top_n_packages, start=1):
        print(
            f"{index:>{index_column_width}}."
            f" {package:<{packages_column_width}}"
            f"{files_count:>{file_count_column_width},} files"
        )


def parse_command_line() -> Namespace:
    parser = ArgumentParser(
        description="A tool to get statistics of the top 10 packages that have the most files "
        "associated with them.",
    )

    parser.add_argument(
        "architecture",
        nargs="?",
        help="The architecture for which to analyze the Contents index file.",
    )
    parser.add_argument(
        "-m",
        "--mirror",
        default=r"http://ftp.uk.debian.org/debian/dists/stable/main/",
        help="The mirror url from which to retreive the data.",
    )
    parser.add_argument(
        "-f",
        "--force",
        action="store_true",
        help="Ignore cache if exists.",
    )
    parser.add_argument(
        "-o",
        "--options",
        action="store_true",
        help="List the available architecture options and quit.",
    )
    parser.add_argument(
        "-l",
        "--log-level",
        type=str.upper,
        choices=logging._nameToLevel.keys(),
        help="The logging level.",
    )

    arguments = parser.parse_args()

    if (arguments.architecture is None and arguments.options == False) or (
        arguments.architecture is not None and arguments.options == True
    ):
        raise ArgumentError(
            None,
            "Need to provide one of: the architecture argument or use the -o/--options switch.",
        )

    return arguments


if __name__ == "__main__":
    arguments = parse_command_line()

    statistics_tool = PackageStatistics(
        arguments.mirror, arguments.log_level, disable_progress_bar=False
    )

    if arguments.options:
        architecture_options = statistics_tool.get_architecture_options()

        print(f"Architectures available from mirror {arguments.mirror}:")
        print(", ".join(architecture_options))
    else:
        top_10_packages = statistics_tool.get_top_packages(
            arguments.architecture, 10, ignore_cache=arguments.force
        )

        display_statistics(top_10_packages)
