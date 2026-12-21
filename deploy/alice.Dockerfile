FROM nginx:stable-alpine

RUN mkdir -p /etc/nginx/templates
COPY --chmod=0444 alice.nginx.conf.template /etc/nginx/templates/default.conf.template
COPY --chmod=0444 alice-nginx.conf /etc/nginx/nginx.conf

ENV VOICE_BIND_PORT=8080
ENV NGINX_ENVSUBST_FILTER=^VOICE_BIND_PORT$
ENV NGINX_ENVSUBST_OUTPUT_DIR=/tmp

USER 101:101
