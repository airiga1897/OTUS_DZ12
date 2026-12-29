#!/usr/bin/env bash
set -euo pipefail
export KUBECONFIG=/etc/kubernetes/admin.conf
cd /opt/dz12
umask 077
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT

host=$1
echo DZ12_STAGE:portal-config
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
if [[ ! -s "$tls/key" || ! -s "$tls/cert" ]] ||
   ! openssl x509 -in "$tls/cert" -noout -checkend 86400 >/dev/null ||
   ! openssl x509 -in "$tls/cert" -noout -checkip "$host" |
        grep -q 'does match certificate'; then
    openssl req -x509 -newkey rsa:3072 -nodes -days 365 -subj "/CN=$host" \
        -addext "subjectAltName=IP:$host" -addext 'basicConstraints=critical,CA:FALSE' \
        -keyout "$stage/key" -out "$stage/cert"
    install -m 600 "$stage/key" "$tls/key"
    install -m 644 "$stage/cert" "$tls/cert"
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
echo DZ12_STAGE:portal-pods
kubectl -n portal rollout status deployment/mariadb --timeout=300s
kubectl -n portal rollout status deployment/wordpress --timeout=300s
echo DZ12_STAGE:portal-materials
expected=$(sha256sum portal/install.php portal/materials.xml | cut -d ' ' -f1)
# A running pod can still see the previous ConfigMap immediately after apply.
for attempt in {1..36}; do
    if mounted=$(kubectl -n portal exec deployment/wordpress -- \
        sha256sum /opt/portal/install.php /opt/portal/materials.xml | cut -d ' ' -f1) &&
        [[ "$mounted" == "$expected" ]]; then
        break
    fi
    if [[ "$attempt" == 36 ]]; then
        echo 'WordPress не получил актуальные файлы материалов' >&2
        exit 1
    fi
    sleep 5
done
kubectl -n portal exec deployment/wordpress -- su -s /bin/sh www-data -c 'php /opt/portal/install.php'
echo DZ12_STAGE:portal-ingress
# Release the host ports on systems deployed with the previous manifests.
kubectl -n portal delete deployment/traefik deployment/portal-http --ignore-not-found
sed "s|\${PORTAL_URL}|https://$host|g" kubernetes/http.yaml | kubectl apply -f -
kubectl apply -f kubernetes/ingress.yaml
kubectl -n portal rollout status deployment/nginx-ingress --timeout=300s
kubectl -n portal delete configmap/traefik-tls configmap/portal-http \
    rolebinding/traefik role/traefik serviceaccount/traefik --ignore-not-found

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
echo DZ12_STAGE:portal-backup
systemctl start dz12-backup.service
