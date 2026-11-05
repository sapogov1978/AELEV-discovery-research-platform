FROM node:22.18.0-alpine AS build
WORKDIR /app
COPY package*.json ./
COPY vendor ./vendor
RUN npm ci --ignore-scripts --install-links
COPY . ./
ARG VITE_KEYCLOAK_URL
ARG VITE_KEYCLOAK_REALM
ARG VITE_KEYCLOAK_CLIENT_ID
ARG VITE_KEYCLOAK_ORIGIN
ARG VITE_PLATFORM_UI_ORIGIN
ENV VITE_KEYCLOAK_URL=$VITE_KEYCLOAK_URL \
    VITE_KEYCLOAK_REALM=$VITE_KEYCLOAK_REALM \
    VITE_KEYCLOAK_CLIENT_ID=$VITE_KEYCLOAK_CLIENT_ID \
    VITE_PLATFORM_UI_ORIGIN=$VITE_PLATFORM_UI_ORIGIN
RUN npm test && npm run build

FROM nginxinc/nginx-unprivileged:1.29.0-alpine
ARG VITE_KEYCLOAK_ORIGIN
ARG VITE_PLATFORM_UI_ORIGIN
COPY nginx.conf /etc/nginx/conf.d/default.conf
RUN keycloak_authority="${VITE_KEYCLOAK_ORIGIN#https://}" \
    && platform_authority="${VITE_PLATFORM_UI_ORIGIN#https://}" \
    && test "${keycloak_authority}" != "${VITE_KEYCLOAK_ORIGIN}" \
    && test "${platform_authority}" != "${VITE_PLATFORM_UI_ORIGIN}" \
    && test -n "${keycloak_authority}" \
    && test -n "${platform_authority}" \
    && test "${keycloak_authority#*/}" = "${keycloak_authority}" \
    && test "${platform_authority#*/}" = "${platform_authority}" \
    && sed -i \
      -e "s|__KEYCLOAK_ORIGIN__|${VITE_KEYCLOAK_ORIGIN}|g" \
      -e "s|__PLATFORM_UI_ORIGIN__|${VITE_PLATFORM_UI_ORIGIN}|g" \
      /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
USER 101:101
