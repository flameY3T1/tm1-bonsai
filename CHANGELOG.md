# Changelog

Versions follow [PEP 440](https://peps.python.org/pep-0440/) (`0.1.0a1` is the
Git tag `v0.1.0-alpha`).

## 0.1.0a1 (2026-12-22)

First public version, a prototype. See the warning in the README.

- Read and write back `.dim` and `.cub` of TM1 / Planning Analytics v11, byte
  for byte, without a running server.
- Steps for a run file: `delete_elements`, `keep_elements` (also one year),
  `delete_cells`, `delete_cube`, `rename_elements`, `anonymize_elements`,
  `anonymize_attribute`, `delete_clients`, `randomize_cube`, `remove_feeders`.
- References follow along: rules, processes, views, subsets, attribute values,
  private folders and uploaded workbooks.
- A run copies the source, sets chores inactive, writes a new `tm1s.cfg`,
  points folders in processes elsewhere and ends with a residue search.
- Check before the run (`--check`, `--strict`), browser page for building and
  starting a run, comparison of two data folders.
