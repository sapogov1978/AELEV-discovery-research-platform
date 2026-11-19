FROM node:22.18.0-alpine@sha256:1b2479dd35a99687d6638f5976fd235e26c5b37e8122f786fcd5fe231d63de5b AS build
WORKDIR /app
COPY package*.json ./
COPY vendor ./vendor
RUN npm ci --ignore-scripts --install-links
COPY . ./
ARG AELEV_ASC_KEYCLOAK_URL
ARG AELEV_ASC_KEYCLOAK_REALM
ARG AELEV_ASC_KEYCLOAK_CLIENT_ID
ARG AELEV_ASC_KEYCLOAK_ORIGIN
ARG AELEV_ASC_PLATFORM_UI_ORIGIN
ENV AELEV_ASC_KEYCLOAK_URL=$AELEV_ASC_KEYCLOAK_URL \
    AELEV_ASC_KEYCLOAK_REALM=$AELEV_ASC_KEYCLOAK_REALM \
    AELEV_ASC_KEYCLOAK_CLIENT_ID=$AELEV_ASC_KEYCLOAK_CLIENT_ID \
    AELEV_ASC_PLATFORM_UI_ORIGIN=$AELEV_ASC_PLATFORM_UI_ORIGIN
RUN npm test -- --maxWorkers=1 && npm run build

FROM nginxinc/nginx-unprivileged:1.29.0-alpine@sha256:82dcf28da5a8cd97d43e8f8a64de766658b0c5fb9072368c5f0a9048c417a934 AS runtime
USER 0:0
RUN apk upgrade --no-cache
ARG AELEV_ASC_KEYCLOAK_ORIGIN
ARG AELEV_ASC_PLATFORM_UI_ORIGIN
COPY nginx.conf /etc/nginx/conf.d/default.conf
COPY api-proxy.conf /etc/aelev/advance-screening-api-proxy.conf
COPY ui-listener.conf /etc/aelev/advance-screening-ui-listener.conf
RUN keycloak_authority="${AELEV_ASC_KEYCLOAK_ORIGIN#https://}" \
    && platform_authority="${AELEV_ASC_PLATFORM_UI_ORIGIN#https://}" \
    && test "${keycloak_authority}" != "${AELEV_ASC_KEYCLOAK_ORIGIN}" \
    && test "${platform_authority}" != "${AELEV_ASC_PLATFORM_UI_ORIGIN}" \
    && test -n "${keycloak_authority}" \
    && test -n "${platform_authority}" \
    && test "${keycloak_authority#*/}" = "${keycloak_authority}" \
    && test "${platform_authority#*/}" = "${platform_authority}" \
    && sed -i \
      -e "s|__KEYCLOAK_ORIGIN__|${AELEV_ASC_KEYCLOAK_ORIGIN}|g" \
      -e "s|__PLATFORM_UI_ORIGIN__|${AELEV_ASC_PLATFORM_UI_ORIGIN}|g" \
      /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080 8443
USER 101:101
