#!/usr/bin/env bash
set -euo pipefail

role=$1
node_ip=$2
api_ip=10.82.2.10
export DEBIAN_FRONTEND=noninteractive
swapoff -a
sed -i '/^[^#].*[[:space:]]swap[[:space:]]/s/^/#/' /etc/fstab
printf 'overlay\nbr_netfilter\n' >/etc/modules-load.d/dz12.conf
modprobe overlay
modprobe br_netfilter
cat >/etc/sysctl.d/99-dz12-kubernetes.conf <<'SYSCTL'
net.bridge.bridge-nf-call-iptables = 1
net.ipv4.ip_forward = 1
SYSCTL
sysctl --system

echo DZ12_STAGE:base-packages
apt-get update -o Acquire::Retries=3
apt-get -o DPkg::Lock::Timeout=180 install -y containerd curl gpg openssl
install -d /etc/containerd /etc/apt/keyrings
containerd config default >/etc/containerd/config.toml
sed -i 's/SystemdCgroup = false/SystemdCgroup = true/' /etc/containerd/config.toml
systemctl enable containerd
systemctl restart containerd

echo DZ12_STAGE:kubernetes-packages
minor=1.35
repo="https://pkgs.k8s.io/core:/stable:/v${minor}/deb"
curl --fail --silent --show-error --location --retry 4 "$repo/Release.key" |
    gpg --batch --yes --dearmor -o /etc/apt/keyrings/kubernetes.gpg
printf 'deb [signed-by=/etc/apt/keyrings/kubernetes.gpg] %s/ /\n' "$repo" >/etc/apt/sources.list.d/kubernetes.list
apt-get update -o Acquire::Retries=3
version=$(dpkg-query -W -f='${Version}' kubeadm 2>/dev/null || true)
if [[ -z "$version" ]]; then
    version=$(apt-cache policy kubeadm | awk '/Candidate:/ {print $2}')
fi
[[ "$version" == "$minor".* ]]
apt-get -o DPkg::Lock::Timeout=180 install -y "kubeadm=$version" "kubelet=$version" "kubectl=$version"
apt-mark hold kubeadm kubelet kubectl
printf 'KUBELET_EXTRA_ARGS=--node-ip=%s\n' "$node_ip" >/etc/default/kubelet
systemctl enable kubelet

if [[ "$role" == edge && ! -s /etc/kubernetes/admin.conf ]]; then
    echo DZ12_STAGE:control-plane
    kubeadm init --node-name dz12-edge --apiserver-advertise-address "$api_ip" --pod-network-cidr 10.244.0.0/16 \
        --kubernetes-version "v${version%%-*}" --skip-token-print
fi
if [[ "$role" == edge ]]; then
    install -d -m 700 -o ubuntu -g ubuntu /home/ubuntu/.kube
    install -m 600 -o ubuntu -g ubuntu /etc/kubernetes/admin.conf /home/ubuntu/.kube/config
fi
if [[ "$role" == web ]]; then
    install -d -m 755 /var/lib/dz12/wordpress /var/lib/dz12/mariadb
fi
