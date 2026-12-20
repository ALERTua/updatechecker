---
name: archives
description: Read this file before you change `process_archive`, `unzip_file`, `flatten` or the retries around the unzip.
metadata:
  type: project
---

- `process_archive` retries each exception of the unzip 4 times, 3 seconds apart, and calls `kill_if_locked` before each retry. The retries are for a file that a program locks. Find an error of the configuration or of the archive layout before the retry loop, log one warning and return. Otherwise the error costs 9 seconds and stops the program of the user.
- `unzip_file` extracts the members in parallel threads. If two members land on one path, the last write wins at random. Refuse such an archive before the extraction starts.
- On Windows, two paths that differ only in case are one file. Compare the destination paths with `casefold()`.
- `flatten` strips the top folder only when the archive has exactly one top-level folder. In other cases, it extracts the archive as it is.
