#!/usr/bin/env python3
"""Read-only Waggle capacity check: would N more VMs of a slot fit, and where would they go?

It replays Waggle's scheduler (internal/service/placement.go, planPlacements) on the live
bookable figures the API reports. Those already subtract reserved, discovered guests and every
existing Waggle placement, and CPU already includes the overcommit ratio. Each VM goes to the
schedulable hypervisor with the fewest VMs of this pool, ties broken by most remaining CPU.
Placement is all-or-nothing: if one VM does not fit, the pool create/resize fails.

Only GET requests. Credentials from WAGGLE_ENDPOINT and WAGGLE_API_KEY or WAGGLE_TOKEN
(falling back to TF_VAR_waggle_endpoint / TF_VAR_waggle_api_key / TF_VAR_waggle_token).

  capacity.py --datacenter DC_ID --slot NAME_OR_ID --count N      # a new pool of N
  capacity.py --pool POOL_ID --desired M                          # grow an existing pool to M
  capacity.py ... --hypervisors-json F --slots-json F [--placements-json F] [--pool-json F]  # offline

Exit codes: 0 fits, 1 does not fit, 2 error.
"""

import argparse
import json
import os
import sys
import urllib.error
import urllib.request


def fail(msg):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(2)


def env(*names):
    for n in names:
        if os.environ.get(n):
            return os.environ[n]
    return None


