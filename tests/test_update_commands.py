"""Tests for before_update / after_update and the replacement of the target."""

import sys
import time
import zipfile
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from updatechecker.config import Entry, entry_validator
from updatechecker.updatechecker import (
    install_update,
    prepare_entry,
    process_entry,
    run_commands,
)

MODULE = 'updatechecker.updatechecker'
URL = 'https://example.com/tool.exe'


def python_command(code: str) -> str:
    return f'"{sys.executable}" -c "{code}"'


@pytest.fixture
def events():
    """The order of the steps that a test records."""
    return []


@pytest.fixture
def recorded_commands(events):
    def record(commands, option, timeout):
        events.extend(commands)

    with patch(f'{MODULE}.run_commands', side_effect=record):
        yield


@pytest.fixture(autouse=True)
def no_metadata():
    """update_file_metadata asks the server for the headers."""
    with patch(f'{MODULE}.tools.update_file_metadata') as mock:
        yield mock


def make_entry(tmp_path, **kwargs):
    options = {
        'target': str(tmp_path / 'tool.exe'),
        'before_update': 'stop',
        'after_update': 'start',
        **kwargs,
    }
    return Entry(name='test', url=URL, **options)


def run_entry(entry, events, content=b'new', needs_update=True):
    """Run process_entry with a download that writes content (None = it fails)."""

    def download(url, path, chunked_download=None):
        events.append('download')
        if content is None:
            return None
        Path(path).write_bytes(content)
        return path

    downloader = Mock()
    downloader.url_to_filename.return_value = 'tool.exe'
    downloader.download_file_from_url.side_effect = download
    with (
        patch(f'{MODULE}.DownloaderFactory.create', return_value=downloader),
        patch(f'{MODULE}.tools.file_needs_update', return_value=needs_update),
    ):
        process_entry(entry)


class TestOptions:
    @pytest.mark.parametrize('field', ['before_update', 'after_update'])
    def test_one_command_or_a_list(self, tmp_path, field):
        assert getattr(make_entry(tmp_path, **{field: 'one'}), field) == ['one']
        assert getattr(make_entry(tmp_path, **{field: ['a', 'b']}), field) == ['a', 'b']
        assert getattr(make_entry(tmp_path, **{field: None}), field) == []

    @pytest.mark.parametrize('value', ['  ', ['ok', ''], [1], 5])
    def test_invalid_command_is_refused(self, tmp_path, value):
        with pytest.raises((ValueError, TypeError)):
            make_entry(tmp_path, before_update=value)

    @pytest.mark.parametrize('field', ['before_update_timeout', 'after_update_timeout'])
    def test_timeout_is_a_positive_number(self, tmp_path, field):
        assert getattr(make_entry(tmp_path), field) == 120
        assert getattr(make_entry(tmp_path, **{field: 0.5}), field) == 0.5
        for value in (0, -1, float('inf'), 'soon'):
            with pytest.raises(ValueError):
                make_entry(tmp_path, **{field: value})

    def test_variables_in_a_command_and_in_a_list(self):
        raw = {
            'url': URL,
            'target': 'tool.exe',
            'variables': {'name': 'svc'},
            'before_update': 'stop {{name}}',
            'after_update': ['start {{name}}', 'echo {{word}}'],
        }
        entry = prepare_entry(raw, 'test', {'word': 'done'})

        assert entry.before_update == ['stop svc']
        assert entry.after_update == ['start svc', 'echo done']

    def test_validation_finds_an_undefined_variable_in_a_list(self):
        raw = {'url': URL, 'target': 'tool.exe', 'after_update': ['x {{missing}}']}
        with pytest.raises(ValueError, match='missing'):
            entry_validator({'test': raw})


