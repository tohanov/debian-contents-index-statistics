"""
Test module for package_statistics.

Contains unit tests for PackageStatistics methods including:
- Fetching architecture options with mocked HTTP responses.
- Parsing a sample contents index file and verifying package counts.
- Displaying package statistics and validating formatted output.
"""

import multiprocessing
import tempfile
from textwrap import dedent
from unittest.mock import ANY, Mock, patch

from pytest import CaptureFixture

from package_statistics import Any, PackageStatistics, Path, display_statistics


@patch("httpx.get")
def test_get_architecture_options(mock_get: Mock):
    """
    Test retrieval of available architecture options from a mocked HTTP response.

    Asserts the returned architectures tuple matches expected values and that
    the HTTP GET request was called with correct URL and parameters.
    """

    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.text = """
        <body>
        <h1>Index of /debian/dists/stable/main/</h1><hr><pre><a href="../">../</a>
        <a href="binary-all/">binary-all/</a>                                        09-Aug-2025 11:00                   -
        <a href="binary-amd64/">binary-amd64/</a>                                      09-Aug-2025 11:00                   -
        <a href="binary-arm64/">binary-arm64/</a>                                      09-Aug-2025 11:00                   -
        <a href="by-hash/">by-hash/</a>                                           10-Jun-2023 20:42                   -
        <a href="debian-installer/">debian-installer/</a>                                  09-Jun-2025 12:13                   -
        <a href="dep11/">dep11/</a>                                             09-Aug-2025 11:00                   -
        <a href="i18n/">i18n/</a>                                              09-Aug-2025 11:00                   -
        <a href="installer-amd64/">installer-amd64/</a>                                   09-Aug-2025 08:43                   -
        <a href="installer-arm64/">installer-arm64/</a>                                   09-Aug-2025 08:43                   -
        <a href="source/">source/</a>                                            09-Aug-2025 11:00                   -
        <a href="Contents-all.gz">Contents-all.gz</a>                                    08-Aug-2025 14:01            37587290
        <a href="Contents-amd64.gz">Contents-amd64.gz</a>                                  08-Aug-2025 13:59            12395893
        <a href="Contents-arm64.gz">Contents-arm64.gz</a>                                  08-Aug-2025 13:59            12184720
        <a href="Contents-udeb-all.gz">Contents-udeb-all.gz</a>                               09-Jun-2025 01:59               13790
        <a href="Contents-udeb-amd64.gz">Contents-udeb-amd64.gz</a>                             25-Jul-2025 13:59               30896
        <a href="Contents-udeb-arm64.gz">Contents-udeb-arm64.gz</a>                             25-Jul-2025 13:59               42752
        </pre><hr>
        </body>
    """
    mock_get.return_value = mock_response

    url = "http://example.com"
    architectures = PackageStatistics(mirror=url).get_architecture_options()
    assert architectures == (
        "all",
        "amd64",
        "arm64",
        "udeb-all",
        "udeb-amd64",
        "udeb-arm64",
    )
    mock_get.assert_called_once_with(url, timeout=ANY, follow_redirects=ANY)


def test_parse_contents_index():
    """
    Test parsing of a simple contents index file.
    """

    multiprocessing.set_start_method("spawn", force=True)

    with tempfile.NamedTemporaryFile("w+", delete=True) as temp_file:
        temp_file.write(
            dedent(
                """
                free form text
                FILE LOCATION
                file1 a,b
                file2 b,c
                """
            )
        )
        temp_file.flush()

        histogram = PackageStatistics("").parse_contents_index(Path(temp_file.name))

        assert histogram == {b"b": 2, b"c": 1, b"a": 1}


def test_display_statistics(capsys: CaptureFixture[Any]):
    """
    Test display_statistics formatting output with different package lengths and counts.
    """

    # test index column width
    display_statistics([("a", 2), *(("bb", 1) for _ in range(100))])
    output = capsys.readouterr().out
    assert "  1. a     2 files" == output.partition("\n")[0]

    # test packages column width
    display_statistics([("a", 2), ("bb", 1)])
    output = capsys.readouterr().out
    assert (
        dedent(
            """\
            1. a     2 files
            2. bb    1 files
            """
        )
        == output
    )

    # test file count column width
    display_statistics([("a", 1234), ("b", 1)])
    output = capsys.readouterr().out
    assert (
        dedent(
            """\
            1. a    1,234 files
            2. b        1 files
            """
        )
        == output
    )
