# Package Statistics tool

A Python command line tool to analyze Debian repositories' Contents Index files, displaying statistics of the top packages by number of associated files.


## How to Use
### Usage Documentation
```text
usage: package_statistics.py [architecture] [-h] [-m MIRROR] [-f] [-o] [-n N] [-l {CRITICAL,FATAL,ERROR,WARN,WARNING,INFO,DEBUG,NOTSET}]

A tool to get statistics of the top 10 packages that have the most files associated with them.

positional arguments:
  architecture          The architecture for which to analyze the Contents index file.

options:
  -h, --help            show this help message and exit
  -m MIRROR, --mirror MIRROR
                        The mirror url from which to retreive the data.
  -f, --force           Ignore cache if exists.
  -o, --options         List the available architecture options and quit.
  -n N                  Number of packages to list in the results.
  -l {CRITICAL,FATAL,ERROR,WARN,WARNING,INFO,DEBUG,NOTSET}, --log-level {CRITICAL,FATAL,ERROR,WARN,WARNING,INFO,DEBUG,NOTSET}
                        The logging level.
```

### Examples of commands
```shell
./package_statistics.py arm64
```
```shell
./package_statistics.py i386 -m http://ftp.uk.debian.org/debian/dists/stable/main/
```
```shell
./package_statistics.py amd64 -n 20 -m https://archive.ubuntu.com/ubuntu/dists/jammy/
```

### Example of output
```text
> ./package_statistics.py arm64
 1. devel/piglit                 54,424 files
 2. math/acl2-books              20,287 files
 3. science/esys-particle        18,127 files
 4. libdevel/libboost1.88-dev    16,001 files
 5. libdevel/libboost1.83-dev    15,663 files
 6. lisp/racket                  12,202 files
 7. libdevel/libstarpu-dev        9,652 files
 8. libdevel/libtorch-dev         8,673 files
 9. net/zoneminder                8,162 files
10. libdevel/paraview-dev         7,039 files
```


## Dependencies
Dependencies are listed in `requirements.txt`.
