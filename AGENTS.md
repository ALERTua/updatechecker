# AGENTS.md

Guidance for AI coding agents in this repository. Make small changes, make sure that each claim agrees with the code, and obey the boundaries at the end.

## Project memory

The traps and the decisions with their reasons are in the project memory. Before you start a task, read this file: [.claude/memory/MEMORY.md](.claude/memory/MEMORY.md).

## Project overview

updatechecker downloads new versions of files and of GitHub release assets. It can unzip an archive, stop a program that locks the file and start the program again. Each entry of a YAML configuration describes one file. See `README.md` for the user view and `updatechecker.example.yaml` for each option.

## Repository layout

| Path                                    | What it holds                                                          |
|-----------------------------------------|------------------------------------------------------------------------|
| `src/updatechecker/cli.py`              | the typer CLI: `updatechecker`                                         |
| `src/updatechecker/config.py`           | the `Entry` model, the variable substitution, `Config`                 |
| `src/updatechecker/updatechecker.py`    | the run of each entry: download, archive, kill and relaunch            |
| `src/updatechecker/common_tools.py`     | process helpers, `unzip_file`, the archive detection                   |
| `src/updatechecker/downloader/`         | the HTTP and GitHub downloaders and their factory                      |
| `tests/`                                | the pytest suite                                                       |
| `updatechecker.example.yaml`            | an example configuration that describes each option                    |
| `script/`                               | a git submodule with shared scripts                                    |
| `justfile`                              | the task runner                                                        |

## Commands

The project uses [uv](https://docs.astral.sh/uv/) and [just](https://github.com/casey/just). Run each command from the repository root. Run Python only through `uv run`.

- `just install`: after a clone, and after a change of the dependencies.
- `just lint`: after each code change. It formats the code and fixes the lint findings.
- `just test`: after each change.
- `just pre`: before you finish a change. It runs all pre-commit hooks, the full test suite too.
- `just run <args>`: runs `updatechecker`. `just help` lists all recipes.

## Code style

- Python 3.10 or later (`requires-python = ">=3.10"`). CI tests each version from 3.10 to 3.14.
- Ruff with line length 120 and the configuration in `pyproject.toml`.
- A comment states a constraint in one line. Write only English in the code, the comments and the commit messages.
- A comment, a docstring or a name never refers to a plan, an issue number or a review round. It states the rule itself.

## Testing

- Make each test independent of the network and of the configuration of the user. Build archives and configurations in `tmp_path` or a temporary folder.
- Do not change production code to make a test pass. Put the difference into the test code.

## Agent boundaries

- Ask the user before you run a git command that changes the repository. Examples are `add`, `commit`, `push`, `reset`, `checkout`, `stash` and `restore`.
- The repository is public. Put no personal data and no value of one machine into a tracked file.
