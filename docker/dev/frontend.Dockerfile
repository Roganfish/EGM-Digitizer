# Dev frontend image: Vite dev server. Build context: ./frontend; node_modules stays in the container.
FROM node:24-bookworm-slim
ARG HOST_UID=1000
ARG HOST_GID=1000
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci --no-audit --no-fund && chown -R ${HOST_UID}:${HOST_GID} /app/node_modules
EXPOSE 5173
CMD ["npm", "run", "dev", "--", "--host", "0.0.0.0", "--port", "5173"]
