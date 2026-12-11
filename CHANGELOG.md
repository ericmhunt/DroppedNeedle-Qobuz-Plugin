# Changelog

## 0.3.0 — 2026-12-11

### Added

- Add Qobuz album search and full-album downloads while retaining individual-track search and download.
- Fetch complete album track listings with pagination and save album tracks sequentially with disc/track numbering.
- Stage album files and roll back partial outputs on provider errors, local failures, timeouts, or cancellation.
- Enforce limits of 100 tracks, 512 MiB per track, 1 GiB per album, and 110 seconds per album enqueue.

### Security

- Tighten media URL validation to reject non-HTTPS URLs, embedded credentials, nonstandard ports, local hostnames, and non-global IP addresses.
- Add a shared local/CI check script for Ruff, isort, unit tests, compilation, and manifest validation.

### Validation

- Offline unit tests cover album parsing, pagination, authentication headers, download lifecycle, limits, and rollback.
- The maintainer confirmed a successful live full-album download. This manual smoke test is separate from automated tests and does not establish compatibility across accounts or environments.

## 0.2.2 — 2026-12-11

### Changed

- Make user ID and auth token the only supported login method; remove username/password settings and the password-login request path.

### Validation

- Ruff and isort (Black profile), offline unit tests, Python compilation, and manifest parsing pass.
- The maintainer reports a successful live single-track download using user-ID/token authentication; no credentials are included here.

## 0.2.1 — 2026-12-11

### Fixed

- Authenticate before checking Qobuz Web Player app-secret candidates; test candidates against the requested track using the account token instead of an unauthenticated probe.

### Validation

- Offline unit tests, Python compilation, and manifest parsing pass.
- No live Qobuz account or native DroppedNeedle host smoke test was used for this release.

## 0.2.0 — 2026-12-11

### Changed

- Detect the Qobuz login method from the configured credentials; the separate login-method text field is no longer needed.
- Require exactly one complete credential pair: username and password, or user ID and auth token. Incomplete or mixed credentials now produce a clear configuration error.
- Clarify the login instructions in the README and plugin settings.

### Validation

- Offline unit tests, Python compilation, and manifest parsing pass.
- No live Qobuz account or native DroppedNeedle host smoke test was used for this release.
