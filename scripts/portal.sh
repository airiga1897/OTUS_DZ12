#!/usr/bin/env bash
set -euo pipefail
export KUBECONFIG=/etc/kubernetes/admin.conf
cd /opt/dz12
umask 077
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT

host=$1
kubectl apply -f kubernetes/namespace.yaml
if ! kubectl -n portal get secret portal --ignore-not-found -o name | grep -q '^secret/portal$'; then
    {
        printf 'database-password=%s\n' "$(openssl rand -hex 32)"
        printf 'database-root-password=%s\n' "$(openssl rand -hex 32)"
        printf 'admin-password=%s\n' "$(openssl rand -hex 24)"
    } >"$stage/secret.env"
    kubectl -n portal create secret generic portal --from-env-file="$stage/secret.env"
fi

tls=/var/lib/dz12/tls
install -d -m 700 "$tls"
renewed=false
if [[ ! -s "$tls/key" || ! -s "$tls/cert" ]] ||
   ! openssl x509 -in "$tls/cert" -noout -checkend 86400 >/dev/null ||
   ! openssl x509 -in "$tls/cert" -noout -checkip "$host" |
        grep -q 'does match certificate'; then
    openssl req -x509 -newkey rsa:3072 -nodes -days 365 -subj "/CN=$host" \
        -addext "subjectAltName=IP:$host" -addext 'basicConstraints=critical,CA:FALSE' \
        -keyout "$stage/key" -out "$stage/cert"
    install -m 600 "$stage/key" "$tls/key"
    install -m 644 "$stage/cert" "$tls/cert"
    renewed=true
fi
kubectl -n portal create secret tls portal-tls --key="$tls/key" --cert="$tls/cert" \
    --dry-run=client -o yaml | kubectl apply --server-side -f -
install -m 644 -o ubuntu -g ubuntu "$tls/cert" /home/ubuntu/portal.crt
old_url=$(kubectl -n portal get configmap portal-endpoint --ignore-not-found -o jsonpath='{.data.url}')
kubectl -n portal create configmap portal-endpoint --from-literal="url=https://$host" \
    --dry-run=client -o yaml | kubectl apply -f -
kubectl -n portal create configmap portal-materials --from-file=portal \
    --dry-run=client -o yaml | kubectl apply -f -
kubectl apply -f kubernetes/storage.yaml -f kubernetes/portal.yaml
if [[ -n "$old_url" && "$old_url" != "https://$host" ]]; then
    kubectl -n portal rollout restart deployment/wordpress
fi
kubectl -n portal rollout status deployment/mariadb --timeout=300s
kubectl -n portal rollout status deployment/wordpress --timeout=300s
kubectl -n portal exec deployment/wordpress -- su -s /bin/sh www-data -c 'php /opt/portal/install.php'
kubectl apply -f kubernetes/ingress.yaml
if [[ "$renewed" == true ]]; then
    kubectl -n portal rollout restart deployment/traefik
fi
kubectl -n portal rollout status deployment/traefik --timeout=300s

install -m 755 scripts/backup.sh /usr/local/sbin/dz12-backup
cat >/etc/systemd/system/dz12-backup.service <<'UNIT'
[Unit]
Description=OTUS DZ12 Kubernetes configuration backup
After=kubelet.service

[Service]
Type=oneshot
ExecStart=/usr/local/sbin/dz12-backup
UNIT
cat >/etc/systemd/system/dz12-backup.timer <<'UNIT'
[Unit]
Description=Daily OTUS DZ12 Kubernetes configuration backup

[Timer]
OnCalendar=daily
Persistent=true

[Install]
WantedBy=timers.target
UNIT
systemctl daemon-reload
systemctl enable --now dz12-backup.timer
systemctl start dz12-backup.service
