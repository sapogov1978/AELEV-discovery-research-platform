FROM node:22.18.0-alpine AS build
WORKDIR /app
COPY package*.json ./
COPY vendor ./vendor
RUN npm ci --ignore-scripts --install-links
COPY . ./
ARG AELEV_DSS_PLATFORM_UI_ORIGIN
ENV VITE_AELEV_DSS_PLATFORM_UI_ORIGIN=$AELEV_DSS_PLATFORM_UI_ORIGIN
RUN npm test -- --maxWorkers=1 \
    && npm run build \
    && grep -R -F -q "$AELEV_DSS_PLATFORM_UI_ORIGIN" dist/assets

FROM nginxinc/nginx-unprivileged:1.29.0-alpine
ARG AELEV_DSS_PLATFORM_UI_ORIGIN
COPY nginx.conf /etc/nginx/conf.d/default.conf
RUN platform_authority="${AELEV_DSS_PLATFORM_UI_ORIGIN#https://}" \
    && test "${platform_authority}" != "${AELEV_DSS_PLATFORM_UI_ORIGIN}" \
    && test -n "${platform_authority}" \
    && test "${platform_authority#*/}" = "${platform_authority}" \
    && sed -i "s|__PLATFORM_UI_ORIGIN__|${AELEV_DSS_PLATFORM_UI_ORIGIN}|g" /etc/nginx/conf.d/default.conf
COPY --from=build /app/dist /usr/share/nginx/html
EXPOSE 8080
USER 101:101
