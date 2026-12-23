FROM postgres:18-alpine
RUN --mount=type=secret,id=ca,required=false sh -c 'if [ -s /run/secrets/ca ]; then export SSL_CERT_FILE=/run/secrets/ca; fi; apk upgrade --no-cache'
# gosu only serves to switch from root to postgres. The container starts as postgres, so it is not needed.
RUN rm -f /usr/local/bin/gosu
USER postgres
