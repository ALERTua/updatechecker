import fnmatch
import hashlib
import json
import os
import posixpath
import shutil
import zipfile
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import cache, partial
from pathlib import Path
from urllib.parse import urlparse

import psutil

from . import constants
from .downloader import HttpDownloader
from .logger import log

# Create a default HTTP downloader instance for utility functions
_http = HttpDownloader()
url_accessible = _http.url_accessible
url_to_filename = _http.url_to_filename
get_url_headers = _http.get_url_headers


def process_running(executable=None, exe_path=None, cmdline=None):
    """Returns a list of running processes matching the given criteria.

    :param executable: process executable name
    :param exe_path: full path to process executable including name
    :param cmdline: cmdline or a part of it that can be found in the process cmdline
    :return: list of matching psutil.Process objects
    """
    output_processes = []
    for process in psutil.process_iter():
        # Any process can disappear or deny access mid-iteration (system
        # processes routinely deny exe()/cmdline() on Windows); skip it
        # instead of crashing the whole scan.
        try:
            process_name = process.name()

            if executable is not None and process_name.lower() != executable.lower():
                continue

            if exe_path is not None and Path(process.exe()) != Path(exe_path):
                continue

            if cmdline is not None:
                normalized_cmdline = [
                    _cmdln.lower().replace('\\', '/').strip('/')
                    for _cmdln in process.cmdline()
                ]
                if (
                    cmdline.lower().replace('\\', '/').strip('/')
                    not in normalized_cmdline
                ):
                    continue
        except (psutil.Error, OSError):
            continue

        output_processes.append(process)
    return output_processes


def kill_process(
    executable=None, exe_path=None, cmdline=None, wait_timeout: float = 10
) -> bool:
    """Kill matching processes and wait for them to terminate.

    Returns:
        True if at least one matching process was found and killed.
    """
    running_processes = process_running(
        executable=executable, exe_path=exe_path, cmdline=cmdline
    )
    if not running_processes:
        return False

    for process in running_processes:
        log.warning(f"Killing process {process.pid}")
        try:
            process.kill()
        except psutil.Error as e:
            log.warning(f"Couldn't kill process {process.pid}: {e}")

    # Killing is asynchronous: without waiting, the caller retries file
    # operations while the process still holds its locks.
    _, alive = psutil.wait_procs(running_processes, timeout=wait_timeout)
    for process in alive:
        log.warning(f"Process {process.pid} is still alive after kill")
    return True


def md5sum(path):
    """Calculate MD5 hash of a file or URL.

    Args:
        path: Path to file or URL string

    Returns:
        MD5 hexdigest string or None on failure
    """
    # URLs are downloaded to a temp file and hashed from there. Detect them
    # by scheme: Path() happily accepts URL strings, so types can't tell.
    if isinstance(path, str) and urlparse(path).scheme in ('http', 'https'):
        log.debug(f"Getting md5 of an url '{path}'")
        if not url_accessible(path):
            log.warning(f"Cannot get an md5 of the url '{path}': url is not accessible")
            return None

        filename = url_to_filename(path)
        if filename is None:
            log.warning(
                f"Cannot get md5 from url '{path}': couldn't get filename from url"
            )
            return None

        temp_file_path = constants.TEMP_FOLDER / filename
        if temp_file_path.exists():
            temp_file_path.unlink()

        downloaded_file = _http.download_file_from_url(path, temp_file_path)
        if downloaded_file is None or not downloaded_file.exists():
            log.warning(
                f"Couldn't get url '{path}' md5: couldn't download it to file '{downloaded_file}'"
            )
            return None

        path = downloaded_file

    path = Path(path)
    if not path.exists():
        log.warning(f"Cannot get md5sum: file '{path}' doesn't exist")
        return None

    log.debug(f"Getting md5 of '{path}'")
    with path.open('rb') as f:
        d = hashlib.md5()
        for buf in iter(partial(f.read, 128), b''):
            d.update(buf)
    return d.hexdigest()


