# OpenHands UI build

This builds the MIT-licensed Agent Canvas v1.60.0 source archive, checked by
SHA-256 in `Dockerfile`. `LICENSE` is retained from that source.

The upstream prebuilt npm assets use an affected DOMPurify version. Our
`package.json` changes the existing DOMPurify override to 3.5.0, and the lock file
contains compatible `npm audit fix` updates. We also pin `ws` to 8.23.4 for the
static server. The frontend is rebuilt from source because
overriding dependencies beside an already-built npm bundle would not fix it.

Production dependency audit on 2026-12-31: zero vulnerabilities. The upstream
development toolchain still reports advisories in desktop/test-only tools; those
dependencies are pruned from the runtime image. The build receives no credentials.

The image starts only the upstream frontend. It does not start agent execution
or OpenHands automation locally. Use a private browser origin, add the separately
forwarded Automation gateway (or direct runtime without Automate) as a backend, and enter its session key in the UI. Do not mount
Jira, GitHub, OpenRouter or production application credentials into this image.

To update, fetch the new version's source, review the dependency changes, rebuild
its assets and run the container smoke check. Do not replace the source build
with the upstream prebuilt npm package without rechecking the bundled versions.
