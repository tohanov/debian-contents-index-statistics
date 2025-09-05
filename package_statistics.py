#!/usr/bin/env python3

import gzip
import logging
import math
import re
from argparse import ArgumentParser, Namespace
from collections import Counter
from functools import reduce
from pathlib import Path
from typing import Optional

import requests
from bs4 import BeautifulSoup
from bs4.filter import SoupStrainer
from tqdm import tqdm


class PackageStatistics:
    _a_element_filter = SoupStrainer("a")
    _contents_index_link_pattern: re.Pattern = re.compile(
        r"^Contents-(?P<architecture>[^-]+).gz$"
    )
    _table_headers_pattern = re.compile(r"\s*FILE\s+LOCATION")
    _table_row_pattern = re.compile(r".+\s+(?P<packages>[^,\s]+(?:,[^,\s]+)*)")
    _progress_bar_format = "{l_bar}{bar} | Elapsed: {elapsed} | Remaining: {remaining}"
    _progress_spinner_format = "{l_bar} ... | Elapsed: {elapsed}"

    def __init__(self, mirror: str, log_level: Optional[str] = None) -> None:
        self._logger = logging.getLogger("package_statistics")
        if log_level is not None:
            self._logger.setLevel(log_level)
            self._logger.addHandler(logging.StreamHandler())
        else:
            self._logger.disabled = True

        self.mirror_link = mirror

    def get_top_packages(self, architecture: str, N: int = 10) -> list[tuple[str, int]]:
        available_architectures = self._get_architecture_options()

        if architecture not in available_architectures:
            raise ValueError(
                f"Requested architecture '{architecture}'"
                f" isn't in the available options: {available_architectures}"
            )

        contents_index_name = Path(f"Contents-{architecture}")
        archived_contents_index_name = contents_index_name.with_suffix(".gz")

        self._download_mirror_file(archived_contents_index_name)
        self._decompress_gzip_archive(
            archived_contents_index_name, contents_index_name
        )  # TODO maybe can read from compressed form, without creating a new file

        package_files_histogram = self._parse_contents_index(contents_index_name)

        return package_files_histogram.most_common(N)

    def _get_architecture_options(self) -> tuple:
        response = requests.get(self.mirror_link)

        response.raise_for_status()

        html_parser = BeautifulSoup(
            response.text, "html.parser", parse_only=self._a_element_filter
        )
        contents_index_links = html_parser.find_all(
            "a", string=self._contents_index_link_pattern
        )

        architectures = tuple(
            self._contents_index_link_pattern.match(link.string)["architecture"]
            for link in contents_index_links
        )

        self._logger.debug(f"{architectures = }")

        return architectures

    def _download_mirror_file(self, file_name: Path) -> None:
        full_link = f"{self.mirror_link}/{file_name}"

        with requests.get(full_link, stream=True) as response:
            response.raise_for_status()

            file_size = response.headers.get("Content-Length")
            chunk_size = 8192

            if file_size is not None:
                file_size = int(file_size)

                self._logger.debug(f"{file_size = }")

                chunk_iterator = tqdm(
                    iterable=response.iter_content(chunk_size=chunk_size),
                    desc=f"Downloading {file_name}",
                    total=math.ceil(file_size / chunk_size),
                    bar_format=self._progress_bar_format,
                    leave=False,
                )
            else:
                chunk_iterator = tqdm(
                    iterable=response.iter_content(chunk_size=chunk_size),
                    desc=f"Downloading {file_name}",
                    bar_format=self._progress_spinner_format,
                    leave=False,
                )

            with open(file_name, "wb") as f:
                for chunk in chunk_iterator:
                    if chunk:
                        f.write(chunk)

    def _decompress_gzip_archive(
        self, archive_path: Path, target_file_path: Path
    ) -> None:
        with (
            gzip.open(archive_path, "rb") as compressed_file,
            open(target_file_path, "wb") as uncompressed_file,
            tqdm(
                desc=f"Decompressing {archive_path}",
                bar_format=self._progress_spinner_format,
                leave=False,
            ) as progress_spinner,
        ):
            chunk_size = 1024 * 1024  # 1MiB

            while chunk := compressed_file.read(chunk_size):
                progress_spinner.update()
                uncompressed_file.write(chunk)

    def _parse_contents_index(self, contents_index_path: Path) -> Counter:
        file_size = contents_index_path.stat().st_size

        with (
            open(contents_index_path) as contents_index_file,
            tqdm(
                desc=f"Parsing {contents_index_path}",
                total=file_size,
                bar_format=self._progress_bar_format,
                leave=False,
            ) as progress_bar,
        ):
            package_associated_files_count = Counter()

            for line in contents_index_file:
                progress_bar.update(len(line.encode("utf-8")))

                if self._table_headers_pattern.match(line) is not None:
                    self._logger.debug(
                        "Found the table headers."
                        f" Counter contents prior to reset: {package_associated_files_count}"
                    )
                    package_associated_files_count = Counter()
                    break
                if (matched := self._table_row_pattern.match(line)) is not None:
                    packages = matched["packages"].split(",")
                    package_associated_files_count.update(packages)
            else:
                return package_associated_files_count

            for line in contents_index_file:
                progress_bar.update(len(line.encode("utf-8")))

                if (matched := self._table_row_pattern.match(line)) is not None:
                    packages = matched["packages"].split(",")
                    package_associated_files_count.update(packages)

            return package_associated_files_count


def display_statistics(top_n_packages: list[tuple[str, int]]):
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
    file_count_column_width += (file_count_column_width - 1) // 3  # account for commas

    for index, (package, files_count) in enumerate(top_n_packages, start=1):
        print(
            f"{index:>{index_column_width}}. {package:<{packages_column_width}}{files_count:>{file_count_column_width},} files"
        )


def parse_command_line() -> Namespace:
    parser = ArgumentParser(
        description="A tool to get statistics of the top 10 packages that have the most files "
        "associated with them.",
    )

    parser.add_argument(
        "architecture",
        help="The architecture for which to analyze the Contents index file.",
    )
    parser.add_argument(
        "-m",
        "--mirror",
        default=r"http://ftp.uk.debian.org/debian/dists/stable/main/",
        help="The mirror url from which to retreive the data.",
    )
    parser.add_argument(
        "-l",
        "--log-level",
        type=str.upper,
        choices=logging._nameToLevel.keys(),
        help="The logging level.",
    )

    return parser.parse_args()


if __name__ == "__main__":
    arguments = parse_command_line()

    statistics_tool = PackageStatistics(arguments.mirror, arguments.log_level)
    top_10_packages = statistics_tool.get_top_packages(arguments.architecture, 10)

    display_statistics(top_10_packages)
