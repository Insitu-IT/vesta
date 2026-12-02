/** Provider identity comes from reported capabilities, never host naming. */
export function agentProvider(agent) {
    const provider = agent.capabilities?.provider || agent.metrics?.provider;
    if (['kubevirt', 'libvirt', 'none'].includes(provider)) return provider;
    return {kubevirt_pull_transaction: 'kubevirt', native_push: 'libvirt'}[agent.capabilities?.backup_method] || 'unknown';
}
export function agentProviderLabel(agent) {
    return {kubevirt: 'KubeVirt', libvirt: 'Native libvirt', none: 'Linux'}[agentProvider(agent)];
}

export function agentWorkloadNotices(agent) {
    const notices = [];
    const vm = agent.capabilities?.vm_workload_status;
    if (['connection_unavailable', 'runtime_unavailable', 'invalid_uri', 'activation_unavailable'].includes(vm)
        || (vm === 'not_installed' && agentProvider(agent) === 'libvirt')) {
        notices.push({key: `agents.workload_vm_${vm}`, warning: true});
    }
    if (agent.capabilities?.file_workload_status === 'unconfigured') {
        notices.push({key: 'agents.workload_files_unconfigured', warning: false});
    }
    if (agent.capabilities?.file_workload_status === 'available') {
        notices.push({key: 'agents.workload_files_available', warning: false});
    }
    return notices;
}

export function selectedNamespaces(value, installed) {
    const selected = value.split(/[\s,]+/).map(s => s.trim()).filter(Boolean);
    if (selected.some(s => !/^[a-z0-9](?:[-a-z0-9]*[a-z0-9])?$/.test(s) || s.length > 63) || new Set(selected).size !== selected.length) throw new Error('agents.scope_invalid');
    if (!Array.isArray(installed) || selected.some(s => !installed.includes(s))) throw new Error('agents.scope_outside');
    return selected;
}
