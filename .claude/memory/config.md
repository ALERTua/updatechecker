---
name: config
description: Read this file before you add or change an entry option, the `Entry` model or the variable substitution.
metadata:
  type: project
---

- Two lists name the path fields that get the variable substitution: `path_fields` in `config.entry_validator` and `path_fields` in `updatechecker.prepare_entry`. Change both lists together. If they differ, a configuration passes the validation and fails at the run, or the reverse.
- A path inside an archive is not a path field. Do not add it to `path_fields`, because a `{{variable}}` or a `%ENV%` in it has no meaning.
- A new entry option needs four changes: the field of `Entry`, a row in the table "Entry Options" of `README.md`, a section or a line in `updatechecker.example.yaml`, and tests.
- `Entry` refuses an option that conflicts with another option, with a `model_validator`. It does not pick one of the two in silence.
