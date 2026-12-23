"""Which PVCs may be deleted during a node rotation. Shared by iac_guard.py (which denies any
other PVC delete) and skills/ops-gluekube/scripts/rotation.py (which only suggests these).

The operators agreed that only the platform's own prometheus, loki and vault PVCs may be
deleted so their pod can start on a new node; they rebuild from their other replicas. Both
conditions must hold: a platform namespace, and prometheus/loki/vault in the namespace, the PVC
name or its owner's name. Anything else is treated as customer data.
"""

import re

PLATFORM_NS_PREFIX = "glueops-core"
DELETABLE_PVC_APPS = re.compile(r"prometheus|loki|vault", re.I)


def pvc_deletable(ns: str, pvc: str, owner: str = "") -> bool:
    return ns.startswith(PLATFORM_NS_PREFIX) and bool(
        DELETABLE_PVC_APPS.search(ns) or DELETABLE_PVC_APPS.search(pvc) or DELETABLE_PVC_APPS.search(owner))
