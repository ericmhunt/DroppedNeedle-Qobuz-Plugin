# DroppedNeedle Qobuz Plugin

Search Qobuz for individual tracks and download them through DroppedNeedle. In DroppedNeedle, the source is shown as **`PLUGIN:QOBUZ`**. The plugin connects directly to Qobuz; it does not require or contact a QobuzDLX server.

This is an early, unofficial integration. Its API behavior is based in part on the direct Qobuz client in [QobuzDLX](https://github.com/L-at-nnes/qobuzdlx.web), and may change if Qobuz changes its services. If you want a more full-featured Qobuz experience, check out the [QobuzDLX repository](https://github.com/L-at-nnes/qobuzdlx.web).

> QobuzDLX is a separate project; this plugin does not connect to a QobuzDLX server.

## Install

1. In DroppedNeedle, open **Settings → Plugins**.
2. Enter `https://github.com/ericmhunt/DroppedNeedle-Qobuz-Plugin` and install the repository.
3. Enable **Qobuz** and configure one of the login methods below.

The repository must be public and contain the plugin files before DroppedNeedle can install it from that URL. Plugins run with the server user's filesystem and network permissions, so review the code before enabling it.

## Set up your Qobuz login

Enter credentials for exactly one login method; the plugin detects which method to use from the fields you fill in:

- **Username and password:** provide your Qobuz username or email and password. Leave the user ID and auth token blank.
- **User ID and auth token:** provide your user ID and auth token. The plugin checks that the token belongs to that user ID. Leave the username and password blank.

If both methods are filled in, or neither pair is complete, the plugin reports a configuration error rather than guessing.

The password and auth token are marked as secret settings and encrypted by DroppedNeedle at rest. Password login is sent as a form POST; the token is sent in an HTTP header. Neither is placed in search-result data or a URL. Enter credentials only in DroppedNeedle's settings—do not post them in issues, chat, logs, screenshots, or test fixtures.

The plugin does not include Qobuz app IDs or app secrets. At runtime, it fetches the public Qobuz Web Player page and JavaScript bundle and extracts candidate values in memory. It uses the app ID for account requests; when downloading, it tests the extracted secret candidates with the signed request for the selected track and keeps a successful candidate in memory. It does not rehost the bundle or save or log the extracted values. Qobuz may change the bundle and break this process.

## What works—and what does not

- **Track search and download:** supported.
- **Album search and download:** not implemented.
- **Audio quality:** `flac24_max` (default), `flac24`, `flac16`, or `mp3_320`. Qobuz may return a different supported format; the filename follows the format it reports. Unknown formats are rejected.
- **Transfer limits:** downloads are buffered in memory, limited to 512 MiB per track, and performed during an enqueue operation with DroppedNeedle's 120-second time limit. Slow or large downloads can fail. Resume and progressive download status are not supported.
- **Live compatibility:** not yet verified with a Qobuz account. QobuzDLX uses browser TLS emulation, but DroppedNeedle's documented HTTP helper does not expose TLS fingerprint settings. This plugin sends browser-like headers but cannot reproduce that TLS behavior, so Qobuz may reject requests even when the credentials are valid. No TLS or access-control workaround is included.

## Development

The tests are offline. They use synthetic metadata, file bytes, HTTP responses, and a stand-in for the DroppedNeedle SDK; they do not contact Qobuz or use real credentials.

```bash
python -m unittest discover -s tests -v
python -m compileall -q plugin.py qobuz_api.py tests
```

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
