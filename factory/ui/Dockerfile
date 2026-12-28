# syntax=docker/dockerfile:1.7
FROM node:24-alpine@sha256:c20202e30389495313c0525dea9595a486ff2b09dda6bdf40bf95706e2498a54 AS build
WORKDIR /opt/canvas
ADD --checksum=sha256:9d618a12ff28e7b7014fd4937720131d56cbcf98f0c4d73b1188a8a4274344a9 https://codeload.github.com/OpenHands/OpenHands/tar.gz/refs/tags/v1.60.0 /tmp/source.tar.gz
RUN tar -xzf /tmp/source.tar.gz --strip-components=1 -C /opt/canvas && rm /tmp/source.tar.gz
# Rebuild browser assets with the patched dependency lock, not the npm package's
# prebuilt assets. The source and MIT license remain otherwise unchanged.
COPY package.json package-lock.json ./
RUN npm ci --ignore-scripts
RUN npm audit --omit=dev --audit-level=high
ENV NODE_OPTIONS=--max-old-space-size=3072
RUN npm run build

FROM node:24-alpine@sha256:c20202e30389495313c0525dea9595a486ff2b09dda6bdf40bf95706e2498a54
WORKDIR /opt/canvas
COPY --from=build /opt/canvas/build ./build
COPY --from=build /opt/canvas/scripts ./scripts
COPY --from=build /opt/canvas/config ./config
COPY --from=build /opt/canvas/LICENSE ./LICENSE
# Match the upstream static server's runtime dependencies. The browser assets
# are already bundled; desktop tooling and build dependencies are not shipped.
COPY --from=build /opt/canvas/node_modules/sirv ./node_modules/sirv
COPY --from=build /opt/canvas/node_modules/@polka ./node_modules/@polka
COPY --from=build /opt/canvas/node_modules/mrmime ./node_modules/mrmime
COPY --from=build /opt/canvas/node_modules/totalist ./node_modules/totalist
COPY --from=build /opt/canvas/node_modules/httpxy ./node_modules/httpxy
COPY --from=build /opt/canvas/node_modules/ws ./node_modules/ws
ENV HOME=/tmp
USER node
EXPOSE 3000
# Frontend only: does not launch a local agent or automation server, and never
# receives a model key, session API key, Jira token or GitHub credential.
ENTRYPOINT ["node", "scripts/static-server.mjs", "--dir", "build", "--host", "0.0.0.0", "--port", "3000", "--reject-prefix", "/api", "--reject-prefix", "/sockets", "--reject-prefix", "/server_info"]
