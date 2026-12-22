---
name: code-autoglue
description: "[code] Write OpenTofu that uses the GlueOps/autoglue provider (autoglue_* resources: clusters, servers, node pools, SSH keys, DNS, attachments) and authenticate to the AutoGlue API. Use when editing autoglue_* resources in opentofu-module-GlueKube-* or other modules, or scripting against the AutoGlue API."
---

# AutoGlue in code

AutoGlue is the system of record and orchestrator for GlueKube clusters: cluster, servers, node
pools, DNS and SSH keys. Running actions on a cluster and reaching it is `ops-gluekube-ssh`.

> Doc drift: `autoglue/agents.md` still describes AutoGlue as managing **K3s** and using the
> Archer job queue. Current behavior is GlueKube (kubeadm) clusters and River jobs. Follow the
> code, not that file.

## Auth

| Method | Headers | Provider attributes / env |
|---|---|---|
| Org machine credentials | `X-ORG-KEY` + `X-ORG-SECRET` | `org_key`, `org_secret` / `AUTOGLUE_ORG_KEY`, `AUTOGLUE_ORG_SECRET` |
| User API key | `X-API-KEY` + `X-Org-ID` | `api_key`, `org_id` / `AUTOGLUE_API_KEY`, `AUTOGLUE_ORG_ID` |
| Bearer JWT | `Authorization: Bearer` + `X-Org-ID` | `bearer_token`, `org_id` / `AUTOGLUE_BEARER_TOKEN` |

- Base URL: `https://autoglue.glueopshosted.com/api/v1` (provider default, `AUTOGLUE_BASE_URL`).
- `org_id` is required with an API key or bearer token. Org key/secret already imply the org.
- Errors are JSON `{code, message}` with snake_case codes. `org_required` means the org could
  not be resolved: send `X-Org-ID`.
- Credentials come from env or `TF_VAR_*`, never literals in `.tf`, tfvars or shell history.
  Never echo them.
- `cluster-<id>-bastion` keys are **ephemeral**: AutoGlue mints a fresh one, with a TTL, every
  time it prepares a bastion. Don't reuse one in your own automation.

## Provider (`GlueOps/autoglue`)

The resources the GlueKube modules actually use, in dependency order:

```
autoglue_ssh_key ─┐
autoglue_server ──┴─> autoglue_node_pool ─> autoglue_node_pool_servers / _labels / _taints / _annotations
autoglue_label, autoglue_taint, autoglue_annotation ─┘
autoglue_domain ─> autoglue_record_set
autoglue_cluster ─> autoglue_cluster_bastion, autoglue_cluster_node_pools,
                    autoglue_cluster_captain_domain, autoglue_cluster_control_plane_record_set
```

Also available: `autoglue_credential`, `autoglue_load_balancer`,
`autoglue_cluster_{apps,glueops}_load_balancer`, `autoglue_cluster_kubeconfig`,
`autoglue_cluster_metadata`, plus data sources (`autoglue_clusters`, `autoglue_servers`,
`autoglue_node_pool`, `autoglue_domains`, `autoglue_record_sets`, ...). Check the provider's
`docs/resources/<name>.md` for exact attributes rather than guessing.

- `*_servers`, `*_labels`, `*_taints`, `*_annotations` and `cluster_*` resources are
  **attachments**: a set of IDs that the provider diffs and attaches/detaches. Removing an ID
  detaches the object. It does not delete it.
- **Secrets in state:** the `autoglue_ssh_key_download` data source puts private key material
  in state (`autoglue_ssh_key` itself exposes only the public key and fingerprint). Use the
  download only with an encrypted, access-controlled backend, and mark outputs `sensitive`.
- **`tofu destroy` deletes the SSH keys in AutoGlue and the local downloaded key files.** Warn
  before any destroy that includes them. `/plan-review` flags it.
- Pin the provider to an exact version, like the GlueKube modules do.
