"""Tests for unzip_map: extraction of selected archive members to chosen folders."""

import zipfile
from unittest import mock

import pytest
from pydantic import ValidationError

from updatechecker.common_tools import match_member, plan_extraction, unzip_file
from updatechecker.config import Entry, UnzipRule
from updatechecker.updatechecker import process_archive

VICEHOOK_LIKE = [
    'README.md',
    'bin/',
    'bin/ViceHook.dll',
    'bin/ViceMenu.asi',
    'bin/sub/extra.txt',
    'docs/INSTALL.md',
    'SDK/inc/a/b.h',
    'SDK/inc/c.h',
    'SDK/lib/x.lib',
]


def make_zip(path, names):
    with zipfile.ZipFile(path, 'w') as zf:
        for name in names:
            zf.writestr(name, '' if name.endswith('/') else f'content of {name}')
    return path


def make_entry(tmp_path, **kwargs):
    return Entry(
        name='test',
        url='https://example.com',
        target=str(tmp_path / 'file.zip'),
        unzip_target=str(tmp_path / 'out'),
        **kwargs,
    )


class TestUnzipRule:
    @pytest.mark.parametrize(
        ('given', 'expected'),
        [
            ('bin/', 'bin/**'),
            ('bin\\', 'bin/**'),
            ('bin/*.asi', 'bin/*.asi'),
            ('SDK\\inc\\c.h', 'SDK/inc/c.h'),
        ],
    )
    def test_from_is_normalized(self, given, expected):
        assert UnzipRule(**{'from': given}).from_ == expected

    @pytest.mark.parametrize(
        ('given', 'expected'),
        [(None, '.'), ('', '.'), ('docs/', 'docs'), ('a\\b', 'a/b'), ('.', '.')],
    )
    def test_to_is_normalized(self, given, expected):
        data = {'from': 'x'} if given is None else {'from': 'x', 'to': given}
        assert UnzipRule(**data).to == expected

    @pytest.mark.parametrize(
        'data',
        [
            {'from': ''},
            {'from': '/bin/'},
            {'from': 'C:\\bin'},
            {'from': '../bin'},
            {'from': 'bin', 'to': '/abs'},
            {'from': 'bin', 'to': 'D:\\mods'},
            {'from': 'bin', 'to': 'a/../..'},
            {'from': 'bin', 'form': 'typo'},
            {'to': 'x'},
        ],
        ids=[
            'empty-from',
            'absolute-from',
            'drive-from',
            'parent-from',
            'absolute-to',
            'drive-to',
            'parent-to',
            'unknown-key',
            'missing-from',
        ],
    )
    def test_rule_refuses(self, data):
        with pytest.raises(ValidationError):
            UnzipRule(**data)


class TestEntryUnzipMap:
    def test_defaults_to_none(self, tmp_path):
        assert make_entry(tmp_path).unzip_map is None

    def test_accepts_rules_from_yaml_dicts(self, tmp_path):
        entry = make_entry(
            tmp_path, unzip_map=[{'from': 'bin/'}, {'from': 'a', 'to': 'b'}]
        )
        assert [(r.from_, r.to) for r in entry.unzip_map] == [
            ('bin/**', '.'),
            ('a', 'b'),
        ]

    def test_refuses_empty_list(self, tmp_path):
        with pytest.raises(ValidationError, match='at least one rule'):
            make_entry(tmp_path, unzip_map=[])

    def test_refuses_flatten_together(self, tmp_path):
        with pytest.raises(ValidationError, match='flatten'):
            make_entry(tmp_path, unzip_map=[{'from': 'bin/'}], flatten=True)

    def test_needs_unzip_target(self, tmp_path):
        with pytest.raises(ValidationError, match='unzip_target'):
            Entry(
                name='test',
                url='https://example.com',
                target=str(tmp_path / 'file.zip'),
                unzip_map=[{'from': 'bin/'}],
            )


class TestMatchMember:
    @pytest.mark.parametrize(
        ('pattern', 'member', 'expected'),
        [
            ('bin/**', 'bin/a.dll', True),
            ('bin/**', 'bin/sub/a.dll', True),
            ('bin/**', 'binary/a.dll', False),
            ('bin/**', 'other/bin/a.dll', False),
            ('bin/*.asi', 'bin/a.asi', True),
            ('bin/*.asi', 'bin/sub/a.asi', False),
            ('bin/*.asi', 'bin/a.dll', False),
            ('bin/?.asi', 'bin/a.asi', True),
            ('bin/?.asi', 'bin/ab.asi', False),
            ('bin/[ab].asi', 'bin/b.asi', True),
            ('**/*.h', 'c.h', True),
            ('**/*.h', 'SDK/inc/a/b.h', True),
            ('SDK/**/*.h', 'SDK/c.h', True),
            ('SDK/**/*.h', 'SDK/inc/a/b.h', True),
            ('SDK/**/*.h', 'SDK/lib/x.lib', False),
            ('a/**/**/b', 'a/b', True),
            ('a/**/**/b', 'a/x/y/z/b', True),
            ('docs/INSTALL.md', 'docs/INSTALL.md', True),
            ('docs/INSTALL.md', 'docs/install.md', False),
            ('docs/INSTALL.md', 'docs/INSTALL.md.bak', False),
        ],
    )
    def test_match(self, pattern, member, expected):
        assert match_member(pattern, member) is expected


