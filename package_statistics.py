#!/usr/bin/env python3

import gzip
import logging
import math
import re
from argparse import ArgumentParser
from collections import Counter

import requests
from bs4 import BeautifulSoup
from bs4.filter import SoupStrainer
from tqdm import tqdm


class PackageStatistics:
    def package_statistics(self, architecture: str, mirror: str, log_level: str):
        self.logger = logging.getLogger("package_statistics")

        if log_level is not None:
            self.logger.setLevel(log_level)
            self.logger.addHandler(logging.StreamHandler())
        else:
            self.logger.disabled = True

        architectures = self.get_architecture_options(mirror)

        self.logger.debug(f"{architectures = }")

        if architecture not in architectures:
            raise ValueError(
                f"Requested architecture '{architecture}'"
                f" isn't in the available options: {architectures}"
            )

        self.download_contents_file(mirror, architecture)
        self.decompress_contents_file(architecture)

        statistics = self.parse_contents_file(architecture)

        self.display_statistics(statistics)

    def get_architecture_options(self, mirror: str):
        response = requests.get(mirror)

        response.raise_for_status()

        element_filter = SoupStrainer("a")
        html_parser = BeautifulSoup(
            response.text, "html.parser", parse_only=element_filter
        )

        compiled_pattern: re.Pattern = re.compile(
            r"^Contents-(?P<architecture>[^-]+).gz$"
        )
        contents_index_links = html_parser.find_all("a", string=compiled_pattern)

        return tuple(
            compiled_pattern.match(link.string)[
                "architecture"
            ]  # might not need to extract the arch if can just compare to a constructed expected file name
            for link in contents_index_links
        )

    def download_contents_file(self, mirror: str, architecture: str):
        file_name = f"Contents-{architecture}.gz"
        full_link = f"{mirror}/{file_name}"

        with requests.get(full_link, stream=True) as response:
            response.raise_for_status()

            file_size = response.headers.get("Content-Length")
            # file_size = None
            chunk_size = 8192

            if file_size is not None:
                file_size = int(file_size)

                self.logger.debug(f"{file_size = }")

                iterator = tqdm(
                    iterable=response.iter_content(chunk_size=chunk_size),
                    desc=f"Downloading {file_name}",
                    total=math.ceil(file_size / chunk_size),
                    bar_format=(
                        "{l_bar}{bar} | Elapsed: {elapsed} | Remaining: {remaining}"
                    ),
                )
            else:
                iterator = tqdm(
                    iterable=response.iter_content(chunk_size=chunk_size),
                    desc=f"Downloading {file_name}",
                    bar_format="{l_bar} ... | Elapsed: {elapsed}",
                )

            with open(file_name, "wb") as f:
                for chunk in iterator:
                    if chunk:
                        f.write(chunk)

    def decompress_contents_file(self, architecture):
        with gzip.open(f"Contents-{architecture}.gz", "rb") as f_in:
            with open(f"Contents-{architecture}", "wb") as f_out:
                f_out.write(f_in.read())

    def parse_contents_file(self, architecture):
        with open(f"Contents-{architecture}") as contents_index_file:
            package_associated_files_count = Counter()
            headers_compiled_pattern = re.compile(r"\s*FILE\s+LOCATION")
            row_compiled_pattern = re.compile(
                r".+\s+(?P<packages>[^,\s]+(?:,.[^,\s]+)*)"
            )

            for line in contents_index_file:
                if headers_compiled_pattern.match(line) is not None:
                    self.logger.debug(
                        f"Hit the header. Before dropping the counter: {package_associated_files_count}"
                    )
                    package_associated_files_count = Counter()
                    self.logger.debug(
                        f"After dropping the counter: {package_associated_files_count}"
                    )
                    break
                if (matched := row_compiled_pattern.match(line)) is not None:
                    packages = matched["packages"].split(",")
                    package_associated_files_count.update(packages)
            else:
                return package_associated_files_count

            for line in contents_index_file:
                if (matched := row_compiled_pattern.match(line)) is not None:
                    packages = matched["packages"].split(",")
                    package_associated_files_count.update(packages)

            return package_associated_files_count

    def display_statistics(self, statistics):
        top_10 = statistics.most_common(10)

        self.logger.debug(f"{top_10 = }")

        first_column_width = 4 + max(len(package_name) for package_name, _ in top_10)

        for index, (package, associated_files_count) in enumerate(top_10, start=1):
            print(
                f"{index:>2}. {package:<{first_column_width}}{associated_files_count:,}"
            )


def parse_arguments():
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
    arguments = parse_arguments()

    statistics = PackageStatistics()
    statistics.package_statistics(**vars(arguments))
