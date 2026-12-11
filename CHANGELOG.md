# Changelog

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
