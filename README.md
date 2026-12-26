[![Stand With Ukraine](https://raw.githubusercontent.com/vshymanskyy/StandWithUkraine/main/banner-direct-single.svg)](https://stand-with-ukraine.pp.ua)
[![Made in Ukraine](https://img.shields.io/badge/made_in-Ukraine-ffd700.svg?labelColor=0057b7)](https://stand-with-ukraine.pp.ua)
[![Stand With Ukraine](https://raw.githubusercontent.com/vshymanskyy/StandWithUkraine/main/badges/StandWithUkraine.svg)](https://stand-with-ukraine.pp.ua)
[![Russian Warship Go Fuck Yourself](https://raw.githubusercontent.com/vshymanskyy/StandWithUkraine/main/badges/RussianWarship.svg)](https://stand-with-ukraine.pp.ua)

<img src="media/icon.png" width=256 alt="icon">

# Update Checker

A Python utility for automatically checking and downloading updates for files and GitHub releases. It supports MD5 verification, automatic process management, archive handling, and parallel chunked downloads.

## Features

- **Download and update files from URLs and GitHub releases**
- **Parallel chunked downloads** - Auto-detects large files (≥10MB) and downloads in parallel chunks for faster transfers
- **MD5 checksum verification** - Verify file integrity after download
- **HTTP HEAD optimization** - Skip downloads when file hasn't changed (ETag, Last-Modified, Content-Length checks)
- **Automatic backup of existing files**
- **Process management** - Kill and relaunch capabilities for locked files
- **Commands around an update** - Run your own commands before and after the files are replaced
- **Archive extraction support** - Automatic unzip with optional flatten mode
- **Concurrent processing** - Thread pooling for multiple entries
- **GitHub API support** - Authenticated requests with token to avoid rate limits
- **Typer-based CLI** - Clean command-line interface with auto-completion

## How it works

<details>
<summary>Click to expand flowchart</summary>

```mermaid
flowchart TD
    A[Read Configuration] --> B[For Each Entry]
    B --> C{File Exists?}
    C -->|No| D[Download File]
    C -->|Yes| E{HEAD Check}
    E -->|Unchanged| F[Skip Download]
    E -->|Changed| D
    E -->|Failed| G{MD5 Match?}
    G -->|Match| F
    G -->|No Match| D
    D --> H[Verify MD5]
    H --> H1[Run before_update]
    H1 --> I[Backup Existing]
    I --> J[Update File]
    J --> K{Archive?}
    K -->|Yes| L{Flatten?}
    K -->|No| M{Process Locked?}
    L -->|Yes| L1[Flatten Extraction]
    L -->|No| L2[Normal Extraction]
    L1 --> M
    L2 --> M
    M -->|Yes| N[Kill Process]
    N --> N1[Run after_update]
    N1 --> O{Relaunch?}
    M -->|No| M1[Run after_update]
    M1 --> P{Launch Config?}
    O -->|Yes| Q[Relaunch Application]
    O -->|No| P
    P -->|Yes| R[Launch Application]
    P -->|No| B
    Q --> B
    R --> B
    F --> B
```

</details>

## Getting Started

### Installation

- Without installing, you can run it directly with `uv`:

```bash
uvx --from git+https://github.com/ALERTua/updatechecker updatechecker
```

- Or install it as a `uv` tool:
```bash
uv tool install git+https://github.com/ALERTua/updatechecker
```

- Or clone this repository:
  1. Clone the repository:
     ```bash
     git clone https://github.com/ALERTua/updatechecker.git
     ```
  2. Install [uv](https://docs.astral.sh/uv/getting-started/installation/)
  3. Run:
     ```bash
     uv run updatechecker
     ```

### Configuration

Create `updatechecker.yaml` in `%USERPROFILE%` or in the cloned repository folder. See [updatechecker.example.yaml](updatechecker.example.yaml) for a complete example with detailed comments.

#### Quick Example

```yaml
# Optional: GitHub token for authenticated API requests
github_token: 'ghp_abc123'

variables:
  games_dir: 'D:\Games'
  tools_dir: '{{games_dir}}\Tools'

entries:
  my_tool:
    url: "https://github.com/user/repo"
    git_asset: 'tool.*\.zip'      # Regex pattern for GitHub release asset
    target: '{{tools_dir}}\tool.zip'
    unzip_target: '{{tools_dir}}\tool'
    chunked_download: true         # Enable parallel download for large files
    flatten: true                  # Skip redundant versioned folder in zip

  my_plugin:
    url: "https://github.com/user/plugin"
    git_asset: 'plugin-[\d.]+\.zip'
    target: '{{tools_dir}}\plugin.zip'
    unzip_target: '{{games_dir}}\mods'
    unzip_map:                     # Extract only the bin folder, without the bin/ prefix
      - from: 'bin/'

  my_service:
    url: "https://github.com/user/service"
    git_asset: 'service-windows\.zip'
    target: '{{tools_dir}}\service.zip'
    unzip_target: '{{tools_dir}}\service'
    before_update: 'sc.exe stop my_service'   # Stop the service before its files are replaced
    after_update: 'sc.exe start my_service'
```

#### Top-level Fields

| Field          | Type           | Default                                 | Description |
|----------------|----------------|-----------------------------------------|-------------|
| `entries`      | map            | none                                    | The files to keep up to date. Each key is the name of an entry, and its value holds the options below. |
| `variables`    | map of strings | none                                    | Values that `{{name}}` inserts into the options of each entry. A variable can use an environment variable (`%NAME%`) and a variable defined above it. |
| `github_token` | string         | the `GITHUB_TOKEN` environment variable | The token for the GitHub API. It raises the rate limit and opens private repositories. `--gh-token` overrides it. |

#### Entry Options

An entry accepts only the options below. An unknown option, for example a typo in a name, stops the config validation with an error.

`{{name}}` and `%NAME%` work in `target`, `unzip_target`, `kill_if_locked`, `launch`, `arguments`, `before_update` and `after_update`.

| Option                     | Type           | Default           | Description |
|----------------------------|----------------|-------------------|-------------|
| `url`                      | string         | required          | The URL of the file, or of a GitHub repository together with `git_asset`. |
| `git_asset`                | string         | none              | A regular expression for the name of the release asset. It must match from the start of the name. When several assets match, the most recently updated one is used. |
| `allow_prerelease`         | bool           | `false`           | Use the most recent release, also when it is a pre-release. By default, only the latest stable release is used. |
| `target`                   | string         | required          | The full path of the downloaded file. When it is an existing folder, the file keeps its name from the URL. The folder of the file must exist. |
| `md5`                      | string         | none              | The URL of a text that starts with the MD5 hash of the file. When the hash equals the hash of the local file, the download is skipped. The downloaded file itself is not checked against it. |
| `use_content_length_check` | bool           | `true`            | For a local file that updatechecker has no saved data about: skip the download when its size equals the size on the server. With `false`, such a file is downloaded again. |
| `chunked_download`         | bool           | auto              | `true` downloads in parallel chunks, `false` never does. By default, only large files (10 MB or more) use chunks. |
| `unzip_target`             | string         | none              | The folder to extract the archive to. It is created when it does not exist. Only zip archives are supported. |
| `archive_password`         | string         | none              | The password of an encrypted archive. |
| `flatten`                  | bool           | `false`           | When the archive holds exactly one top-level folder, extract the content of that folder without the folder itself. |
| `unzip_map`                | list           | the whole archive | Extract only the selected files. Each rule has `from`, a pattern over the paths in the archive, and an optional `to`, a folder inside `unzip_target`. It needs `unzip_target` and can't be used with `flatten`. |
| `before_update`            | string or list | none              | One command or a list of commands to run after the download, before the files are replaced. They run only when there is a new version. A failed command is logged, and the update continues. |
| `before_update_timeout`    | number         | `120`             | The time limit of each `before_update` command, in seconds. A command that exceeds it is stopped. |
| `after_update`             | string or list | none              | One command or a list of commands to run after the files are replaced, also when the replacement failed. |
| `after_update_timeout`     | number         | `120`             | The time limit of each `after_update` command, in seconds. A command that exceeds it is stopped. |
| `kill_if_locked`           | string         | none              | The full path of the program to kill when it locks a file that must be replaced. |
| `relaunch`                 | bool           | `false`           | Start the `kill_if_locked` program again when it was killed to replace `target`. |
| `launch`                   | string         | none              | The program to start after a download or an update. It does not start when `kill_if_locked` killed a program to replace `target`. |
| `arguments`                | string         | none              | The command-line arguments for `launch` and for `relaunch`. |
| `variables`                | map of strings | none              | Variables of this entry only. They override the global variables with the same name. |

### CLI Usage

```bash
# Basic usage - check all entries
uv run updatechecker

# Use specific config file
uv run updatechecker --config /path/to/config.yaml

# Process specific entries only
uv run updatechecker --entries entry1,entry2,entry3

# Force re-download (skip HEAD/MD5 checks)
uv run updatechecker --force

# Disable parallel processing
uv run updatechecker --no-async

# Set number of threads for parallel processing
uv run updatechecker --threads 4

# Provide GitHub token for API requests
uv run updatechecker --gh-token ghp_your_token

# Enable verbose output
uv run updatechecker --verbose
```

### CLI Options

| Option               | Short | Description                                                                 |
|----------------------|-------|-----------------------------------------------------------------------------|
| `--config`           | `-c`  | Path to config file (default: `~/updatechecker.yaml`)                       |
| `--async/--no-async` |       | Enable/disable parallel processing (default: enabled)                       |
| `--threads`          | `-t`  | Number of threads for parallel processing (default: CPU count - 1)          |
| `--entries`          | `-e`  | Comma-separated list of entry names to check (default: all)                 |
| `--force`            |       | Force re-download, skip HEAD/MD5 checks                                     |
| `--verbose`          | `-v`  | Enable verbose output (DEBUG log level)                                     |
| `--gh-token`         |       | GitHub token for API requests (overrides config and `GITHUB_TOKEN` env var) |
