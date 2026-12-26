import os
import pprint
import shlex
import shutil
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psutil
import yaml
from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_fixed

from . import common_tools as tools
from . import constants
from .config import (
    Config,
    Entry,
    config_filename,
    resolve_entry_variables,
    substitute_variables,
)
from .downloader import DownloaderFactory
from .logger import log


def get_default_config_path() -> Path:
    """Get the default config path.

    Search order: current directory, then the package root (dev checkout),
    then ~/updatechecker.yaml.
    """
    candidates = (
        Path.cwd() / config_filename,
        constants.ROOT_FOLDER / config_filename,
    )
    for candidate in candidates:
        if candidate.exists():
            return candidate

    return Path.home() / config_filename


def prepare_entry(entry_dict: dict, name: str, variables: dict) -> Entry:
    """Create an Entry with variable substitution in path fields."""
    entry = entry_dict.copy()

    # Get entry-specific variables and merge with global variables
    # Entry-specific variables take priority over global variables
    entry_vars = entry.pop('variables', {}) or {}

    # Same resolution as config validation (entry vars may reference each
    # other), so a config that validates also works at runtime
    resolved_entry_vars = resolve_entry_variables(
        entry_vars, variables, f"entry '{name}'"
    )

    # Merge: global variables first, then entry-specific override them
    merged_variables = {**variables, **resolved_entry_vars}

    # Path fields that should have variable substitution
    path_fields = [
        'target',
        'unzip_target',
        'kill_if_locked',
        'launch',
        'arguments',
        'before_update',
        'after_update',
    ]

    # Substitute variables in path fields
    for field in path_fields:
        if entry.get(field):
            entry[field] = substitute_variables(entry[field], merged_variables)

    return Entry(**entry, name=name)


def _download_to_part(
    downloader, url: str, target: Path, chunked_download: bool | None = None
) -> Path | None:
    """Download url into a .part file next to target, which stays untouched.

    Returns:
        The path of the .part file, or None on failure.
    """
    part_file = target.with_name(target.name + '.part')
    result = downloader.download_file_from_url(
        url, part_file, chunked_download=chunked_download
    )
    if result is not None and part_file.exists():
        return part_file

    log.error(f"Download of '{url}' failed, '{target}' stays as it is")
    _remove_leftover(part_file)
    return None


