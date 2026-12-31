# Production web image: build the SPA and serve it with nginx. Build context: the repository root.
FROM node:24-bookworm-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM nginx:1.27-alpine
COPY --from=web /web/dist /usr/share/nginx/html
COPY docker/prod/nginx.conf.template /etc/nginx/templates/default.conf.template
# No password unless the stack asks for one; the filter keeps nginx's own variables intact.
ENV AUTH_REALM=off NGINX_ENVSUBST_FILTER=^AUTH_
EXPOSE 80
