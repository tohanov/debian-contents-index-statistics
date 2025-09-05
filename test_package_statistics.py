import multiprocessing
import tempfile
from textwrap import dedent
from unittest.mock import Mock, patch

from package_statistics import *


@patch("requests.get")
def test_get_architecture_options(mock_get):
    mock_response = Mock()
    mock_response.status_code = 200
    mock_response.text = """
        <a href="../">../</a>
        <a href="Contents-all.gz">Contents-all.gz</a>                                    08-Aug-2025 14:01            37587290
        <a href="Contents-amd64.gz">Contents-amd64.gz</a>                                  08-Aug-2025 13:59            12395893
        <a href="Contents-i386.gz">Contents-i386.gz</a>                                   08-Aug-2025 13:59            11043442
        <a href="Contents-source.gz">Contents-source.gz</a>                                 07-Aug-2025 02:05            93457787
        <a href="Contents-udeb-all.gz">Contents-udeb-all.gz</a>                               09-Jun-2025 01:59               13790
        <a href="Contents-udeb-amd64.gz">Contents-udeb-amd64.gz</a>                             25-Jul-2025 13:59               30896
        <a href="Contents-udeb-arm64.gz">Contents-udeb-arm64.gz</a>                             25-Jul-2025 13:59               42752
        <a href="Contents-udeb-i386.gz">Contents-udeb-i386.gz</a>                              07-Jul-2025 14:02               21348
    """
    mock_get.return_value = mock_response

    url = "http://example.com"
    architectures = PackageStatistics(mirror=url).get_architecture_options()
    assert architectures == (
        "all",
        "amd64",
        "i386",
        "source",
        "udeb-all",
        "udeb-amd64",
        "udeb-arm64",
        "udeb-i386",
    )
    mock_get.assert_called_once_with(url)


def test_parse_contents_index():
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

        histogram = PackageStatistics("")._parse_contents_index(Path(temp_file.name))

        assert histogram == {b"b": 2, b"c": 1, b"a": 1}


def test_display_statistics(capsys):
    # test index column width
    display_statistics([(b"a", 2), *((b"bb", 1) for _ in range(100))])
    output = capsys.readouterr().out
    assert "  1. a     2 files" == output.partition("\n")[0]

    # test packages column width
    display_statistics([(b"a", 2), (b"bb", 1)])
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
    display_statistics([(b"a", 1234), (b"b", 1)])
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
