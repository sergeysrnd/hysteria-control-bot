# Hestia-managed static owner Mini App. Dedicated to tgbot.batldc.ru.
server {
    listen %ip%:%proxy_port%;
    server_name %domain_idn% %alias_idn%;
    root %docroot%;
    error_log /var/log/%web_system%/domains/%domain%.error.log error;
    include %home%/%user%/conf/web/%domain%/nginx.forcessl.conf*;
    location ^~ /.well-known/acme-challenge/ { root %docroot%; }
    location / { return 301 https://$host$request_uri; }
    location ~ /\. { deny all; }
    include %home%/%user%/conf/web/%domain%/nginx.conf_*;
}
