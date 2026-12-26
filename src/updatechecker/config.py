import os
import re
from pathlib import Path
from urllib.parse import urlparse

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .logger import log

config_dirname = 'updatechecker'
config_filename = f'{config_dirname}.yaml'

# Pattern to match {{variable_name}}
VARIABLE_PATTERN = re.compile(r'\{\{(\w+)\}\}')

# Pattern to match %ENV_VAR%
ENV_PATTERN = re.compile(r'%(\w+)%')


def _normalize_relative_path(value: str, field: str) -> str:
    """Turn a relative path into '/'-separated form; refuse absolute paths and '..'."""
    value = value.replace('\\', '/')
    # ':' covers a drive (C:\x, C:x); a leading '/' covers /x and UNC //host/share
    if value.startswith('/') or ':' in value:
        raise ValueError(f"{field} must be a relative path, got '{value}'")
    if '..' in value.split('/'):
        raise ValueError(f"{field} must not contain '..', got '{value}'")
    return value


class UnzipRule(BaseModel):
    """One rule of unzip_map: the archive members that match `from` go to `to`.

    `from` is a glob over member paths: `*`, `?` and `[...]` match inside one
    path segment, a `**` segment matches any number of segments, and a
    trailing `/` selects a whole folder. `to` is a folder inside unzip_target.
    """

    model_config = ConfigDict(populate_by_name=True, extra='forbid')

    from_: str = Field(alias='from')
    to: str = '.'

    @field_validator('from_')
    def validate_from(cls, v: str):
        v = _normalize_relative_path(v, 'from')
        if not v.strip('/'):
            raise ValueError("from must not be empty")
        if v.endswith('/'):
            v += '**'
        return v

    @field_validator('to')
    def validate_to(cls, v: str):
        return _normalize_relative_path(v, 'to').strip('/') or '.'


class Entry(BaseModel):
    # A typo in an option name must fail the validation, not drop the option in silence
    model_config = ConfigDict(extra='forbid')

    name: str
    url: str
    md5: str | None = None
    target: str
    git_asset: str | None = None
    allow_prerelease: bool = False
    unzip_target: str | None = None
    kill_if_locked: str | bool | None = False
    relaunch: bool | None = False
    launch: str | None = None
    arguments: str | None = None
    before_update: list[str] = []
    before_update_timeout: float = Field(default=120, gt=0, allow_inf_nan=False)
    after_update: list[str] = []
    after_update_timeout: float = Field(default=120, gt=0, allow_inf_nan=False)
    archive_password: str | None = None
    variables: dict | None = None
    flatten: bool = False
    unzip_map: list[UnzipRule] | None = None
    chunked_download: bool | None = None  # None = auto, True = force, False = never
    use_content_length_check: bool = True

    @model_validator(mode='after')
    def validate_unzip_map(self):
        if self.unzip_map is None:
            return self
        if not self.unzip_map:
            raise ValueError("unzip_map needs at least one rule")
        if self.unzip_target is None:
            raise ValueError("unzip_map needs unzip_target")
        if self.flatten:
            # Both decide where a member lands; refuse instead of picking one silently
            raise ValueError("unzip_map and flatten can't be used together")
        return self

    @field_validator('unzip_target')
    def validate_unzip_target(cls, v: str):
        # No existence check: unzip_file creates the directory, and requiring
        # it up front broke entries on their first run on a fresh machine.
        if v:
            v = str(Path(v))
        return v

    @field_validator('kill_if_locked')
    def validate_kill_if_locked(cls, v):
        if v is True:
            # A bare `true` gives process matching nothing to work with
            raise ValueError(
                "kill_if_locked must be the path to the executable to kill, not 'true'"
            )
        return v or None

    @field_validator('before_update', 'after_update', mode='before')
    def validate_commands(cls, v):
        commands = [v] if isinstance(v, str) else v or []
        if any(isinstance(c, str) and not c.strip() for c in commands):
            raise ValueError("a command must not be empty")
        return commands

    @field_validator('url')
    def validate_url(cls, v: str):
        try:
            result = urlparse(v)
            if not all([result.scheme, result.netloc]):
                raise ValueError("Invalid URL")
        except Exception as e:
            raise ValueError(f"Invalid URL: {v}") from e

        return v