class Api:
    def __init__(self):
        self.base = env("WAGGLE_ENDPOINT", "TF_VAR_waggle_endpoint")
        self.cred = env("WAGGLE_API_KEY", "TF_VAR_waggle_api_key", "WAGGLE_TOKEN", "TF_VAR_waggle_token")
        if not self.base or not self.cred:
            fail("set WAGGLE_ENDPOINT (e.g. https://waggle.example.com/api/v1) and WAGGLE_API_KEY or WAGGLE_TOKEN")
        self.base = self.base.rstrip("/")

    def get(self, path):
        req = urllib.request.Request(self.base + path, headers={
            "Authorization": f"Bearer {self.cred}", "Accept": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            fail(f"GET {path}: HTTP {e.code} {e.read()[:300].decode(errors='replace')}")
        except urllib.error.URLError as e:
            fail(f"GET {path}: {e.reason}")


def items(doc):
    return doc.get("items", doc) if isinstance(doc, dict) else doc


def load(path):
    with open(path) as f:
        return json.load(f)


def plan(hvs, slot, count, pool_counts):
    """Port of planPlacements. Returns (assignments, fit, ok, work)."""
    work = [{
        "id": h["id"], "name": h["name"],
        "cpu": h["cpu_bookable"], "ram": h["ram_gb_bookable"], "disk": h["disk_gb_bookable"],
        "pool": pool_counts.get(h["id"], 0), "new": 0,
    } for h in sorted(hvs, key=lambda h: h["name"])]  # the scheduler loads them ORDER BY name
    c = (slot["vcpu"], slot["ram_gb"], slot["disk_gb"])

    def fits(w):
        return w["cpu"] >= c[0] and w["ram"] >= c[1] and w["disk"] >= c[2]

    for placed in range(count):
        best = None
        for w in work:
            if not fits(w):
                continue
            if best is None or w["pool"] < best["pool"] or (w["pool"] == best["pool"] and w["cpu"] > best["cpu"]):
                best = w
        if best is None:
            return placed, False, work
        best["cpu"] -= c[0]
        best["ram"] -= c[1]
        best["disk"] -= c[2]
        best["pool"] += 1
        best["new"] += 1
    return count, True, work


def max_fit(hvs, slot, pool_counts, cap=10000):
    fit, _, _ = plan(hvs, slot, cap, pool_counts)
    return fit


def binding(hvs, slot):
    """Which resource stops the next VM on each schedulable hypervisor, after the plan."""
    reasons = []
    for w in hvs:
        short = [r for r, have, need in (("cpu", w["cpu"], slot["vcpu"]), ("ram", w["ram"], slot["ram_gb"]),
                                         ("disk", w["disk"], slot["disk_gb"])) if have < need]
        if short:
            reasons.append(f"{w['name']}: {'/'.join(short)}")
    return reasons


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--datacenter", help="datacenter id (a new pool)")
    p.add_argument("--slot", help="slot name or id (a new pool)")
    p.add_argument("--count", type=int, help="VMs to add")
    p.add_argument("--pool", help="existing pool id (grow it)")
    p.add_argument("--desired", type=int, help="the pool's new desired_count")
    p.add_argument("--hypervisors-json"), p.add_argument("--slots-json")
    p.add_argument("--placements-json"), p.add_argument("--pool-json")
    p.add_argument("--json", action="store_true")
    a = p.parse_args()

    offline = bool(a.hypervisors_json)
    api = None if offline else Api()
    get = (lambda path, f: load(f)) if offline else (lambda path, f: api.get(path))

    pool_counts, pool = {}, None
    if a.pool:
        pool = get(f"/pools/{a.pool}", a.pool_json)
        placements = items(get(f"/pools/{a.pool}/placements", a.placements_json))
        for pl in placements:
            pool_counts[pl["hypervisor_id"]] = pool_counts.get(pl["hypervisor_id"], 0) + 1
        current = len(placements)
        if a.desired is None:
            fail("--pool needs --desired")
        count = a.desired - current
        datacenter, slot_key = pool["datacenter_id"], pool["slot_id"]
        if count <= 0:
            print(f"desired {a.desired} ≤ current {current}: shrinking needs no capacity "
                  f"(it releases {current - a.desired} placement(s), newest first)")
            return 0
    else:
        if not (a.datacenter and a.slot and a.count):
            fail("give --datacenter, --slot and --count, or --pool and --desired")
        datacenter, slot_key, count, current = a.datacenter, a.slot, a.count, 0

    slots = items(get("/slots", a.slots_json))
    slot = next((s for s in slots if s["id"] == slot_key), None) or \
        next((s for s in slots if s["name"] == slot_key), None)
    if not slot:
        fail(f"slot {slot_key!r} not found (have: {', '.join(s['name'] for s in slots)})")

    all_hvs = [h for h in items(get(f"/hypervisors?datacenter_id={datacenter}", a.hypervisors_json))
               if h.get("datacenter_id", datacenter) == datacenter]
    hvs = [h for h in all_hvs if h.get("schedulable", True)]
    excluded = [h["name"] for h in all_hvs if not h.get("schedulable", True)]
    never_synced = [h["name"] for h in hvs if not h.get("last_synced_at")]

    fit, ok, work = plan(hvs, slot, count, pool_counts)
    biggest = max_fit(hvs, slot, pool_counts)
    result = {
        "slot": {k: slot[k] for k in ("name", "vcpu", "ram_gb", "disk_gb")},
        "requested": count, "fits": ok, "fit": fit, "max_additional": biggest,
        "existing_in_pool": current,
        "placement": [{"hypervisor": w["name"], "new": w["new"], "pool_total": w["pool"],
                       "left": {"cpu": w["cpu"], "ram_gb": w["ram"], "disk_gb": w["disk"]}} for w in work],
        "excluded_unschedulable": excluded, "never_synced": never_synced,
        "blocked_by": binding(work, slot),
    }
    if a.json:
        print(json.dumps(result, indent=2))
        return 0 if ok else 1

    s = result["slot"]
    target = f"pool {a.pool} ({current} → {a.desired})" if a.pool else f"new pool in datacenter {datacenter}"
    print(f"Waggle capacity check (read-only): {count} × {s['name']} "
          f"({s['vcpu']} vCPU, {s['ram_gb']} GB RAM, {s['disk_gb']} GB disk) for {target}\n")
    print(f"{'hypervisor':<24}{'new':>5}{'pool':>6}   left after: cpu  ram_gb  disk_gb")
    for w in result["placement"]:
        l = w["left"]
        print(f"{w['hypervisor']:<24}{w['new']:>5}{w['pool_total']:>6}   {l['cpu']:>15}{l['ram_gb']:>8}{l['disk_gb']:>9}")
    if excluded:
        print(f"\nexcluded (schedulable=false): {', '.join(excluded)}")
    if never_synced:
        print(f"never discovered (used may be 0 and wrong): {', '.join(never_synced)}")
    if ok:
        print(f"\nOK: all {count} fit. At most {biggest} more of this slot would fit in total.")
    else:
        print(f"\nDOES NOT FIT: only {fit} of {count} can be placed, so Waggle places none "
              f"(insufficient capacity: requested {count}, can place {fit}).")
        print(f"Short on: {'; '.join(result['blocked_by']) or 'no schedulable hypervisors'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
