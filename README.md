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


## Approach to solving the problem
### Root problem: parsing the format of the Contents Index file
The first thing I did was to read the [documentation of the Contents Index file format](https://wiki.debian.org/RepositoryFormat#A.22Contents.22_indices).
From the documentation I understood that there were 3 subproblems regarding parsing the file:
- Ignoring the potential free form text at the beginning of the file
- Parsing table rows to correctly distinguish between the file path and associated packages list (file paths might contain spaces, etc.)
- Associating packages with their files
#### Solving subproblem 3
Since in the statistics we are only concerned with <u>how many</u> files are associated with each package, it's solved by counting the number of rows on which each package name appears in the table. For this I used a hashmap-like object, mapping package name to counter of apperances.
#### Solving subproblem 2
To count the number of occurances of packages, we need to extract package names correctly from the table rows. This is solved in a fairly straightforward way using a regex pattern, to match any line that contains at least 2 strings separated by whitespace, capturing the last substring that doesn't include spaces. The captured substring is assumed to be the packages list. By itself this is problematic since could potentially match the aforementioned free-form text if it appears.
#### Solving subproblem 1
To ignore the free-form text I considered 2 solutions:
- Read the file from the end backwards, stopping upon encountering of the table headers "FILE LOCATION" or EOF if free-form text wasn't present. This might have resulted in cleaner code but would be less performant, since requires multiple seeks backwards.
- Read the file assuming everything matched is valid, unless encounter the aforementioned table headers. If encounter the table headers, assume everything up until then was freeform text, clear counters data structure and continue matching knowing that from then on everything matched is sure to be valid. This is the approach I implemented.

### Optimizations
#### Downloading the Contents Index file
With the straightforward approach to download the file, I noticed that it could take a while for it to load.
To make displaying the statistics faster I implemented the following improvements:
- Dividing the file into non-overlapping parts and using multiple threads to download and write the parts to disk simultaneously. Because of the GIL in python, only one thread in a process can execute at any given time, but since this is a scenario of being I/O-bound, this is not an issue.
- Caching the computed statistics locally to avoid spending time requesting information that most likely didn't change. Since over time information could change, the cache is timestamped and if its TTL expires, the data gets re-downloaded.
#### Parsing the Contents Index file
Same as with the downloading process, using a straightforward approach for this could be slow. To speed it I wanted to utilize concurrency. Since this operation is mainly CPU-bound, the GIL makes the multithreaded approach not work here, so I opted for multiple processes. 
I've encountered 2 problems with this approach:
- I had to parse whole lines but the split is done by dividing the file size in bytes between number of processes. I've solved this by aligning the ranges to end on newlines by reading a line from the end of ranges, and using tell() to reassign the end of the range. I've kept the parts non-overlapping by generating the ranges consecutively, with the start of each based on the end of the previous one.
- (edge case) Since in my approach to parsing the file, I've relied on detecting the table headers to be able to ignore the potential freeform text, it would be problematic if when splitting, the freeform text would end up in a different part than the table headers. I've solved this by making each process along with the results it collected, whether it encountered the table headers when parsing. I it did the results from earlier parts of the file can be ignored.


## Approach to development
### Process
- Throughout the process tracked ideas and tasks/subtasks alogn with their statuses.
  - This helped prioritize and reorder tasks.
- Initially outlined what it would take to get a basic working script.
- Created draft of function signatures to structure the code.
- Focused on getting a minimal working version before trying to optimize.
- Used IDE features and extensions to maintain code consistency and quality, and development speed:
  - Enforcement of best practices
  - Static type checking
  - Automatic code formatting
  - TODO and FIXME comments

### Intentions
- Tried to keep the code maintainable and developer friendly
  - Designed the code to be modular, parameterized and its parts decoupled
    - Followed separation of concerns by breaking down functionality into small, self-contained units.
    - Ensured the tool is importable and composable as a module.
  - Focused on reusability and testability.
  - Used clear, self-explanatory naming.
  - Used meaningful Git commit messages.
  - Used debug logs available via a command line switch.
  - Used meaningful exceptions and assertions to detect invalid program state.
  - Provided docstrings.
- Tried to keep the tool user-friendly:
  - Made sure the tool executed in feasible time.
  - Not hogging resources, downloading, writing and parsing in chunks.
  - Provided command line switches for convenient modification of functionality.
  - Provided progress updates in the form of progress bars, time estimates.

### Development Tools and Extensions Used
- Pylint
- Pylance
- Black formatter
- isort
- Dependi
- Todo Tree

## Time Spent
Approximately 6-7 hours of focused development time (excluding breaks). 
The task may have been slightly overengineered to prioritize code quality and maintainability.