class Variables(BaseModel):
    """Dictionary of variable names to path strings."""

    model_config = {'extra': 'allow'}

    @model_validator(mode='before')
    @classmethod
    def validate_values(cls, v):
        if v is None:
            return {}
        # pydantic only converts ValueError (not TypeError) into validation errors
        if not isinstance(v, dict):
            raise ValueError("Variables must be a dictionary")  # noqa: TRY004
        # Validate all values are strings
        for key, value in v.items():
            if not isinstance(value, str):
                raise ValueError(  # noqa: TRY004
                    f"Variable '{key}' must have a string value"
                )
        return v


def expand_env_variables(text: str) -> str:
    """
    Expand %ENV_VAR% placeholders in text with values from environment variables.

    Args:
        text: String containing %ENV_VAR% placeholders

    Returns:
        String with all environment variables expanded

    Raises:
        ValueError: If an environment variable is referenced but not defined
    """
    if not text or not isinstance(text, str):
        return text

    def replace_env_var(match):
        var_name = match.group(1)
        if var_name not in os.environ:
            raise ValueError(
                f"Undefined environment variable: '{var_name}' referenced in path"
            )
        return os.environ[var_name]

    return ENV_PATTERN.sub(replace_env_var, text)


def substitute_variables(
    text: str | list, variables: dict, error_context: str = 'path'
) -> str | list:
    """
    Substitute {{variable_name}} placeholders in text with values from variables dict.
    Also expands %ENV_VAR% placeholders from environment variables.

    Args:
        text: String containing {{variable_name}} placeholders, or a list of them
        variables: Dictionary mapping variable names to their values
        error_context: Context string for error messages (e.g., entry name)

    Returns:
        The string, or the list, with all placeholders substituted

    Raises:
        ValueError: If a variable is referenced but not defined
    """
    if isinstance(text, list):
        return [substitute_variables(item, variables, error_context) for item in text]

    if not text or not isinstance(text, str):
        return text

    # First expand environment variables
    text = expand_env_variables(text)

    if not VARIABLE_PATTERN.search(text):
        return text

    def replace_var(match):
        var_name = match.group(1)
        if var_name not in variables:
            raise ValueError(
                f"Undefined variable: '{var_name}' referenced in {error_context}"
            )
        return variables[var_name]

    return VARIABLE_PATTERN.sub(replace_var, text)


def resolve_entry_variables(
    entry_vars: dict, variables: dict, error_context: str = 'entry'
) -> dict:
    """Resolve entry-specific variables against global + entry variables.

    Expands %ENV_VAR% placeholders first, then resolves {{variable}}
    references iteratively; entry variables take priority over global ones
    and may reference each other. Shared by config validation and the
    runtime entry preparation so both accept the same configs.
    """
    expanded = {k: expand_env_variables(v) for k, v in entry_vars.items()}

    max_iterations = 10
    for key, value in expanded.items():
        # Rebuilt per key so later variables see earlier resolved values
        merged_for_resolution = {**variables, **expanded}
        for _ in range(max_iterations):
            new_value = substitute_variables(
                value, merged_for_resolution, error_context
            )
            if new_value == value:
                break
            value = new_value
        expanded[key] = value

    return expanded


def entry_validator(entries, variables=None):
    """Validate entries and substitute variables in path fields."""
    if variables is None:
        variables = {}

    path_fields = [
        'target',
        'unzip_target',
        'kill_if_locked',
        'launch',
        'arguments',
        'before_update',
        'after_update',
    ]

    for entry_name, entry_data in entries.items():
        entry = entry_data.copy()
        entry_vars = entry.pop('variables', None) or {}

        expanded_entry_vars = resolve_entry_variables(
            entry_vars, variables, f"entry '{entry_name}'"
        )

        # Merge variables (entry-specific take priority)
        merged = {**variables, **expanded_entry_vars}

        # Substitute variables in path fields
        for field in path_fields:
            if entry.get(field):
                entry[field] = substitute_variables(entry[field], merged)

        Entry(**entry, name=entry_name)

    return True


