FROM node:22.18.0-alpine@sha256:1b2479dd35a99687d6638f5976fd235e26c5b37e8122f786fcd5fe231d63de5b AS build
WORKDIR /app
COPY package*.json ./
COPY vendor ./vendor
RUN npm ci --ignore-scripts --install-links
COPY . ./
ARG AELEV_DSS_PLATFORM_UI_ORIGIN
ARG AELEV_DSS_KEYCLOAK_URL
ARG AELEV_DSS_KEYCLOAK_REALM
ARG AELEV_DSS_KEYCLOAK_CLIENT_ID
ENV VITE_AELEV_DSS_PLATFORM_UI_ORIGIN=$AELEV_DSS_PLATFORM_UI_ORIGIN \
    VITE_AELEV_DSS_KEYCLOAK_URL=$AELEV_DSS_KEYCLOAK_URL \
    VITE_AELEV_DSS_KEYCLOAK_REALM=$AELEV_DSS_KEYCLOAK_REALM \
    VITE_AELEV_DSS_KEYCLOAK_CLIENT_ID=$AELEV_DSS_KEYCLOAK_CLIENT_ID
RUN npm test -- --maxWorkers=1 \
    && npm run build \
    && grep -R -F -q "$AELEV_DSS_PLATFORM_UI_ORIGIN" dist/assets \
    && grep -R -F -q "$AELEV_DSS_KEYCLOAK_URL" dist/assets \
    && grep -R -F -q "$AELEV_DSS_KEYCLOAK_CLIENT_ID" dist/assets

FROM nginxinc/nginx-unprivileged:1.29.0-alpine@sha256:82dcf28da5a8cd97d43e8f8a64de766658b0c5fb9072368c5f0a9048c417a934 AS runtime
USER 0:0
RUN apk upgrade --no-cache
ARG AELEV_DSS_PLATFORM_UI_ORIGIN
ARG AELEV_DSS_KEYCLOAK_ORIGIN
COPY nginx.conf /etc/nginx/conf.d/default.conf
RUN platform_authority="${AELEV_DSS_PLATFORM_UI_ORIGIN#https://}" \
    && keycloak_authority="${AELEV_DSS_KEYCLOAK_ORIGIN#https://}" \
    && test "${platform_authority}" != "${AELEV_DSS_PLATFORM_UI_ORIGIN}" \
    && test -n "${platform_authority}" \
    && test "${keycloak_authority}" != "${AELEV_DSS_KEYCLOAK_ORIGIN}" \
    && test -n "${keycloak_authority}" \
    && test "${platform_authority#*/}" = "${platform_authority}" \
    && test "${keycloak_authority#*/}" = "${keycloak_authority}" \
    && sed -i -e "s|__PLATFORM_UI_ORIGIN__|${AELEV_DSS_PLATFORM_UI_ORIGIN}|g" \
      -e "s|__KEYCLOAK_ORIGIN__|${AELEV_DSS_KEYCLOAK_ORIGIN}|g" /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
USER 101:101
