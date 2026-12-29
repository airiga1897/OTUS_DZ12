terraform {
  required_version = ">= 1.6"
  required_providers {
    yandex = {
      source  = "yandex-cloud/yandex"
      version = "0.244.0"
    }
    archive = {
      source = "hashicorp/archive"
    }
  }
}

provider "yandex" {
  cloud_id  = var.cloud_id
  folder_id = var.folder_id
}

variable "cloud_id" { type = string }
variable "folder_id" { type = string }
variable "ssh_public_key" { type = string }
variable "zone" {
  type    = string
  default = "ru-central1-a"
}
variable "admin_cidrs" {
  type    = set(string)
  default = []
  validation {
    condition     = alltrue([for cidr in var.admin_cidrs : can(cidrnetmask(cidr)) && endswith(cidr, "/32")])
    error_message = "Use individual IPv4 /32 addresses."
  }
}
variable "probe_only" {
  type    = bool
  default = false
}

locals {
  nodes = {
    edge = "10.82.2.10"
    web  = "10.82.1.11"
  }
  active_nodes = var.probe_only ? {} : local.nodes
  ingress = {
    edge = {
      admin_ssh = { ports = [22], sources = var.admin_cidrs }
      portal    = { ports = [80, 443], sources = var.admin_cidrs }
      cluster   = { ports = [6443, 10250], sources = toset(["${local.nodes.web}/32"]) }
    }
    web = {
      private = { ports = [22, 10250], sources = toset(["${local.nodes.edge}/32"]) }
    }
  }
}

data "archive_file" "probe" {
  type                    = "zip"
  source_content          = file("${path.module}/../functions/ip_probe.py")
  source_content_filename = "index.py"
  output_path             = "${path.module}/.terraform/ip-probe.zip"
}

resource "yandex_function" "ip_probe" {
  name              = "otus-dz12-ip-probe"
  folder_id         = var.folder_id
  runtime           = "python312"
  entrypoint        = "index.handler"
  memory            = 128
  execution_timeout = 5
  user_hash         = data.archive_file.probe.output_sha256

  content {
    zip_filename = data.archive_file.probe.output_path
  }
  log_options {
    disabled = true
  }
}

data "yandex_compute_image" "ubuntu" {
  count  = var.probe_only ? 0 : 1
  family = "ubuntu-2404-lts"
}

resource "yandex_vpc_network" "lab" {
  count = var.probe_only ? 0 : 1
  name  = "otus-dz12"
}

resource "yandex_vpc_gateway" "lab" {
  count = var.probe_only ? 0 : 1
  name  = "otus-dz12-nat"
  shared_egress_gateway {}
}

resource "yandex_vpc_route_table" "egress" {
  count      = var.probe_only ? 0 : 1
  name       = "otus-dz12-egress"
  network_id = yandex_vpc_network.lab[0].id
  static_route {
    destination_prefix = "0.0.0.0/0"
    gateway_id         = yandex_vpc_gateway.lab[0].id
  }
}

resource "yandex_vpc_subnet" "lab" {
  for_each       = local.active_nodes
  name           = "otus-dz12-${each.key}"
  network_id     = yandex_vpc_network.lab[0].id
  zone           = var.zone
  route_table_id = each.key == "web" ? yandex_vpc_route_table.egress[0].id : null
  v4_cidr_blocks = [each.key == "web" ? "10.82.1.0/24" : "10.82.2.0/24"]
}

resource "yandex_vpc_security_group" "node" {
  for_each   = local.active_nodes
  name       = "otus-dz12-${each.key}"
  network_id = yandex_vpc_network.lab[0].id

  dynamic "ingress" {
    for_each = flatten([for rule in local.ingress[each.key] : [
      for port in rule.ports : { port = port, sources = rule.sources }
    ]])
    content {
      protocol       = "TCP"
      port           = ingress.value.port
      v4_cidr_blocks = ingress.value.sources
    }
  }

  ingress {
    protocol       = "UDP"
    port           = 8472
    v4_cidr_blocks = [each.key == "edge" ? "${local.nodes.web}/32" : "${local.nodes.edge}/32"]
  }

  egress {
    protocol       = "ANY"
    v4_cidr_blocks = ["0.0.0.0/0"]
  }
}

resource "yandex_compute_instance" "node" {
  for_each    = local.active_nodes
  name        = "dz12-${each.key}"
  zone        = var.zone
  platform_id = "standard-v3"

  lifecycle {
    precondition {
      condition     = length(var.admin_cidrs) > 0
      error_message = "Confirm the operator IPv4 through the probe before creating VMs."
    }
  }

  resources {
    cores  = 2
    memory = 4
  }

  boot_disk {
    initialize_params {
      image_id = data.yandex_compute_image.ubuntu[0].id
      type     = "network-hdd"
      size     = 20
    }
  }

  network_interface {
    subnet_id          = yandex_vpc_subnet.lab[each.key].id
    ip_address         = each.value
    nat                = each.key == "edge"
    security_group_ids = [yandex_vpc_security_group.node[each.key].id]
  }

  metadata = {
    ssh-keys  = "ubuntu:${var.ssh_public_key}"
    user-data = <<-CLOUD
      #cloud-config
      ssh_fp_console_blacklist: []
      ssh_key_console_blacklist: []
      runcmd:
        - [sh, -c, 'cat /etc/ssh/ssh_host_ed25519_key.pub > /dev/ttyS0']
    CLOUD
  }
}

output "edge_public_ip" {
  value = var.probe_only ? null : yandex_compute_instance.node["edge"].network_interface[0].nat_ip_address
}

output "probe_id" {
  value = yandex_function.ip_probe.id
}
