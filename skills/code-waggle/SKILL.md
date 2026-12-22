---
name: code-waggle
description: "[code] Use GlueOps Waggle, the placement oracle and ledger for Proxmox VMs (which hypervisor and vmid each VM of a pool gets). Use when writing OpenTofu with the glueops/waggle provider (waggle_pools, waggle_pool_placements, waggle_placements, waggle_slots, waggle_datacenters), working on opentofu-module-GlueKube-Proxmox node pools, calling the Waggle API, or debugging capacity/placement errors."
---

# Waggle (using it)

Waggle decides **where** VMs go. It does **not** create them. You declare a pool and Waggle
places `desired_count` VMs across a datacenter's hypervisors and reserves a vmid for each.
OpenTofu (`bpg/proxmox`) then creates one VM per placement.

## Model

| Object | Meaning |
|---|---|
| datacenter | a Proxmox cluster: URL + API token (token is write-only; the API returns only `HasToken`) |
| hypervisor | one PVE node: cpu/ram/disk `total`, `reserved`, `used`, and `schedulable` |
| slot | a VM size: `vcpu`, `ram_gb`, `disk_gb` |
| pool | datacenter + slot + `desired_count` (+ optional JSON metadata) |
| placement | one VM → one hypervisor, with a `vmid` (nullable until written back) |

## Placement rules

- **Spread:** each VM goes to the hypervisor holding the fewest VMs of that pool. Ties go to the
  one with the most bookable CPU.
- **All or nothing:** if the whole pool can't fit, nothing is placed and you get a capacity
  error. Partial pools don't happen.
- **Grow** places only the new VMs. **Shrink** releases placements newest first (LIFO). Choose
  `for_each` keys so the VM that disappears is the one Waggle released.
- **Bookable = effective total − reserved − used − consumed**, per resource:
  - CPU starts from `cpu_effective_total` = physical cores × `cpu_overcommit_ratio` (rounded
    down; ratio seeded from the datacenter, 1.0 = no overcommit). RAM and disk use the physical
    totals.
  - `used` is non-Waggle guests found by discovery; `consumed` is every Waggle placement on that
    hypervisor, across **all** pools.
  - The API's `cpu_bookable` / `ram_gb_bookable` / `disk_gb_bookable` are exactly what the
    scheduler uses. A VM needs all three to fit on one hypervisor.
- `used` is refreshed only by discovery (`POST /datacenters/{id}/discover`). If placements look
  wrong after manual changes in Proxmox, run discovery first. `reserved` survives rediscovery.
- `schedulable = false` drains a hypervisor from future placements.

## Provider (`glueops/waggle`)

```hcl
provider "waggle" {
  endpoint = var.waggle_endpoint   # full URL incl. /api/v1; the default is the bare path
  api_key  = var.waggle_api_key    # or token (JWT); pass via TF_VAR_/env
}
```

The flow used in `opentofu-module-GlueKube-Proxmox` (`modules/waggle`, `modules/gluekube/node.tf`):

```hcl
data "waggle_slots" "s" { name = var.waggle_slot_name }          # size → cpu/ram/disk

resource "waggle_pools" "nodes" {                                 # declare the pool
  name          = "${var.cluster_name}-${var.name}-${var.role}"
  datacenter_id = var.waggle_datacenter_id
  slot_id       = data.waggle_slots.s.id
  desired_count = var.node_count
}

data "waggle_pool_placements" "nodes" {                           # read hypervisor + vmid
  pool_id = waggle_pools.nodes.id                                 # known after apply → reads during apply
}

# proxmox_virtual_environment_vm with for_each over the placements:
#   node_name = <placement>.hypervisor_name, vm_id = <placement>.vmid

resource "waggle_placements" "workers" {                          # record the real vmid back
  for_each     = local.nodes
  placement_id = ...
  vmid         = proxmox_virtual_environment_vm.cluster_node[each.key].vm_id
  depends_on   = [proxmox_virtual_environment_vm.cluster_node]
  lifecycle { ignore_changes = [placement_id] }
}
```

- **Only `desired_count` can be updated on `waggle_pools`.** Changing `name`, `datacenter_id`
  or `slot_id` replaces the pool, which releases and re-places every VM, and that replaces the
  VMs. Flag this in any plan that shows a pool replacement.
- Resizing a pool changes which placements exist. Check the plan for VM **replacements** you
  didn't expect, not only additions or removals.
- The clone template's VMID must not collide with VMIDs Waggle reserves.
- `pools.name` is not unique in Waggle, so look pools up by ID, not name.

## API

- Auth: `Authorization: Bearer <JWT or wgl_… org API key>` (the key is shown once). The
  server requires the `Bearer ` prefix for both. Base path `/api/v1`. Fleet routes
  (datacenters, hypervisors, slots, pools, placements) accept either. Org and member admin
  and minting API keys need a JWT.
- Typical automation: create datacenter → discover → create slots → create pool → read
  placements → create VMs → `PATCH /placements/{id}` with the vmid.
- Discovery can run async (`?async`). It is coalesced per org + datacenter.

## Check capacity before a resize: `/waggle-capacity`

Run it before raising `desired_count` or adding a pool. It replays Waggle's scheduler on the
live bookable figures and shows where each new VM would land, the largest count that fits,
and which resource runs out. It is read-only (GET requests only).

```sh
python3 scripts/capacity.py --datacenter <id> --slot <name|id> --count 3          # new pool
python3 scripts/capacity.py --pool <pool-id> --desired 6                          # grow a pool
```

It reads `WAGGLE_ENDPOINT` and `WAGGLE_API_KEY` or `WAGGLE_TOKEN` (falling back to the
`TF_VAR_waggle_*` names). Exit 0 fits, 1 does not fit, 2 error.

## Debugging

- **Capacity error on create/resize** (`insufficient capacity: requested N, can place M`):
  run `/waggle-capacity`. Look for `schedulable=false` nodes, large `reserved`, a low overcommit
  ratio, or stale `used` (run discovery).
- **Placements with null vmid:** the write-back (`waggle_placements` / PATCH) didn't run,
  usually because a VM failed to create earlier in the same apply.
- **Unbalanced pool:** spreading is decided per placement at the time it was placed. Earlier
  placements don't move when hypervisors are added.
