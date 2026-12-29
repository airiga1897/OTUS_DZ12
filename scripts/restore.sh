#!/usr/bin/env bash
set -euo pipefail
umask 077
work=/var/lib/dz12-restore
manifests=/etc/kubernetes/manifests
export KUBECONFIG=/etc/kubernetes/admin.conf
install -d -m 700 "$work/static"
if ! command -v crictl >/dev/null; then
    DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=180 install -y -o Acquire::Retries=3 cri-tools
fi
image=$(awk '$1=="image:" {print $2; exit}' "$work/kubernetes/manifests/etcd.yaml")
case "$image" in registry.k8s.io/etcd:*) ;; *) exit 1 ;; esac

before=$(kubectl get namespace portal --ignore-not-found -o name)
if [[ -n "$before" ]]; then
    echo 'Ошибка: пространство имён portal уже существует до восстановления' >&2
    exit 1
fi
echo 'До восстановления: пространство имён portal отсутствовало'
echo DZ12_STAGE:restore-stop
ctr -n k8s.io images pull "$image" >/dev/null
mv "$manifests"/*.yaml "$work/static/"
for attempt in $(seq 1 45); do
    running=$(crictl --runtime-endpoint unix:///run/containerd/containerd.sock ps -o json)
    if [[ $(python3 -c 'import json,sys; names={c["metadata"]["name"] for c in json.load(sys.stdin)["containers"]}; print(len(names & {"etcd","kube-apiserver","kube-controller-manager","kube-scheduler"}))' <<<"$running") == 0 ]]; then
        stopped=true
        break
    fi
    sleep 2
done
if [[ "${stopped:-false}" != true ]]; then
    echo 'Ошибка: статические поды управляющего узла продолжают работать' >&2
    exit 1
fi

echo DZ12_STAGE:restore-etcd
ctr -n k8s.io run --rm --mount type=bind,src=/var/lib,dst=/restore,options=rbind:rw \
    "$image" dz12-recovery /usr/local/bin/etcdutl snapshot restore \
    /restore/dz12-restore/etcd.db --name dz12-edge \
    --initial-advertise-peer-urls https://10.82.2.10:2380 \
    --initial-cluster dz12-edge=https://10.82.2.10:2380 \
    --initial-cluster-token dz12-restore --bump-revision 1000000000 --mark-compacted \
    --data-dir /restore/etcd-restored
sed -i 's@path: /var/lib/etcd$@path: /var/lib/etcd-restored@' "$work/static/etcd.yaml"
grep -q 'path: /var/lib/etcd-restored$' "$work/static/etcd.yaml"
mv "$work/static/"*.yaml "$manifests/"
echo DZ12_STAGE:restore-api
for attempt in $(seq 1 60); do
    if kubectl --request-timeout=4s get --raw=/readyz >/dev/null 2>&1; then break; fi
    sleep 3
done
kubectl --request-timeout=5s get --raw=/readyz
gateway=$(kubectl -n portal get deployment/nginx-ingress --ignore-not-found -o name)
kubectl -n portal get "${gateway:-deployment/traefik}" -o name
kubectl -n portal get deploy/wordpress deploy/mariadb svc/wordpress svc/mariadb \
    ingress/portal configmap/portal configmap/portal-materials configmap/portal-endpoint \
    pvc/wordpress pvc/mariadb secret/portal secret/portal-tls -o name
kubectl get pv/dz12-wordpress pv/dz12-mariadb -o name
original_revision=$(python3 -c 'import json; print(json.load(open("/var/lib/dz12-restore/status.json"))["revision"])')
kubectl -n kube-system exec etcd-dz12-edge -- etcdctl --endpoints=https://127.0.0.1:2379 \
    --cacert=/etc/kubernetes/pki/etcd/ca.crt --cert=/etc/kubernetes/pki/etcd/healthcheck-client.crt \
    --key=/etc/kubernetes/pki/etcd/healthcheck-client.key endpoint status -w json |
    python3 -c 'import json,sys; revision=json.load(sys.stdin)[0]["Status"]["header"]["revision"]; assert int(revision)>=1000000000+int(sys.argv[1]), "Не подтверждена ревизия восстановленного etcd"; print("Ревизия восстановленного etcd:", revision)' "$original_revision"
