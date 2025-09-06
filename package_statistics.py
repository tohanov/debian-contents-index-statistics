#!/usr/bin/env python3
"""
PackageStatistics Module

Provides tools to download, cache, parse, and analyze package file data
from a remote mirror index across different architectures.

Includes functionality to:
- Retrieve and cache package file count statistics
- Obtain available architecture options from the mirror
- Download and decompress package index data concurrently with progress reporting
- Parse large contents index files efficiently with multiprocessing

Typical usage involves initializing `PackageStatistics` with a mirror URL,
then querying top packages or architecture options.
"""

import gzip
import heapq
import json
import logging
import math
import re
from argparse import (
    ArgumentDefaultsHelpFormatter,
    ArgumentError,
    ArgumentParser,
    ArgumentTypeError,
    Namespace,
)
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, wait
from datetime import datetime, timedelta
from functools import reduce
from multiprocessing import Queue, cpu_count
from pathlib import Path
from typing import Any, Optional, Union
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup
from bs4.filter import SoupStrainer
from tqdm import tqdm


class PackageStatistics:
    """
    Tool for downloading, parsing, caching, and analyzing package file data
    from a remote mirror index across various architectures.

    Attributes:
        _A_ELEMENT_FILTER (SoupStrainer): HTML filter for anchor tags.
        _CONTENTS_INDEX_LINK_PATTERN (Pattern): Regex pattern to match package content index files.
        _TABLE_HEADERS_PATTERN (Pattern): Regex to identify table header in content files.
        _TABLE_ROW_PATTERN (Pattern): Regex used to parse package rows.
        _PROGRESS_BAR_FORMAT (str): tqdm progress bar formatting string.
        _PROGRESS_SPINNER_FORMAT (str): tqdm spinner formatting string.
        _WORKERS_COUNT (int): Default number of worker threads/processes.
        _CACHE_DIRECTORY (Path): Directory for storing cached JSON results.
        _CACHE_TTL (timedelta): Cache validity duration.
        _LOG_FORMAT (str): Format string for logging output.
        _HTTP_REQUEST_TIMEOUTS (httpx.Timeout): Timeout configuration for HTTP requests.
    """

    _A_ELEMENT_FILTER = SoupStrainer("a")
    _CONTENTS_INDEX_LINK_PATTERN = re.compile(r"^Contents-(?P<architecture>[^\.]+).gz$")
    _TABLE_HEADERS_PATTERN = re.compile(rb"\s*FILE\s+LOCATION")
    _TABLE_ROW_PATTERN = re.compile(rb".+\s+(?P<packages>[^,\s]+(?:,[^,\s]+)*)")
    _PROGRESS_BAR_FORMAT = "{l_bar}{bar} | Elapsed: {elapsed} | Remaining: {remaining}"
    _PROGRESS_SPINNER_FORMAT = "{l_bar} ... | Elapsed: {elapsed}"
    _WORKERS_COUNT = min(32, 2 * cpu_count())
    _CACHE_DIRECTORY = Path.cwd() / f".{Path(__file__).stem}_cache"
    _CACHE_TTL = timedelta(hours=12)
    _LOG_FORMAT = (
        "[%(asctime)s] %(levelname)s %(name)s %(filename)s:%(lineno)d - %(message)s"
    )
    _HTTP_REQUEST_TIMEOUTS = httpx.Timeout(connect=3.0, read=10.0, write=10.0, pool=5.0)

    def __init__(
        self,
        mirror: str,
        log_level: Optional[str] = None,
        disable_progress_bar: bool = True,
    ) -> None:
        """
        Initialize PackageStatistics instance.

        Args:
            mirror (str): Base URL of the package mirror.
            log_level (Optional[str]): Logging level (e.g. "DEBUG", "INFO").
            disable_progress_bar (bool): Whether to disable progress bars.
        """

        self._logger = logging.getLogger("package_statistics")
        if log_level is not None:
            self._logger.setLevel(log_level)
            handler = logging.StreamHandler()
            handler.setFormatter(logging.Formatter(self._LOG_FORMAT))
            self._logger.addHandler(handler)

        else:
            self._logger.disabled = True

        self._disable_progress_bar = disable_progress_bar
        self.mirror_link = mirror.rstrip("/")

    def read_cached_results(self, architecture: str) -> Optional[list[tuple[int, str]]]:
        """
        Retrieve cached results for the specified architecture if cache
        exists and is not past its TTL.

        Args:
            architecture (str): Architecture identifier, e.g., 'amd64'.

        Returns:
            Optional[list[tuple[int, str]]]: Cached results as list of tuples of
            (negative file count, package name) if cache is present and fresh; otherwise None.
        """

        parsed = urlparse(self.mirror_link)
        safe_directory_name = (
            (parsed.netloc + parsed.path).replace("/", "_").replace(":", "_")
        )
        cached_result_path = (
            (self._CACHE_DIRECTORY / Path(safe_directory_name) / architecture)
            .with_suffix(".json")
            .with_suffix(".gz")
        )

        if cached_result_path.is_file():
            self._logger.debug("Found cache %s", cached_result_path)
            with gzip.open(
                cached_result_path, "rt", encoding="utf-8"
            ) as cached_results_file:

                cached_resutls = json.load(cached_results_file)
                if (
                    datetime.now() - datetime.fromisoformat(cached_resutls["timestamp"])
                    < self._CACHE_TTL
                ):
                    return cached_resutls["results"]

                self._logger.debug("Cache is too old")
        else:
            self._logger.debug("Cache not found")

        return None

    def cache_results(self, architecture: str, results: list[tuple[int, str]]):
        """
        Write computed package statistics to cache for reuse.

        Args:
            architecture (str): Architecture identifier used as the cache key.
            results (list[tuple[int, str]]): List of tuples representing package data
            (negative file count, package name) to be cached.

        """

        parsed = urlparse(self.mirror_link)
        safe_directory_name = (
            (parsed.netloc + parsed.path).replace("/", "_").replace(":", "_")
        )
        cached_results_path = (
            (self._CACHE_DIRECTORY / Path(safe_directory_name) / architecture)
            .with_suffix(".json")
            .with_suffix(".gz")
        )

        cached_results_path.parent.mkdir(exist_ok=True, parents=True)

        cached_results: dict[str, Union[str, list[tuple[int, str]]]] = {
            "timestamp": datetime.now().isoformat(),
            "results": results,
        }

        self._logger.debug("Attempting to cache results to %s", cached_results_path)

        with gzip.open(
            cached_results_path, "wt", encoding="utf-8"
        ) as cached_results_file:
            json.dump(cached_results, cached_results_file)

    def get_new_results(self, architecture: str) -> list[tuple[int, str]]:
        """
        Download, decompress, parse, and cache package file counts for the specified architecture.

        Args:
            architecture (str): The architecture for which to fetch new package file data.

        Returns:
            list[tuple[int, str]]: Heapified list of tuples containing negative file counts
            and package names.

        Raises:
            ValueError: If the architecture is not in the list of available architectures.
        """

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
            threads_count=self._WORKERS_COUNT,
        )

        self._decompress_gzip_archive(archived_contents_index_name, contents_index_name)

        package_files_histogram = self.parse_contents_index(
            contents_index_name, processes_count=self._WORKERS_COUNT
        )

        heap = list(
            (-files_counter, package_name.decode())
            for package_name, files_counter in package_files_histogram.items()
        )
        heapq.heapify(heap)

        self.cache_results(architecture, heap)

        return heap

    def get_top_packages(
        self, architecture: str, packages_count: int = 10, ignore_cache: bool = False
    ) -> list[tuple[str, int]]:
        """
        Compute and return the top packages by file count for the specified architecture.

        Args:
            architecture (str): Architecture to query.
            packages_count (int): Number of top packages to return.
            ignore_cache (bool): If True, ignores cached data.

        Returns:
            list[tuple[str, int]]: List of (package_name, file_count) tuples for the top packages.
        """

        if (
            not ignore_cache
            and (cached_results := self.read_cached_results(architecture)) is not None
        ):
            results = cached_results
        else:
            results = self.get_new_results(architecture)

        top_n_packages: list[tuple[str, int]] = list()
        for _ in range(packages_count):
            minus_files_counter, package_name = heapq.heappop(results)
            top_n_packages.append((package_name, -minus_files_counter))

        return top_n_packages

    def get_architecture_options(self) -> tuple[str, ...]:
        """
        Query the mirror to obtain the list of available package architectures.

        Returns:
            Tuple of architecture identifiers available on the mirror.
        """

        response = httpx.get(
            self.mirror_link, timeout=self._HTTP_REQUEST_TIMEOUTS, follow_redirects=True
        )

        response.raise_for_status()

        html_parser = BeautifulSoup(
            response.text, "html.parser", parse_only=self._A_ELEMENT_FILTER
        )
        contents_index_links = html_parser.find_all(
            "a", string=self._CONTENTS_INDEX_LINK_PATTERN
        )

        architectures: tuple[str, ...] = tuple(  # type: ignore
            self._CONTENTS_INDEX_LINK_PATTERN.match(link.string)["architecture"]  # type: ignore
            for link in contents_index_links
        )

        self._logger.debug("architectures = %s", architectures)

        return architectures

    def _download_part(
        self,
        client: httpx.Client,
        url: str,
        start: int,
        end: Optional[int],
        file_name: Path,
        progress_bar: Any,
    ) -> None:
        headers = {"Range": f"bytes={start}-{end or ''}"}

        with client.stream("GET", url, headers=headers) as response:
            response.raise_for_status()

            with file_name.open("r+b") as downloaded_file:
                downloaded_file.seek(start)
                for chunk in response.iter_bytes(chunk_size=8192):
                    downloaded_file.write(chunk)
                    progress_bar.update(len(chunk))

                if end is not None:
                    assert (
                        end == downloaded_file.tell() - 1
                    ), "Wrong cursor placement after writing the part"

    def _multithreaded_download(
        self,
        client: httpx.Client,
        full_url: str,
        file_name: Path,
        file_size: int,
        threads_count: int,
    ) -> None:
        part_size = math.ceil(file_size / threads_count)
        parts_metadata = tuple(
            (
                part_index * part_size,
                min((part_index + 1) * part_size - 1, file_size - 1),
            )
            for part_index in range(threads_count)
        )

        self._logger.debug("parts_metadata = %s", parts_metadata)

        # preallocate file size on disk to avoid issues
        with file_name.open("wb") as downloaded_file:
            downloaded_file.truncate(file_size)

        progress_bar = tqdm(
            desc=f"Downloading {file_name}",
            total=file_size,
            bar_format=self._PROGRESS_BAR_FORMAT,
            leave=False,
            disable=self._disable_progress_bar,
        )

        # concurrently download different parts of the file, and concurrently write them to disk
        with ThreadPoolExecutor(max_workers=threads_count) as executor:
            wait(
                executor.submit(
                    self._download_part,
                    client,
                    full_url,
                    start,
                    end,
                    file_name,
                    progress_bar,
                )
                for start, end in parts_metadata
            )

    def _single_threaded_download(
        self,
        client: httpx.Client,
        full_url: str,
        file_name: Path,
    ):
        progress_bar = tqdm(
            desc=f"Downloading {file_name}",
            bar_format=self._PROGRESS_SPINNER_FORMAT,
            leave=False,
            disable=self._disable_progress_bar,
        )

        self._download_part(client, full_url, 0, None, file_name, progress_bar)

    def download_mirror_file(self, file_name: Path, threads_count: int = 4) -> None:
        """
        Download a file from the configured mirror URL, using multiple threads if file size is
         known.

        Args:
            file_name (Path): The name of the file to download (relative to the mirror URL).
            threads_count (int, optional): Number of threads to use for concurrent download.
                Defaults to 4.

        Raises:
            httpx.HTTPStatusError: If the HTTP request fails (e.g., file not found).
        """

        full_url = f"{self.mirror_link}/{file_name}"

        with httpx.Client(
            timeout=self._HTTP_REQUEST_TIMEOUTS, follow_redirects=True
        ) as client:
            head_response = client.head(full_url)
            head_response.raise_for_status()

            file_size = head_response.headers.get("Content-Length")

            if file_size is not None:
                file_size = int(file_size)

                self._logger.debug("file_size = %s", file_size)

                self._multithreaded_download(
                    client, full_url, file_name, file_size, threads_count
                )
            else:
                self._logger.debug("File size is unknown.")

                self._single_threaded_download(client, full_url, file_name)

    def _decompress_gzip_archive(
        self, archive_path: Path, target_file_path: Path
    ) -> None:
        with (
            gzip.open(archive_path, "rb") as compressed_file,
            target_file_path.open("wb") as uncompressed_file,
            tqdm(
                desc=f"Decompressing {archive_path}",
                bar_format=self._PROGRESS_SPINNER_FORMAT,
                leave=False,
                disable=self._disable_progress_bar,
            ) as progress_spinner,
        ):
            chunk_size_bytes = 1024 * 1024  # 1MiB

            while chunk := compressed_file.read(chunk_size_bytes):
                progress_spinner.update()
                uncompressed_file.write(chunk)

    @classmethod
    def _worker_queue_initializer(cls, progress_bar_queue: Any) -> None:
        cls._progress_bar_queue = progress_bar_queue

    def _parse_lines(
        self, start: int, end: int, contents_index_path: Path
    ) -> tuple[Counter[bytes], bool]:
        files_count_per_package = Counter[bytes]()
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
                    self._progress_bar_queue.put(parsed_bytes)
                    parsed_bytes = 0

                if self._TABLE_HEADERS_PATTERN.match(line):
                    found_table_headers = True
                    self._logger.debug(
                        "Found the table headers. Counter contents prior to reset: %s",
                        files_count_per_package,
                    )
                    files_count_per_package.clear()
                    break
                else:
                    if (matched := self._TABLE_ROW_PATTERN.match(line)) is not None:
                        packages = matched["packages"].split(b",")
                        files_count_per_package.update(packages)

            while current_offset < end:
                line = contents_index_file.readline()
                parsed_bytes += len(line)
                current_offset += len(line)
                if parsed_bytes >= report_after_read:
                    self._progress_bar_queue.put(parsed_bytes)
                    parsed_bytes = 0

                if (matched := self._TABLE_ROW_PATTERN.match(line)) is not None:
                    packages = matched["packages"].split(b",")
                    files_count_per_package.update(packages)

            self._progress_bar_queue.put(parsed_bytes)

        return files_count_per_package, found_table_headers

    def parse_contents_index(
        self, contents_index_path: Path, processes_count: int = 4
    ) -> Counter[bytes]:
        """
        Parse a contents index file to count number of files associated with each package.

        Args:
            contents_index_path (Path): Path to the contents index file to parse.
            processes_count (int): Number of worker processes for parallel parsing.

        Returns:
            Counter[bytes]: A counter mapping package names (as bytes) to file occurrence counts.
        """

        file_size = contents_index_path.stat().st_size
        progress_bar_queue: Any = Queue()  # type: ignore

        with (
            contents_index_path.open("rb") as contents_index_file,
            tqdm(
                desc=f"Parsing {contents_index_path}",
                total=file_size,
                bar_format=self._PROGRESS_BAR_FORMAT,
                leave=False,
                disable=self._disable_progress_bar,
            ) as progress_bar,
            ProcessPoolExecutor(
                max_workers=processes_count,
                initializer=PackageStatistics._worker_queue_initializer,
                initargs=(progress_bar_queue,),
            ) as executor,
        ):
            part_size = math.ceil(file_size / processes_count)
            part_offset_ranges = list[tuple[int, int]]()

            start = 0
            while start < file_size:
                end = min(start + part_size - 1, file_size - 1)
                contents_index_file.seek(end)
                end += len(contents_index_file.readline())
                part_offset_ranges.append((start, end))  # represents range [start, end)
                start = end

            self._logger.debug("part_offset_ranges = %s", part_offset_ranges)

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

            files_count_per_package = Counter[bytes]()
            for future in futures:
                part_files_counter, found_table_headers = future.result()
                if found_table_headers:
                    files_count_per_package.clear()
                files_count_per_package.update(part_files_counter)

            return files_count_per_package


