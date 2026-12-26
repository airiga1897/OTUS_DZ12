#!/usr/bin/env bash
set -euo pipefail
export KUBECONFIG=/etc/kubernetes/admin.conf
umask 077
backup_dir=/var/lib/dz12/backup
install -d -m 700 -o ubuntu -g ubuntu "$backup_dir"
exec 9>/run/lock/dz12-backup.lock
flock -w 120 9
tmp=$(mktemp -d)
snapshot="dz12-snapshot-$$.db"
trap 'rm -rf "$tmp"' EXIT
data_dir=$(kubectl -n kube-system get pod etcd-dz12-edge \
    -o jsonpath='{.spec.volumes[?(@.name=="etcd-data")].hostPath.path}')
[[ "$data_dir" == /var/lib/etcd || "$data_dir" == /var/lib/etcd-restored ]]
trap 'rm -f "$data_dir/$snapshot"; rm -rf "$tmp"' EXIT

etcd() {
    kubectl -n kube-system exec etcd-dz12-edge -- "$@"
}
etcd etcdctl --endpoints=https://127.0.0.1:2379 \
    --cacert=/etc/kubernetes/pki/etcd/ca.crt \
    --cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt \
    --key=/etc/kubernetes/pki/etcd/healthcheck-client.key \
    snapshot save "/var/lib/etcd/$snapshot"
etcd etcdutl snapshot status "/var/lib/etcd/$snapshot" -w json >"$tmp/status.json"
mv "$data_dir/$snapshot" "$tmp/etcd.db"
kubectl -n portal get deployment,service,ingress,configmap,pvc -o yaml >"$tmp/portal.yaml"
kubectl get pv dz12-wordpress dz12-mariadb -o yaml >"$tmp/volumes.yaml"
tar -czf "$tmp/cluster.tar.gz" -C "$tmp" etcd.db status.json portal.yaml volumes.yaml \
    -C /etc kubernetes/pki kubernetes/manifests kubernetes/admin.conf
install -m 600 -o ubuntu -g ubuntu "$tmp/cluster.tar.gz" "$backup_dir/.latest.tar.gz"
mv -f "$backup_dir/.latest.tar.gz" "$backup_dir/latest.tar.gz"