def _remove_leftover(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError as e:
        log.debug(f"Couldn't remove '{path}': {e}")


def run_commands(commands: list[str], option: str, timeout: float) -> None:
    """Run commands one after another and wait for each, without a shell.

    The timeout is in seconds and applies to each command separately.
    A failed command is only logged: the update must not depend on it.
    """
    for command in commands:
        log.info(f"Running {option} command: {command}")
        try:
            # The output isn't captured: a program that the command leaves running
            # would keep the pipe open and block the wait
            result = subprocess.run(
                command if os.name == 'nt' else shlex.split(command),
                stdin=subprocess.DEVNULL,
                timeout=timeout,
                check=False,
            )
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            log.warning(f"{option} command failed: {type(e).__name__} {e}")
            continue

        if result.returncode != 0:
            log.warning(
                f"{option} command exited with code {result.returncode}: {command}"
            )


def launch_detached(program: str, arguments: str | None = None) -> None:
    """Launch a program without waiting for it and without a shell.

    No cmd.exe involved: metacharacters in config values aren't interpreted
    as shell syntax, and program paths with spaces keep working.
    """
    if os.name == 'nt':
        # CreateProcess parses the command line itself; quoting the program
        # is enough, the argument string is passed through verbatim
        cmd = f'"{program}" {arguments or ""}'.strip()
        creationflags = (
            subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        )
    else:
        cmd = [program, *shlex.split(arguments or '')]
        creationflags = 0

    log.debug(f"Launching {cmd}")
    try:
        subprocess.Popen(cmd, creationflags=creationflags)
    except OSError as e:
        log.warning(f"Couldn't launch '{program}': {e}")


def process_entry(entry: Entry, force: bool = False, gh_token: str | None = None):
    """Process a single entry for update checking.

    Args:
        entry: Entry to process
        force: Force re-download, skip HEAD/MD5 checks
        gh_token: GitHub token for API requests
    """
    log.debug(f"Processing entry '{entry.name}'")
    log.debug(f"{pprint.pformat(entry.model_dump())}")
    url = entry.url
    url_md5 = entry.md5
    git_asset = entry.git_asset
    allow_prerelease = entry.allow_prerelease

    # Create appropriate downloader based on entry type
    downloader = DownloaderFactory.create(entry, gh_token)

    if git_asset is not None:
        log.debug(f"Trying git package for git asset {git_asset}")
        # noinspection unresolved-references
        git_package = downloader.validate_package(url)
        if git_package is None:
            log.warning("Url is not for a file and not a git package. Cannot proceed")
            return

        release = None
        if allow_prerelease:
            try:
                # noinspection unresolved-references
                release = downloader.get_releases(git_package)[0]
            except (IndexError, TypeError):
                pass
        else:
            # noinspection unresolved-references
            release = downloader.get_latest_release(git_package)

        if release is None:
            log.warning("No releases found for git package. Cannot proceed")
            return

        # noinspection unresolved-references
        url = downloader.get_asset_url(release, git_asset)
        if not url:
            log.warning(
                f"No asset found for git asset {git_asset} within release {release} for package {git_package}."
                f" Cannot proceed"
            )
            return

    url_file = downloader.url_to_filename(url)
    if url_file is None:
        log.warning(f"Url '{url}' is not for a file.")
        return

    target = entry.target
    target = Path(target)
    if target.is_dir():
        target = entry.target = str(target / url_file)
        target = Path(target)

    # Check if file needs update - skip if force is True
    if force:
        needs_update = True
        log.info(f"Force mode: will re-download '{target}'")
    else:
        needs_update = tools.file_needs_update(
            url, target, use_content_length_check=entry.use_content_length_check
        )

    if not target.exists():
        log.debug(f"Target '{target}' doesn't exist. Just downloading url")
        new_file = _download_to_part(
            downloader, url, target, chunked_download=entry.chunked_download
        )
        if new_file is not None:
            install_update(entry, url, new_file)
        return

    # If HEAD check determined file doesn't need update, skip download
    if needs_update is False:
        log.debug(f"No need to update '{target}' (HEAD check: file unchanged)")
        return

    target_md5 = tools.md5sum(target)
    temp_file = constants.TEMP_FOLDER / url_file

    def del_temp():
        if temp_file.exists():
            temp_file.unlink()

    del_temp()

    # If HEAD check failed or returned None, fall back to MD5 comparison
    # Skip if force is True
    if force or needs_update is None:
        if force:
            log.debug("Force mode: skipping MD5 comparison, downloading directly")
        else:
            log.debug("HEAD check failed, falling back to MD5 comparison")
        if url_md5 is None:
            downloaded = downloader.download_file_from_url(
                url, temp_file, chunked_download=entry.chunked_download
            )
            if downloaded is None:
                log.error(f"Download of '{url}' failed, keeping '{target}' as is")
                return
            url_md5 = tools.md5sum(temp_file)
        else:
            url_md5 = downloader.read_url(url_md5)
            url_md5 = url_md5.split(' ')[0]

        if not force and target_md5 == url_md5:
            log.info(f"No need to update '{target}' (MD5 check)")
            # Update metadata after confirming no update needed
            tools.update_file_metadata(url, target)
            del_temp()
            return

        log.debug(f"md5 url vs target: '{url_md5}' '{target_md5}'")
    else:
        # HEAD check returned True - need to update, but use MD5 if available
        if url_md5 is not None:
            url_md5 = downloader.read_url(url_md5)
            url_md5 = url_md5.split(' ')[0]
            if target_md5 == url_md5:
                log.info(
                    f"No need to update '{target}' (MD5 matches despite HEAD change)"
                )
                tools.update_file_metadata(url, target)
                return

    log.info(f"Updating {target}")

    if temp_file.exists():
        new_file = temp_file
    else:
        new_file = _download_to_part(
            downloader, url, target, chunked_download=entry.chunked_download
        )
    if new_file is not None:
        install_update(entry, url, new_file)


def install_update(entry: Entry, url: str, new_file: Path) -> None:
    """Put the downloaded new_file in place of the target and start the programs.

    The before_update and after_update commands enclose only the replacement of
    the files, so a program that they stop is down for a short time.
    """
    target = Path(entry.target)
    try:
        run_commands(entry.before_update, 'before_update', entry.before_update_timeout)
        killed = _replace_target(target, new_file, entry.kill_if_locked)
        if killed is None:
            return
        # Update metadata only after the new file is in place
        tools.update_file_metadata(url, target)
        process_archive(entry)
    finally:
        _remove_leftover(new_file)
        run_commands(entry.after_update, 'after_update', entry.after_update_timeout)

    if killed:
        if entry.relaunch is True and entry.kill_if_locked is not None:
            # noinspection bad-argument-type
            launch_detached(entry.kill_if_locked, entry.arguments)
    elif entry.launch:
        launch_detached(entry.launch, entry.arguments)


def _replace_target(
    target: Path, new_file: Path, kill_if_locked: str | None
) -> bool | None:
    """Move new_file to target and keep the previous target as a .bak file.

    Returns:
        Whether a program was killed to unlock the target, None on failure.
    """
    killed = False
    had_target = target.exists()
    bak_file = target.with_suffix('.bak')
    if had_target:
        if bak_file.exists():
            log.debug(f"Deleting old backup for '{target}'")
            bak_file.unlink()

        try:
            target.rename(bak_file)
        except OSError as e:
            if not kill_if_locked:
                log.warning(f"Couldn't back up '{target}': {type(e)} {e}")
                return None

            killed = tools.kill_process(exe_path=kill_if_locked)

            # kill_process waited for termination - the lock should be gone now
            try:
                target.rename(bak_file)
            except OSError as retry_e:
                log.warning(
                    f"Couldn't back up '{target}' even after killing "
                    f"'{kill_if_locked}': {type(retry_e).__name__} {retry_e}"
                )
                return None

    log.debug(f"Moving '{new_file}' to '{target}'")
    try:
        shutil.move(str(new_file), str(target))
    except OSError as e:
        log.error(f"Couldn't move the new file to '{target}': {type(e).__name__} {e}")
        # A move between two disks can leave a part of the file
        _remove_leftover(target)
        if had_target and not target.exists():
            log.info(f"Restoring previous '{target}'")
            bak_file.rename(target)
        return None

    return killed


def process_archive(entry):
    kill_if_locked = entry.kill_if_locked
    unzip_target = entry.unzip_target
    archive_password = entry.archive_password
    flatten = entry.flatten
    target = Path(entry.target)

    if not (tools.is_filename_archive(target) and unzip_target is not None):
        return

    if not zipfile.is_zipfile(target):
        log.warning(
            f"'{target}' is not a valid zip archive (missing/invalid end-of-central-directory). "
            f"Skipping unzip. Likely a corrupt or incomplete download, an HTML error page saved "
            f"with a .zip extension, or a non-ZIP archive format."
        )
        return

    pairs = None
    if entry.unzip_map:
        # Planned once, before the retries: a rule that matches nothing is a
        # layout change of the release, not a lock that a retry or a kill fixes
        with zipfile.ZipFile(target) as zf:
            names = zf.namelist()
        try:
            pairs = tools.plan_extraction(
                names, [(rule.from_, rule.to) for rule in entry.unzip_map]
            )
        except ValueError as e:
            log.warning(f"Skipping unzip of '{target}' to '{unzip_target}': {e}")
            return

    def _unlock(retry_state):
        exc = retry_state.outcome.exception()
        log.warning(
            f"Couldn't unzip '{target}' to '{unzip_target}': "
            f"{type(exc).__name__} {exc}. "
            f"Attempt {retry_state.attempt_number}, retrying in 3s."
        )
        if kill_if_locked:
            tools.kill_process(exe_path=kill_if_locked)

    try:
        for attempt in Retrying(
            stop=stop_after_attempt(4),
            wait=wait_fixed(3),
            retry=retry_if_exception_type(Exception),
            before_sleep=_unlock,
            reraise=True,
        ):
            with attempt:
                tools.unzip_file(
                    target,
                    unzip_target,
                    password=archive_password,
                    flatten=flatten,
                    pairs=pairs,
                )
    # Mirrors retry_if_exception_type(Exception) above: whatever survived the
    # 4 attempts is logged and swallowed so one archive doesn't crash the run.
    except Exception as e:  # noqa: BLE001
        log.warning(
            f"Couldn't unzip '{target}' to '{unzip_target}' after 4 attempts: "
            f"{type(e).__name__} {e}. Giving up."
        )


def updatechecker(
    config_path: str | Path | None = None,
    _async: bool = True,
    threads: int | None = None,
    entries: list[str] | None = None,
    force: bool = False,
    gh_token: str | None = None,
):
    """Main function with CLI parameters.

    Args:
        config_path: Path to the config file. If None, uses default ~/updatechecker.yaml
        _async: Enable parallel processing (default: True)
        threads: Number of threads for parallel processing (default: CPU count - 1)
        entries: List of entry names to check (default: all)
        force: Force re-download, skip HEAD/MD5 checks
        gh_token: GitHub token for API requests (overrides config and env var)

    Returns:
        Number of failed entries (0 when everything succeeded).
    """
    # Use provided path or default
    if config_path is None:
        config_path = get_default_config_path()

    # Create Config instance
    try:
        config = Config(config_path)
    except (OSError, yaml.YAMLError):
        # Already logged by Config; a broken config fails the whole run
        return 1
    log.debug(f"Config path: {config_path}")

    # Resolve GitHub token: CLI arg > config > env var
    resolved_gh_token = gh_token or config.github_token or os.getenv('GITHUB_TOKEN')
    log.debug(
        f"GH Token resolved: {'provided' if resolved_gh_token else 'not provided'}"
    )

    # Get variables from config
    variables = config.get_variables()

    # One invalid entry (bad variable, validation error) must not prevent
    # the remaining entries from being processed.
    prepare_failed = 0
    config_entries = []
    for config_entry_name, config_entry in config.entries.items():
        try:
            config_entries.append(
                prepare_entry(config_entry, config_entry_name, variables)
            )
        except Exception as e:  # noqa: BLE001 - resilience boundary per entry
            log.error(f"Skipping entry '{config_entry_name}': {type(e).__name__} {e}")
            prepare_failed += 1

    # Filter entries if specified
    if entries:
        entry_names_set = set(entries)
        config_entries = [e for e in config_entries if e.name in entry_names_set]
        if not config_entries:
            log.warning(f"No matching entries found for: {entries}")
            return prepare_failed

    def process_entry_safe(entry) -> bool:
        try:
            process_entry(entry, force, resolved_gh_token)
        except Exception as e:  # noqa: BLE001 - resilience boundary per entry
            log.error(f"Entry '{entry.name}' failed: {type(e).__name__} {e}")
            return False
        return True

    if _async:
        threads = threads or max(1, (psutil.cpu_count() or 2) - 1)
        with ThreadPoolExecutor(max_workers=threads) as executor:
            # Pass force flag and gh_token to each entry processing
            results = list(executor.map(process_entry_safe, config_entries))
    else:
        results = [process_entry_safe(entry) for entry in config_entries]

    failed = prepare_failed + sum(1 for ok in results if not ok)
    if failed:
        log.warning(f"{failed} of {len(results) + prepare_failed} entries failed")
    return failed