def display_statistics(top_n_packages: list[tuple[str, int]]):
    """
    Format and print the top package statistics.

    Args:
        top_n_packages (tuple[tuple[str, int], ...]): Top packages and their file counts.
    """

    index_column_width = math.ceil(math.log10(len(top_n_packages) + 1))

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


def positive_int(value: str) -> int:
    """
    Argparse type function that checks and converts command-line input to a positive integer.

    Args:
        value (str): The argument value as a string.

    Returns:
        int: The input value converted to a positive integer.

    Raises:
        argparse.ArgumentTypeError: If the input cannot be converted to int or is not positive.
    """
    ivalue = int(value)
    if ivalue <= 0:
        raise ArgumentTypeError(f"{value} is not a positive integer")
    return ivalue


def parse_command_line() -> Namespace:
    """
    Parse and validate command-line arguments.

    Returns:
        Namespace: Parsed command-line arguments.
    """

    parser = ArgumentParser(
        description="A tool to get statistics of the top 10 packages that have the most files "
        "associated with them.",
        formatter_class=ArgumentDefaultsHelpFormatter,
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
        "-n",
        type=positive_int,
        default=10,
        help="Number of packages to list in the results.",
    )
    parser.add_argument(
        "-l",
        "--log-level",
        type=str.upper,
        choices=logging.getLevelNamesMapping().keys(),
        help="The logging level.",
    )

    arguments = parser.parse_args()

    if arguments.architecture is None and arguments.options is False:
        raise ArgumentError(
            None,
            "Need to provide one of: the architecture argument or use the -o/--options switch.",
        )

    return arguments


def main() -> None:
    """
    Main program entry point — parse CLI arguments, fetch and print package stats.
    """

    arguments = parse_command_line()

    statistics_tool = PackageStatistics(
        arguments.mirror, arguments.log_level, disable_progress_bar=False
    )

    if arguments.options:
        architecture_options = statistics_tool.get_architecture_options()

        print(f"Architectures available from mirror {arguments.mirror}:")
        print(", ".join(architecture_options))
    else:
        top_packages = statistics_tool.get_top_packages(
            arguments.architecture, arguments.n, ignore_cache=arguments.force
        )

        display_statistics(top_packages)


if __name__ == "__main__":
    main()
