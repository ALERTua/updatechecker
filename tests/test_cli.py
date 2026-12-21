"""Tests for CLI module."""

import sys
from importlib.metadata import entry_points

import pytest

from updatechecker import cli
from updatechecker.cli import parse_arg_entries


class TestConsoleScript:
    """The installed `updatechecker` command must parse its arguments."""

    def test_arguments_reach_updatechecker(self, monkeypatch):
        calls = []
        monkeypatch.setattr(cli, 'updatechecker', lambda **kw: calls.append(kw) or 0)
        monkeypatch.setattr(
            sys,
            'argv',
            ['updatechecker', '--entries', 'a,b', '--no-async', '--force'],
        )
        (script,) = entry_points(group='console_scripts', name='updatechecker')

        # The generated script calls the entry point with no arguments,
        # then passes its return value to sys.exit
        with pytest.raises(SystemExit) as exit_info:
            sys.exit(script.load()())

        assert exit_info.value.code in (0, None)
        assert len(calls) == 1
        assert calls[0]['entries'] == ['a', 'b']
        assert calls[0]['_async'] is False
        assert calls[0]['force'] is True


class TestParseEntries:
    """Tests for parse_entries function."""

    def test_parse_entries_none(self):
        """Test that None input returns None."""
        assert parse_arg_entries(None) is None

    def test_parse_entries_single(self):
        """Test parsing a single entry."""
        result = parse_arg_entries("entry1")
        assert result == ["entry1"]

    def test_parse_entries_multiple(self):
        """Test parsing multiple entries."""
        result = parse_arg_entries("entry1,entry2,entry3")
        assert result == ["entry1", "entry2", "entry3"]

    def test_parse_entries_with_spaces(self):
        """Test parsing entries with spaces."""
        result = parse_arg_entries("entry1, entry2 , entry3")
        assert result == ["entry1", "entry2", "entry3"]

    def test_parse_entries_empty_strings(self):
        """Test that empty strings are filtered out."""
        result = parse_arg_entries("entry1,,entry2, ,entry3")
        assert result == ["entry1", "entry2", "entry3"]