class Config:
    """Configuration class that loads and manages config from a YAML file.

    This class provides a cleaner API for loading and accessing configuration
    from a specific YAML file path. It reads YAML directly without relying
    on Dynaconf validators.
    """

    def __init__(self, config_path: str | Path):
        """Initialize Config with a specific config file path.

        Args:
            config_path: Path to the YAML config file.
        """
        self._config_path = Path(config_path)
        self._yaml_data = self._read_yaml_data()

    def _read_yaml_data(self) -> dict:
        """Read YAML data directly from config file.

        Returns the full YAML data dict, or empty dict if file not found.

        Raises:
            OSError | yaml.YAMLError: If the file exists but can't be read or
                parsed. A broken config must fail loudly - swallowing it made
                the tool silently do nothing.
        """
        if not self._config_path.exists():
            log.warning(f"Config file '{self._config_path}' not found")
            return {}

        try:
            with open(self._config_path, 'r', encoding='utf-8') as f:
                data = yaml.safe_load(f)
                return data or {}
        except (OSError, yaml.YAMLError) as e:
            log.error(f"Couldn't read config '{self._config_path}': {e}")
            raise

    @property
    def entries(self) -> dict:
        """Get entries from config."""
        return self._yaml_data.get('entries') or {}

    @property
    def variables(self) -> dict:
        """Get raw variables from config."""
        return self._yaml_data.get('variables') or {}

    @property
    def github_token(self) -> str | None:
        """Get github_token from config."""
        return self._yaml_data.get("github_token")

    def get_variables(self) -> dict:
        """Get variables with expansion of environment variables and chained variables.

        Returns:
            Dictionary of resolved variables.
        """
        variables = self._yaml_data.get('variables') or {}

        # Expand environment variables first
        expanded = {k: expand_env_variables(v) for k, v in variables.items()}

        # Resolve variable references iteratively (in order for forward references)
        resolved = {}
        max_iterations = 10  # Prevent infinite loops

        for key, value in expanded.items():
            for _ in range(max_iterations):
                new_value = substitute_variables(value, resolved, 'variables')
                if new_value == value:
                    break
                value = new_value
            resolved[key] = value

        return resolved

    def validate(self) -> None:
        """Validate the configuration.

        This validates entries and variables structure without requiring
        all paths to exist (which depends on the runtime environment).
        """
        entries = self.entries
        variables = self.get_variables()
        entry_validator(entries, variables)

    def __repr__(self) -> str:
        return f"Config(path='{self._config_path}')"


# Keep these for backward compatibility with tests that use them directly
# These functions read from the default config locations (current dir and home dir)


def _get_default_config_paths():
    """Get list of default config file paths to search."""
    return [
        f"./{config_filename}",
        str(Path.home() / config_filename),
    ]


def _read_yaml_data() -> dict:
    """Read YAML data from default config locations.

    Returns the full YAML data dict from the first config file found,
    or empty dict if no file found.
    """
    for config_file in _get_default_config_paths():
        if os.path.exists(config_file):
            try:
                with open(config_file, 'r', encoding='utf-8') as f:
                    data = yaml.safe_load(f)
                    return data or {}
            except (OSError, yaml.YAMLError) as e:
                log.warning(f"Couldn't read config '{config_file}': {e}")
    return {}


def _read_yaml_variables() -> dict:
    """Read variables from default config locations."""
    return _read_yaml_data().get('variables') or {}


def _read_yaml_entries() -> dict:
    """Read entries from default config locations."""
    return _read_yaml_data().get('entries') or {}


def _get_variables() -> dict:
    """Get variables from config, return empty dict if not set.

    Expands environment variables and chained config variables in variable values.
    Variables are processed in order, so later variables can reference earlier ones.
    """
    variables = _read_yaml_variables() or {}

    # Expand environment variables first
    expanded = {k: expand_env_variables(v) for k, v in variables.items()}

    # Resolve variable references iteratively (in order for forward references)
    resolved = {}
    max_iterations = 10  # Prevent infinite loops

    for key, value in expanded.items():
        for _ in range(max_iterations):
            new_value = substitute_variables(value, resolved, 'variables')
            if new_value == value:
                break
            value = new_value
        resolved[key] = value

    return resolved


def _validate_entries_with_variables(value=None):
    """Legacy function - for backward compatibility."""
    return entry_validator(_read_yaml_entries(), _get_variables())
