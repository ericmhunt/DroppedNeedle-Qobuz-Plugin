# DroppedNeedle Qobuz Plugin

Search Qobuz for albums or individual tracks and download them through DroppedNeedle. In DroppedNeedle, the source is shown as **`PLUGIN:QOBUZ`**.

This is an early, unofficial integration. Its API behavior is based in part on the direct Qobuz client in [QobuzDLX](https://github.com/L-at-nnes/qobuzdlx.web), and may change if Qobuz changes its services. If you want a more full-featured Qobuz experience, check out the [QobuzDLX repository](https://github.com/L-at-nnes/qobuzdlx.web).


## Install

1. In DroppedNeedle, open **Settings → Plugins**.
2. Enter `https://github.com/ericmhunt/DroppedNeedle-Qobuz-Plugin` and install the repository.
3. Enable **Qobuz** and provide your Qobuz user ID and auth token.

Plugins run with the server user's filesystem and network permissions, so review the code before enabling it.

## Set up your Qobuz login

Provide your Qobuz user ID and auth token, see [here](https://github.com/ImAiiR/QobuzDownloaderX/wiki/Logging-In-(The-Alternate-Way)) for documentation on how to find those details.  The plugin verifies that the token belongs to that user ID; both fields are required. Do not use your actual Qobuz credentials as that is not supported.

The auth token is marked as a secret setting and encrypted by DroppedNeedle at rest. It is sent in an HTTP header, never in a URL or search result. Enter it only in DroppedNeedle's settings; never share it in issues, chats, logs or screenshots.

The plugin does not include Qobuz app IDs or app secrets. At runtime, it fetches the public Qobuz Web Player page and JavaScript bundle and extracts candidate values in memory. It uses the app ID for account requests; when downloading, it tests the extracted secret candidates with a signed request for a track and keeps a successful candidate in memory. It does not rehost the bundle or save or log the extracted values. Qobuz may change the bundle and break this process.

## What works—and what does not

- **Track search and download:** supported.
- **Album search and download:** supported. Albums are fetched in pages and downloaded sequentially; files are only exposed after the complete album succeeds. A failed or cancelled album download removes its staged files.
- **Audio quality:** `flac24_max` (default), `flac24`, `flac16`, or `mp3_320`. Qobuz may return a different supported format; the filename follows the format it reports. Unknown formats are rejected.
- **Transfer limits:** 512 MiB per track; 100 tracks and 1 GiB per album; 110 seconds per album enqueue (the host limit is 120 seconds). The HTTP helper buffers one track at a time, so slow or large downloads can fail. Downloads cannot resume, and progress is reported after enqueue completes.

## Development

The tests are offline. They use synthetic metadata, file bytes, HTTP responses, and a stand-in for the DroppedNeedle SDK; they do not contact Qobuz or use real credentials.

Create a local environment and install the pinned development checks once. The same script runs locally and in CI:

```bash
python -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
bash scripts/check.sh
```

This runs Ruff, isort (Black profile), unit tests, Python compilation, and manifest validation. GitHub Actions runs it for pushes and pull requests to `main`.

## License

This project is released under the [MIT License](LICENSE). Notices for the QobuzDLX project that informed this implementation are in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## Disclaimer & legal

Use this software at your own risk. **To the fullest extent permitted by applicable law, the maintainers are not responsible or liable for how you use this plugin**, including downloads, account actions or restrictions, service interruptions, data loss, or other consequences. The software is provided **“as is,” without warranties of any kind**. Nothing in this notice excludes or limits liability where applicable law does not allow it to be excluded or limited; this notice is not legal advice.

This project does not include:

- Code to bypass Qobuz region restrictions or other access controls.
- Qobuz app IDs or app secrets embedded in the project.

The plugin retrieves candidate app IDs and secrets from JavaScript served publicly by Qobuz's Web Player at runtime; it does not publish or rehost those values or the JavaScript bundle. The maintainer's position is that scraping publicly available data does not violate the U.S. Computer Fraud and Abuse Act, citing Ninth Circuit Court of Appeals case #17-16783, page 29. This is the maintainer's statement, not legal advice, and has not been independently reviewed for this README.

DroppedNeedle-Qobuz-Plugin uses Qobuz's API but is not endorsed, certified, sponsored, or approved by Qobuz. It has no partnership with Qobuz. Qobuz and its brand are trademarks of their respective owner.

By using this plugin, you agree to the [Qobuz API Terms of Use](http://static.qobuz.com/apps/api/QobuzAPI-TermsofUse.pdf).
