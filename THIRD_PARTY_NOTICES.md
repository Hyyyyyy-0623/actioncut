# Third-party notices

ActionCut bundles the following unmodified/patched open-source Python components so the local Jianying draft bridge works offline.

- **jianying-tool 0.5.0** — Apache-2.0, author lhwget, https://pypi.org/project/jianying-tool/ . Vendored from the published wheel. Local patch in `vendor/jianying-tool/src/jianying_tool/vendor/draft_crypto.py`: byte-decrypt/encrypt temp files are created with `tempfile.mkstemp` directly in the configured temp directory instead of inside `TemporaryDirectory`, so isolated Windows sandbox child processes can reopen them. This does not change the on-disk draft format. License is in its `.dist-info/licenses/LICENSE`.
- **pyJianYingDraft 0.3.0** — Apache-2.0, from https://pypi.org/project/pyJianYingDraft/ , installed as a dependency of jianying-tool.
- **pymediainfo 8.0.0**, **imageio 2.39.0**, **uiautomation 2.0.29**, **comtypes 1.5.0**, **typing-extensions 4.16.0** — installed as runtime dependencies of the above; each wheel's license files are retained in `vendor/jianying-tool/src/*.dist-info`.

ActionCut itself calls the user's locally installed Jianying Pro native `videoeditor.dll` for draft JSON encoding support. It does not redistribute Jianying binaries. Jianying/CapCut names and trademarks belong to their owners; this project is unaffiliated and not endorsed by them.

FFmpeg/FFprobe are **not** bundled in this skill archive; the workflow uses a separately installed executable or the `ACTIONCUT_FFMPEG` / `ACTIONCUT_FFPROBE` environment overrides.

