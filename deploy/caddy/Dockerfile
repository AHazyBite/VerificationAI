# Stage 1: build the React app. Stage 2: Caddy serves it and proxies /api.
FROM node:22-alpine@sha256:2dcba0c1231f6aeb65339ab6c76a46f4c1e5f697de5a48243abdcbf50edbc498 AS build
WORKDIR /src
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM caddy:2-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0
RUN apk upgrade --no-cache \
 && adduser -D -H -u 10001 web \
 && mkdir -p /data /config && chown -R 10001:10001 /data /config \
 # the stock binary carries a capability to bind port 443; we listen on 8443 as a normal user
 && setcap -r /usr/bin/caddy || true
COPY deploy/caddy/Caddyfile /etc/caddy/Caddyfile
COPY --from=build /src/dist /srv
USER 10001
EXPOSE 8443
