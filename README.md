# Violet Audio plugins

The plugin catalog dMix Companion's Programmer shows in Plugins › Browse.

- `index.json` lists the plugins (edited by hand).
- `manifest.json` holds a SHA-256 for every plugin file; the Programmer refuses anything that doesn't match.
  After changing a plugin: `git add` it, run `python3 scripts/build_manifest.py`, commit both.
