# Project memory index: updatechecker

Read this index from the top. A line with no link is the full rule.

- Run Python only through `uv run`, from the repository root.
- `updatechecker.yaml` in the repository root is the personal configuration of the user, and git ignores it. Do not copy a value from it into a tracked file, because the repository is public. Use `updatechecker.example.yaml` in tests and documentation.
- Use no standard library API that is newer than Python 3.10, because CI tests 3.10 to 3.14. An example is `PurePath.full_match`, which exists from 3.13.
- The index of git holds `.github/dependabot.yml` and `src/updatechecker/constants.py` with CRLF line ends, and `.gitattributes` asks for LF. Thus `git status` shows both files as changed in each new working copy. Do not stage them together with another change.
- [Configuration and entries](config.md) — a new or changed entry option, the `Entry` model, the variable substitution, the path fields
- [Archives](archives.md) — `process_archive`, `unzip_file`, `flatten`, the retries and `kill_if_locked` around the unzip