def plan(names, *rules):
    return plan_extraction(
        names, [(r.from_, r.to) for r in (UnzipRule(**x) for x in rules)]
    )


class TestPlanExtraction:
    def test_folder_is_cut_and_directory_entries_skipped(self):
        assert plan(VICEHOOK_LIKE, {'from': 'bin/'}) == [
            ('bin/ViceHook.dll', 'ViceHook.dll'),
            ('bin/ViceMenu.asi', 'ViceMenu.asi'),
            ('bin/sub/extra.txt', 'sub/extra.txt'),
        ]

    def test_glob_in_one_segment(self):
        assert plan(VICEHOOK_LIKE, {'from': 'bin/*.asi'}) == [
            ('bin/ViceMenu.asi', 'ViceMenu.asi'),
        ]

    def test_single_file_keeps_its_name_under_to(self):
        assert plan(VICEHOOK_LIKE, {'from': 'docs/INSTALL.md', 'to': 'docs'}) == [
            ('docs/INSTALL.md', 'docs/INSTALL.md'),
        ]

    def test_double_star_keeps_the_rest_of_the_path(self):
        assert plan(VICEHOOK_LIKE, {'from': 'SDK/**/*.h', 'to': 'include'}) == [
            ('SDK/inc/a/b.h', 'include/inc/a/b.h'),
            ('SDK/inc/c.h', 'include/inc/c.h'),
        ]

    def test_file_named_like_the_folder(self):
        assert plan(['bin'], {'from': 'bin/'}) == [('bin', 'bin')]

    def test_several_rules_and_one_member_in_two_places(self):
        assert plan(
            VICEHOOK_LIKE,
            {'from': 'bin/*.dll'},
            {'from': 'bin/*.dll', 'to': 'backup'},
        ) == [
            ('bin/ViceHook.dll', 'ViceHook.dll'),
            ('bin/ViceHook.dll', 'backup/ViceHook.dll'),
        ]

    def test_same_member_same_place_twice_is_kept_once(self):
        assert plan(VICEHOOK_LIKE, {'from': 'bin/*.dll'}, {'from': 'bin/**/*.dll'}) == [
            ('bin/ViceHook.dll', 'ViceHook.dll'),
        ]

    def test_rule_without_match_raises(self):
        with pytest.raises(ValueError, match="'plugins/\\*\\*' matches no file"):
            plan(VICEHOOK_LIKE, {'from': 'bin/'}, {'from': 'plugins/'})

    def test_two_members_to_one_path_raise(self):
        with pytest.raises(ValueError, match='both map to'):
            plan(['a/x.dll', 'b/X.DLL'], {'from': 'a/'}, {'from': 'b/'})


class TestUnzipFilePairs:
    def test_extracts_only_the_pairs(self, tmp_path):
        source = make_zip(tmp_path / 'a.zip', VICEHOOK_LIKE)
        out = tmp_path / 'out'
        unzip_file(
            source,
            out,
            pairs=[('bin/ViceHook.dll', 'ViceHook.dll'), ('SDK/inc/c.h', 'inc/c.h')],
        )
        files = sorted(
            p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file()
        )
        assert files == ['ViceHook.dll', 'inc/c.h']
        assert (out / 'ViceHook.dll').read_text() == 'content of bin/ViceHook.dll'

    def test_zip_slip_stays_blocked(self, tmp_path):
        source = make_zip(tmp_path / 'evil.zip', ['bin/../../evil.txt'])
        with pytest.raises(RuntimeError, match='Unsafe extraction path'):
            unzip_file(
                source, tmp_path / 'out', pairs=[('bin/../../evil.txt', '../evil.txt')]
            )
        assert not (tmp_path / 'evil.txt').exists()


class TestProcessArchive:
    def test_extracts_by_map(self, tmp_path):
        make_zip(tmp_path / 'file.zip', VICEHOOK_LIKE)
        entry = make_entry(tmp_path, unzip_map=[{'from': 'bin/'}])
        process_archive(entry)
        out = tmp_path / 'out'
        files = sorted(
            p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file()
        )
        assert files == ['ViceHook.dll', 'ViceMenu.asi', 'sub/extra.txt']

    def test_rule_without_match_warns_once_and_extracts_nothing(self, tmp_path):
        make_zip(tmp_path / 'file.zip', VICEHOOK_LIKE)
        entry = make_entry(
            tmp_path,
            unzip_map=[{'from': 'bin/'}, {'from': 'plugins/'}],
            kill_if_locked='C:\\nothing.exe',
        )
        with (
            mock.patch('updatechecker.updatechecker.log') as log,
            mock.patch('updatechecker.common_tools.unzip_file') as unzip,
            mock.patch('updatechecker.common_tools.kill_process') as kill,
        ):
            process_archive(entry)
        unzip.assert_not_called()
        kill.assert_not_called()
        log.warning.assert_called_once()
        assert 'matches no file' in log.warning.call_args.args[0]
        assert not (tmp_path / 'out').exists()

    def test_entry_without_map_extracts_everything(self, tmp_path):
        make_zip(tmp_path / 'file.zip', ['a.txt', 'dir/b.txt'])
        process_archive(make_entry(tmp_path))
        assert (tmp_path / 'out' / 'a.txt').exists()
        assert (tmp_path / 'out' / 'dir' / 'b.txt').exists()