class TestRunCommands:
    def test_commands_run_in_order(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        run_commands(
            [python_command(f"open('log', 'a').write('{n}')") for n in (1, 2)],
            'test',
            60,
        )
        assert (tmp_path / 'log').read_text() == '12'

    def test_failures_do_not_stop_the_next_command(self, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        run_commands(
            [
                'updatechecker-no-such-program',
                python_command('raise SystemExit(3)'),
                python_command("open('log', 'w').write('ran')"),
            ],
            'test',
            60,
        )
        assert (tmp_path / 'log').read_text() == 'ran'

    def test_a_hanging_command_is_stopped(self):
        started = time.monotonic()
        run_commands([python_command('import time; time.sleep(30)')], 'test', 0.5)
        assert time.monotonic() - started < 10

    def test_each_option_passes_its_own_timeout(self, tmp_path):
        entry = make_entry(tmp_path, before_update_timeout=5, after_update_timeout=300)
        new_file = tmp_path / 'new.exe'
        new_file.write_bytes(b'new')

        with patch(f'{MODULE}.subprocess.run', return_value=Mock(returncode=0)) as run:
            install_update(entry, URL, new_file)

        assert [call.kwargs['timeout'] for call in run.call_args_list] == [5, 300]


@pytest.mark.usefixtures('recorded_commands')
class TestUpdateOrder:
    def test_the_download_finishes_before_the_first_command(self, tmp_path, events):
        target = tmp_path / 'tool.exe'
        target.write_bytes(b'old')

        run_entry(make_entry(tmp_path), events)

        assert events == ['download', 'stop', 'start']
        assert target.read_bytes() == b'new'
        assert (tmp_path / 'tool.bak').read_bytes() == b'old'
        assert not (tmp_path / 'tool.exe.part').exists()

    def test_first_download_runs_the_commands(self, tmp_path, events):
        run_entry(make_entry(tmp_path), events)

        assert events == ['download', 'stop', 'start']
        assert (tmp_path / 'tool.exe').read_bytes() == b'new'

    def test_md5_fallback_installs_the_downloaded_file(self, tmp_path, events):
        target = tmp_path / 'tool.exe'
        target.write_bytes(b'old')

        with patch(f'{MODULE}.constants.TEMP_FOLDER', tmp_path / 'temp'):
            (tmp_path / 'temp').mkdir()
            run_entry(make_entry(tmp_path), events, needs_update=None)

        assert events == ['download', 'stop', 'start']
        assert target.read_bytes() == b'new'

    def test_no_new_version_runs_no_command(self, tmp_path, events):
        (tmp_path / 'tool.exe').write_bytes(b'old')

        run_entry(make_entry(tmp_path), events, needs_update=False)

        assert events == []

    def test_failed_download_leaves_the_program_alone(self, tmp_path, events):
        target = tmp_path / 'tool.exe'
        target.write_bytes(b'old')

        run_entry(make_entry(tmp_path), events, content=None)

        assert events == ['download']
        assert target.read_bytes() == b'old'

    def test_the_archive_is_extracted_between_the_commands(self, tmp_path, events):
        archive = tmp_path / 'new.zip'
        with zipfile.ZipFile(archive, 'w') as zf:
            zf.writestr('tool.txt', 'new')
        entry = make_entry(
            tmp_path,
            target=str(tmp_path / 'tool.zip'),
            unzip_target=str(tmp_path / 'out'),
        )

        with patch(
            f'{MODULE}.process_archive', side_effect=lambda e: events.append('unzip')
        ):
            install_update(entry, URL, archive)

        assert events == ['stop', 'unzip', 'start']

    def test_launch_comes_after_the_commands(self, tmp_path, events):
        entry = make_entry(tmp_path, launch='tool.exe')
        with patch(
            f'{MODULE}.launch_detached', side_effect=lambda *a: events.append('launch')
        ):
            run_entry(entry, events)

        assert events == ['download', 'stop', 'start', 'launch']


@pytest.mark.usefixtures('recorded_commands')
class TestFailedReplacement:
    def test_after_update_runs_when_the_extraction_raises(self, tmp_path, events):
        with (
            patch(f'{MODULE}.process_archive', side_effect=RuntimeError('boom')),
            pytest.raises(RuntimeError),
        ):
            run_entry(make_entry(tmp_path), events)

        assert events == ['download', 'stop', 'start']

    def test_locked_target_stays_and_after_update_runs(
        self, tmp_path, events, no_metadata
    ):
        target = tmp_path / 'tool.exe'
        target.write_bytes(b'old')

        with patch.object(Path, 'rename', side_effect=PermissionError('locked')):
            run_entry(make_entry(tmp_path, launch='tool.exe'), events)

        assert events == ['download', 'stop', 'start']
        assert target.read_bytes() == b'old'
        assert not (tmp_path / 'tool.exe.part').exists()
        no_metadata.assert_not_called()

    def test_failed_move_restores_the_previous_file(
        self, tmp_path, events, no_metadata
    ):
        target = tmp_path / 'tool.exe'
        target.write_bytes(b'old')

        def partial_move(source, destination):
            Path(destination).write_bytes(b'ne')
            raise OSError('disk full')

        with patch(f'{MODULE}.shutil.move', side_effect=partial_move):
            run_entry(make_entry(tmp_path), events)

        assert events == ['download', 'stop', 'start']
        assert target.read_bytes() == b'old'
        no_metadata.assert_not_called()

    def test_killed_program_is_relaunched_after_the_commands(self, tmp_path, events):
        target = tmp_path / 'tool.exe'
        target.write_bytes(b'old')
        entry = make_entry(tmp_path, kill_if_locked='tool.exe', relaunch=True)
        real_rename = Path.rename
        locked = [True]

        def rename(self, destination):
            if locked[0]:
                raise PermissionError('locked')
            return real_rename(self, destination)

        def kill(exe_path):
            events.append('kill')
            locked[0] = False
            return True

        with (
            patch.object(Path, 'rename', rename),
            patch(f'{MODULE}.tools.kill_process', side_effect=kill),
            patch(
                f'{MODULE}.launch_detached',
                side_effect=lambda *a: events.append('relaunch'),
            ),
        ):
            run_entry(entry, events)

        assert events == ['download', 'stop', 'kill', 'start', 'relaunch']
        assert target.read_bytes() == b'new'
