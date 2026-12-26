#!/usr/bin/env bash
set -euo pipefail
if [[ ! -s /etc/kubernetes/kubelet.conf ]]; then
    kubeadm join --config /run/dz12-join.yaml
fi
rm -f /run/dz12-join.yaml