def _remove_existing_item(path: Path) -> None:
    """Remove existing file or directory at path."""
    if not path.exists():
        return
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def unzip_file(
    source: str | Path,
    destination: str | Path,
    members: Iterable[str] | None = None,
    password: str | bytes | None = None,
    flatten: bool = False,
    max_workers: int = 10,
    pairs: Iterable[tuple[str, str]] | None = None,
) -> None:
    """
    Extract a ZIP archive to a destination directory.

    Args:
        source: Path to the ZIP file.
        destination: Target directory for extraction.
        members: Optional iterable of member names to extract.
        password: Optional password (str or bytes) for encrypted archives.
        flatten: If True and the archive contains exactly one top-level folder,
                 extract its contents directly into destination.
        max_workers: Maximum number of threads for parallel extraction.
        pairs: Optional (member, path relative to destination) pairs, as
               plan_extraction gives them. When given, only these members are
               extracted, each to its own path; members and flatten are ignored.

    Raises:
        FileNotFoundError: If source does not exist.
        zipfile.BadZipFile: If the file is not a valid ZIP archive.
        RuntimeError: On invalid extraction paths (Zip Slip protection).
    """
    source_path = Path(source)
    destination_path = Path(destination)

    if not source_path.is_file():
        raise FileNotFoundError(source_path)

    destination_path.mkdir(parents=True, exist_ok=True)
    dest_resolved = destination_path.resolve()

    pwd: bytes | None = password.encode() if isinstance(password, str) else password

    with zipfile.ZipFile(source_path) as zf:
        all_members = zf.namelist()

    selected_members = list(members) if members else all_members

    # ---- flatten detection (single-threaded, cheap) ----
    flatten_root: str | None = None
    if flatten and members is None:
        top_levels = {
            name.split("/", 1)[0]
            for name in all_members
            if name.strip() and not name.startswith("__MACOSX/")
        }
        if len(top_levels) == 1:
            candidate = next(iter(top_levels))
            if any(name.startswith(f"{candidate}/") for name in all_members):
                flatten_root = f"{candidate}/"

    if pairs is None:
        jobs = []
        for member in selected_members:
            if member.endswith("/"):
                continue
            relative = member
            if flatten_root and member.startswith(flatten_root):
                relative = member[len(flatten_root) :]
                if not relative:
                    continue
            jobs.append((member, relative))
    else:
        jobs = list(pairs)

    def extract_one(job: tuple[str, str]) -> None:
        original_member, member = job

        # Purely lexical containment check: no filesystem access, so it can't
        # race with concurrent mkdir from other extraction threads (resolve()
        # canonicalizes inconsistently while a parent dir is being created).
        # is_relative_to, not str.startswith: a prefix check lets
        # "C:\apps\tool-evil" pass for destination "C:\apps\tool" (Zip Slip)
        target_path = Path(os.path.normpath(dest_resolved / member))
        if not target_path.is_relative_to(dest_resolved):
            raise RuntimeError(f"Unsafe extraction path: {member}")

        # Create parent dirs only after the path passed the safety check
        target_path.parent.mkdir(parents=True, exist_ok=True)

        # IMPORTANT: open ZipFile inside thread
        with zipfile.ZipFile(source_path) as zf:
            if pwd:
                zf.setpassword(pwd)
            with zf.open(original_member) as src, target_path.open("wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)

    # ---- parallel extraction ----
    with ThreadPoolExecutor(max_workers=max_workers) as executor:
        list(executor.map(extract_one, jobs))


def match_member(pattern: str, member: str) -> bool:
    """Match a '/'-separated archive member path against a glob pattern.

    `*`, `?` and `[...]` match inside one path segment (unlike plain fnmatch,
    where `*` also crosses '/'); a `**` segment matches zero or more segments.
    """
    pattern_parts = pattern.split('/')
    member_parts = member.split('/')

    @cache
    def match(i: int, j: int) -> bool:
        if i == len(pattern_parts):
            return j == len(member_parts)
        if pattern_parts[i] == '**':
            # ** takes no segment, or takes one and stays for the next
            return match(i + 1, j) or (j < len(member_parts) and match(i, j + 1))
        return (
            j < len(member_parts)
            and fnmatch.fnmatchcase(member_parts[j], pattern_parts[i])
            and match(i + 1, j + 1)
        )

    return match(0, 0)


def _pattern_base(pattern: str) -> list[str]:
    """The leading segments of a pattern that hold no wildcard.

    They are cut from each matched member path. A pattern without a wildcard
    names one file, and its base is the parent folder, so the file keeps its name.
    """
    parts = pattern.split('/')
    base = []
    for part in parts:
        if any(char in part for char in '*?['):
            return base
        base.append(part)
    return base[:-1]


def plan_extraction(
    names: Iterable[str], rules: Iterable[tuple[str, str]]
) -> list[tuple[str, str]]:
    """Map archive members to paths relative to the extraction folder.

    Args:
        names: Member names of the archive, as ZipFile.namelist gives them.
        rules: (pattern, to) pairs; see match_member for the pattern syntax.
               `to` is a folder relative to the extraction folder.

    Returns:
        (member, relative path) pairs for unzip_file. A member that no rule
        matches is left out; one that several rules match goes to each place.

    Raises:
        ValueError: A rule matches no file (the archive layout changed), or two
            members map to one path (parallel extraction would pick one at random).
    """
    files = [name for name in names if not name.endswith('/')]
    pairs = []
    # casefold: Windows paths ignore case, so 'A.txt' and 'a.txt' collide on disk
    taken: dict[str, str] = {}
    for pattern, to in rules:
        cut = len(_pattern_base(pattern))
        matched = [name for name in files if match_member(pattern, name)]
        if not matched:
            raise ValueError(
                f"unzip_map rule '{pattern}' matches no file in the archive"
            )
        for name in matched:
            # 'bin/**' also matches a file named 'bin': keep its name, not ''
            rest = name.split('/')[cut:] or name.split('/')[-1:]
            relative = posixpath.normpath(posixpath.join(to, *rest))
            key = relative.casefold()
            if key in taken:
                if taken[key] == name:
                    continue
                raise ValueError(
                    f"'{taken[key]}' and '{name}' both map to '{relative}'"
                )
            taken[key] = name
            pairs.append((name, relative))
    return pairs


def is_filename_archive(filename) -> bool:
    """Check whether a path looks like (or is) an archive.

    Checks the file extension first; falls back to zip magic-number
    sniffing when the path points to an existing file.
    """
    path = Path(filename)
    archive_exts = ('.zip', '.7z', '.rar')
    if path.suffix.lower() in archive_exts:
        return True
    return path.is_file() and zipfile.is_zipfile(path)


def get_metadata_path(target_path: Path | str) -> Path:
    """Get the path to the sidecar metadata file for a target file."""
    target = Path(target_path)
    return target.with_suffix(target.suffix + '.meta.json')


def delete_metadata(target_path: Path | str) -> bool:
    """Delete the sidecar metadata file for a target file.

    Args:
        target_path: Path to the downloaded file

    Returns:
        True if deleted or didn't exist, False on error
    """
    metadata_path = get_metadata_path(target_path)
    if not metadata_path.exists():
        return True

    try:
        metadata_path.unlink()
        log.debug(f"Deleted metadata file '{metadata_path}'")
        return True
    except OSError as e:
        log.warning(
            f"Failed to delete metadata '{metadata_path}': {type(e).__name__} {e}"
        )
        return False


def save_metadata(target_path: Path | str, headers: dict, url: str) -> bool:
    """Save HTTP headers to a sidecar metadata file.

    Args:
        target_path: Path to the downloaded file
        headers: Dict with etag, last_modified, content_length
        url: The URL the file was downloaded from

    Returns:
        True if successful, False otherwise
    """
    metadata_path = get_metadata_path(target_path)
    metadata = {
        'url': url,
        'etag': headers.get('etag'),
        'last_modified': headers.get('last_modified'),
        'content_length': headers.get('content_length'),
        'cached_at': datetime.now(timezone.utc).isoformat(),
    }

    try:
        with open(metadata_path, 'w', encoding='utf-8') as f:
            json.dump(metadata, f, indent=2)
        log.debug(f"Saved metadata to '{metadata_path}'")
        return True
    except (OSError, TypeError) as e:
        log.warning(
            f"Failed to save metadata to '{metadata_path}': {type(e).__name__} {e}"
        )
        return False


def load_metadata(target_path: Path | str) -> dict | None:
    """Load cached metadata from sidecar file.

    Args:
        target_path: Path to the downloaded file

    Returns:
        Dict with cached headers or None if file doesn't exist
    """
    metadata_path = get_metadata_path(target_path)

    if not metadata_path.exists():
        log.debug(f"No metadata file found at '{metadata_path}'")
        return None

    try:
        with open(metadata_path, 'r', encoding='utf-8') as f:
            metadata = json.load(f)

        # Verify the URL matches (to handle redirects or URL changes)
        return metadata
    except json.JSONDecodeError as e:
        log.warning(f"Corrupted metadata file '{metadata_path}': {e}")
        return None
    except (OSError, ValueError) as e:
        log.warning(
            f"Failed to load metadata from '{metadata_path}': {type(e).__name__} {e}"
        )
        return None


def file_needs_update(
    url: str, target_path: Path | str, use_content_length_check: bool = True
) -> bool | None:
    """Check if a remote file has changed since last download.

    Uses HTTP HEAD request to get current headers and compares with
    cached metadata. Falls back to None if HEAD fails.

    Args:
        url: URL of the remote file
        target_path: Path to the locally cached file
        use_content_length_check: If True and metadata is missing but file exists,
                                  use Content-Length comparison to avoid re-download

    Returns:
        True if file needs update, False if unchanged, None if check failed
    """
    target = Path(target_path)

    # If target doesn't exist, definitely needs update
    # Also clean up any stale metadata file
    if not target.exists():
        log.debug(f"Target '{target}' doesn't exist - needs update")
        delete_metadata(target_path)
        return True

    # Load cached metadata
    cached = load_metadata(target_path)
    if cached is None:
        # No cached metadata - check if we should use Content-Length comparison
        if use_content_length_check:
            log.debug("No cached metadata - attempting Content-Length comparison")

            current = get_url_headers(url)

            if current is None:
                log.debug("HEAD request failed - can't determine if update needed")
                return None  # Fall back to MD5 comparison

            content_length = current.get('content_length')
            if content_length is None:
                log.debug(
                    "No Content-Length in headers - can't determine if update needed"
                )
                return None  # Fall back to MD5 comparison

            local_size = target.stat().st_size
            if local_size == content_length:
                log.debug(
                    f"Content-Length matches local file {target_path} size ({content_length} bytes) - no update needed"
                )
                # Save new metadata since we confirmed the file is current
                save_metadata(target_path, current, url)
                return False
            else:
                log.debug(
                    f"Content-Length differs: local={local_size}, remote={content_length} - needs update"
                )
                return True
        else:
            log.debug(
                "No cached metadata - needs update (Content-Length check disabled)"
            )
            return True

    # Verify URL matches (to handle redirects)
    if cached.get('url') != url:
        log.debug(f"URL changed from '{cached.get('url')}' to '{url}' - needs update")
        return True

    # Get current headers from server
    current = get_url_headers(url)
    if current is None:
        log.debug("HEAD request failed - can't determine if update needed")
        return None  # Can't determine - need to fall back to MD5

    # Compare headers (priority: ETag -> Last-Modified -> Content-Length)

    # 1. Check ETag (most reliable)
    if current.get('etag') and cached.get('etag'):
        # Handle weak ETags (they start with W/)
        current_etag = current['etag']
        cached_etag = cached['etag']

        if current_etag != cached_etag:
            log.debug(
                f"ETag changed: '{cached_etag}' -> '{current_etag}' - needs update"
            )
            return True
        else:
            log.debug(f"ETag unchanged: '{current_etag}' - no update needed")
            return False

    # 2. Check Last-Modified
    if (current_l_m := current.get('last_modified')) and (
        cached_l_m := cached.get('last_modified')
    ):
        if current_l_m != cached_l_m:
            log.debug(
                f"Last-Modified changed: '{cached_l_m}' -> '{current_l_m}' - needs update"
            )
            return True
        else:
            log.debug(f"Last-Modified unchanged: '{current_l_m}' - no update needed")
            return False

    # 3. Check Content-Length (file size)
    if (current_cont_len := current.get('content_length')) and (
        cached_cont_len := cached.get('content_length')
    ):
        if current_cont_len != cached_cont_len:
            log.debug(
                f"Content-Length changed: {cached_cont_len} -> {current_cont_len} - needs update"
            )
            return True
        else:
            log.debug(
                f"Content-Length unchanged: {current_cont_len} - no update needed"
            )
            return False

    # No headers available to compare
    log.debug("No comparable headers found - can't determine if update needed")
    return None


def update_file_metadata(url: str, target_path: Path | str) -> bool:
    """Update the cached metadata for a file after successful download.

    Args:
        url: URL the file was downloaded from
        target_path: Path to the downloaded file

    Returns:
        True if successful, False otherwise
    """
    headers = get_url_headers(url)
    if headers is None:
        log.warning(f"Could not get headers to save metadata for '{target_path}'")
        return False

    return save_metadata(target_path, headers, url)
