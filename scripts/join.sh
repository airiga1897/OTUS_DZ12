#!/usr/bin/env bash
set -euo pipefail
if [[ ! -s /etc/kubernetes/kubelet.conf ]]; then
    echo DZ12_STAGE:worker-join
    kubeadm join --config /run/dz12-join.yaml
fi
rm -f /run/dz12-join.yaml
