FROM node:24-alpine AS build
WORKDIR /app
COPY frontend/package.json frontend/package-lock.json ./
RUN --mount=type=secret,id=ca,required=false sh -c 'if [ -s /run/secrets/ca ]; then export NODE_EXTRA_CA_CERTS=/run/secrets/ca; fi; PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm ci --no-audit --no-fund'
COPY frontend/ ./
RUN npm run build

FROM alpine:3
# nginx from Alpine itself: it gets security fixes sooner than the nginx images do
RUN --mount=type=secret,id=ca,required=false sh -c 'if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; apk upgrade --no-cache && apk add --no-cache nginx'
COPY frontend/nginx.conf /etc/nginx/nginx.conf
COPY frontend/site.conf.template frontend/api_proxy.conf /etc/nginx/
COPY --from=build /app/dist /usr/share/nginx/html
USER nginx
EXPOSE 8080
# The settings are filled in under /tmp; the rest of the container is read-only.
CMD ["sh", "-c", "sed \"s|\\${TRUSTED_PROXY}|$TRUSTED_PROXY|\" /etc/nginx/site.conf.template > /tmp/site.conf && exec nginx -e stderr -g 'daemon off;'"]
