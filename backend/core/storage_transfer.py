"""Transfer sizing negotiation for new attempts, never mutable upload authority."""

import os

from core.agent_scope import vm_workload_unavailable
from core.s3_ownership import StorageOwnershipError
from core.storage_wire import TRANSFER_PROFILE_32

CAPABILITY = "kubevirt_transfer_profiles"
VM_OFFERS = {
    "backup_method",
    "incremental",
    "stream_through",
    "local_output",
    "s3_recovery_restore",
    "s3_recovery_restore_namespaces",
    CAPABILITY,
    "kubevirt_native_disk_profiles",
    "kubevirt_restore_profiles",
}
HEARTBEAT_FIELDS = VM_OFFERS | {
    "vm_workload_status",
    "vm_workload_available",
    "file_workload_status",
    "managed_file_sets",
    "managed_file_storage",
    "storage_admission_used_percent",
}


def select_transfer_profile(agent):
    desired = os.getenv("KUBEVIRT_TRANSFER_PROFILE", TRANSFER_PROFILE_32)
    if desired not in ("legacy", TRANSFER_PROFILE_32):
        raise StorageOwnershipError("Unsupported installation transfer profile")
    if agent is None:
        raise StorageOwnershipError("Source agent is unavailable")
    capabilities = agent.capabilities or {}
    if type(capabilities) is not dict:
        raise StorageOwnershipError("Invalid agent transfer capabilities")
    profiles = capabilities.get(CAPABILITY, [])
    if (
        type(profiles) is not list
        or len(profiles) > 8
        or any(type(p) is not str for p in profiles)
        or len(set(profiles)) != len(profiles)
    ):
        raise StorageOwnershipError("Invalid agent transfer capabilities")
    if (
        desired == TRANSFER_PROFILE_32
        and capabilities.get("provider") == "kubevirt"
        and TRANSFER_PROFILE_32 in profiles
    ):
        return TRANSFER_PROFILE_32
    return None


def refreshed_capabilities(previous, reported):
    # These offers describe this heartbeat. A restart, disconnect or downgrade
    # can withdraw them simply by omitting them from the next observation.
    previous = previous or {}
    result = {
        key: value for key, value in previous.items() if key not in HEARTBEAT_FIELDS
    }
    result.update(reported)
    unavailable = vm_workload_unavailable(result)
    if unavailable:
        for key in VM_OFFERS:
            result.pop(key, None)
    if result.get("provider") != previous.get("provider") or unavailable:
        # Registration-only features belong to the provider that reported them.
        for key in ("checkpoints", "block_jobs"):
            if key not in reported or unavailable:
                result.pop(key, None)
    return result
