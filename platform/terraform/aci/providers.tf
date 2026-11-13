terraform {
  required_version = ">= 1.6"
  required_providers {
    aci = {
      source  = "CiscoDevNet/aci"
      # Exact on purpose (ADR-023): a provider upgrade is what makes Terraform plan a
      # delete-and-recreate, so it must arrive as a reviewed change, never by itself.
      # Raising it: mirror the new version to the runner first (the lab VM cannot reach the
      # registry), then run a plan and read it before anyone approves.
      version = "2.20.0"
    }
  }
}

provider "aci" {
  username = var.aci_username
  password = var.aci_password
  url      = var.aci_url
  insecure = var.aci_insecure
}
