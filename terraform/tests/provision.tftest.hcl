mock_provider "yandex" {}
mock_provider "archive" {}

variables {
  cloud_id       = "test-cloud"
  folder_id      = "test-folder"
  ssh_public_key = "test-key"
}

run "only_ip_probe" {
  command = plan

  variables {
    probe_only = true
  }

  assert {
    condition = (
      length(yandex_vpc_network.lab) == 0 &&
      length(yandex_vpc_gateway.lab) == 0 &&
      length(yandex_vpc_route_table.egress) == 0 &&
      length(yandex_vpc_subnet.lab) == 0 &&
      length(yandex_vpc_security_group.node) == 0 &&
      length(yandex_compute_instance.node) == 0
    )
    error_message = "The address probe stage must not plan any lab infrastructure."
  }
}

run "full_lab" {
  command = plan

  variables {
    admin_cidrs = ["192.0.2.1/32"]
  }

  assert {
    condition     = length(yandex_compute_instance.node) == 2
    error_message = "The full configuration must include both VMs."
  }
}
