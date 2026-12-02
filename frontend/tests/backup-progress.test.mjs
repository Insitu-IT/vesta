import test from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import {readFile} from 'node:fs/promises';

async function harness() {
    const calls = [], timers = [], nodes = new Map();
    for (const name of ['.progress-bar', '.backup-progress-text', '.backup-status', '.backup-transfer-text', '.backup-dispatch']) {
        nodes.set(name, {style: {}, textContent: '', setAttribute(name, value) {this[name] = value;}});
    }
    const context = vm.createContext({console, window: {t: key => key, vnbui: {currentUserRole: 'viewer', refreshPage() {}}},
        AbortController,
        setInterval: callback => {timers.push(callback); return timers.length;}, clearInterval() {},
    });
    const source = await readFile(new URL('../src/pages/backups.js', import.meta.url), 'utf8');
    const module = new vm.SourceTextModule(source, {context});
    const apiClient = {get: async (path, params) => {
        calls.push([path, params]);
        return {total: 1, items: [{kind: 'vm', id: 'upload',
            status: 'uploading', progress: 12,
            storage_progress: {bytes_transferred: 8, total_bytes: 64, phase: 'uploading'}}]};
    }};
    const dispatchModule = new vm.SourceTextModule(await readFile(new URL('../src/utils/operator-dispatch.js', import.meta.url), 'utf8'), {context});
    await dispatchModule.link(() => new vm.SyntheticModule(['escapeHtml'], function() {this.setExport('escapeHtml', value => String(value ?? ''));}, {context}));
    await dispatchModule.evaluate();
    const safetyModule = new vm.SourceTextModule(await readFile(new URL('../src/utils/backup-safety.js', import.meta.url), 'utf8'), {context});
    await safetyModule.link(() => new vm.SyntheticModule(['escapeHtml'], function() {this.setExport('escapeHtml', value => String(value ?? ''));}, {context}));
    await safetyModule.evaluate();
    const subscriptions = new Map();
    await module.link(specifier => {
        const imports = [...source.matchAll(/import\s*\{([^}]+)\}\s*from\s*['"]([^'"]+)['"]/g)].find(m => m[2] === specifier);
        const values = {apiClient, FileBackupsPanel: class { mount() {} destroy() {} }, renderBackupSafety: safetyModule.namespace.renderBackupSafety, renderOperatorDispatch: dispatchModule.namespace.renderOperatorDispatch, updateService: {connectionMode: 'websocket', subscribeResync: callback => {subscriptions.set('resync', callback); return () => {};}, subscribe: (type, callback) => {subscriptions.set(type, callback); return () => {};}},
            enumLabel: value => value, escapeHtml: value => String(value ?? ''), formatSize: value => `${value} B`,
            formatDate: () => '', formatRelativeTime: () => '', stripAnsi: value => value,
            getStatusColor: () => 'info', contextHelp: () => '', assetResolver: {}};
        const names = imports[1].split(',').map(x => x.trim());
        return new vm.SyntheticModule(names, function() {for (const name of names) this.setExport(name, values[name]);}, {context});
    });
    await module.evaluate();
    function mountRow(page, id) {
        page.root = {querySelectorAll: () => [{dataset: {rowKey: 'vm-' + id},
            querySelector: name => nodes.get(name)}]};
        page.updateTable = () => {};
    }
    return {page: new module.namespace.BackupsPage(), calls, timers, nodes, apiClient, subscriptions, mountRow};
}

test('pending and uploading rows display progress and acknowledged payload bytes', async () => {
    const {page} = await harness();
    for (const status of ['pending', 'running', 'uploading']) {
        page.backups = [{kind: 'vm', id: 'upload', status, progress: 12, storage_progress: {bytes_transferred: 8, total_bytes: 64}}];
        const html = page.renderBackupRows();
        assert.match(html, /backup-progress-text/);
        assert.match(html, /backup-transfer-text" dir="ltr">8\u00a0B \/ 64\u00a0B<\/div>/);
    }
    assert.equal(page.transferText({bytes_transferred: -1, total_bytes: 64}), '');
    assert.equal(page.formatETA('invalid'), '');
    page.backups[0].upload_error_preview = 'destination unavailable';
    assert.match(page.renderBackupRows(), /destination unavailable/);
});

test('cleanup required rows retain the specific safety predicate and explicit zero observations', async () => {
    const {page} = await harness();
    page.backups = [{kind: 'vm', id: 'held', status: 'cleanup_required', capacity_state: 'reserved',
        safety_diagnostic: {stage: 'export_admission', reason: 'native_volume_count_mismatch',
            disposition: 'refused', expected_native_volumes: 2, observed_native_volumes: 0}}];
    const html = page.renderBackupRows();
    assert.match(html, /native_volume_count_mismatch/);
    const details = page.renderVMDetails({...page.backups[0], scheduler_decision: null});
    assert.match(details, /backups.safety_guidance/);
    assert.match(details, /<code>0<\/code>/);
});

test('backup details refresh signed recovery publication and guide a retry to storage settings', async () => {
    const {page, apiClient} = await harness();
    const target = {isConnected: true, dataset: {}};
    const details = {querySelector: () => target};
    let reply;
    apiClient.get = async () => ({id: 'vm', scheduler_decision: null, recovery_publication: reply});
    const backup = {kind: 'vm', id: 'vm'};

    await page.loadDetails(backup, details);
    assert.doesNotMatch(target.innerHTML, /backups.recovery_publication_/);
    reply = {state: 'retrying', attempts: 2, next_attempt_at: '2026-11-27T20:15:00Z'};
    await page.loadDetails(backup, details, true);
    assert.match(target.innerHTML, /backups.recovery_publication_retry_at/);
    assert.match(target.innerHTML, /href="#settings"/);
    reply = {state: 'ready', attempts: 3, next_attempt_at: null};
    await page.loadDetails(backup, details, true);
    assert.match(target.innerHTML, /backups.recovery_publication_ready/);
    assert.doesNotMatch(target.innerHTML, /href="#settings"/);
});

test('polling uses a bounded unified page even with a connected socket', async () => {
    const {page, calls, timers, nodes, mountRow} = await harness();
    page.kind = 'vm';
    page.status = 'active';
    page.searchQuery = 'warehouse';
    page.offset = 1050;
    page.subscribeToUpdates();
    await timers[0]();
    assert.equal(calls.length, 1);
    assert.equal(calls[0][0], '/api/v1/backup-history');
    assert.equal(JSON.stringify(calls[0][1]), JSON.stringify({limit: 50, offset: 1050, kind: 'vm', status: 'active', search: 'warehouse'}));
    mountRow(page, 'upload');
    page.handleBackupProgress({backup_id: 'upload', status: 'uploading', progress: 12});
    assert.equal(nodes.get('.backup-status').textContent, 'uploading');
    assert.equal(nodes.get('.progress-bar').style.width, '12%');
    assert.equal(nodes.get('.progress-bar')['aria-valuenow'], '12');
    assert.equal(nodes.get('.backup-transfer-text').textContent, '8\u00a0B / 64\u00a0B');
    assert.equal(page.backups[0].storage_progress.phase, 'uploading');
    page.handleBackupProgress({backup_id: 'upload', progress: '<invalid>'});
    assert.equal(nodes.get('.progress-bar').style.width, '12%');
    page.backups[0].status = 'completed';
    page.handleBackupProgress({backup_id: 'upload', status: 'uploading', progress: 11});
    assert.equal(page.backups[0].status, 'completed', 'delayed progress cannot revive a completed row');
});

test('polling reconciles missed starts and completions and retries an unsuccessful read', async () => {
    const {page, apiClient} = await harness();
    const backup = {kind: 'file', id: 'new', status: 'running'};
    let attempt = 0;
    apiClient.get = async () => {
        if (++attempt === 1) throw new Error('temporary history failure');
        return {items: [{...backup, status: attempt === 2 ? 'running' : 'completed'}], total: 1};
    };
    assert.equal(await page.loadData(), false);
    assert.equal(page.loadError, true);
    assert.equal(await page.loadData(), true);
    assert.equal(page.backups[0].status, 'running');
    assert.equal(page.loadError, false);
    await page.loadData({background: true});
    assert.equal(page.backups[0].status, 'completed');
});

test('an obsolete filtered page cannot overwrite newer results', async () => {
    const {page, apiClient} = await harness();
    let resolve;
    apiClient.get = async (_, {search}) => search ? {items: [], total: 0} :
        new Promise(done => {resolve = done;});
    const first = page.loadData();
    page.searchQuery = 'warehouse';
    await page.loadData();
    resolve({items: [{id: 'obsolete'}], total: 1});
    await first;
    assert.equal(page.backups.length, 0);
    assert.equal(page.total, 0);
});

test('backup wildcard receives actual event envelopes and reset callbacks await list reads', async () => {
    const {page, subscriptions} = await harness();
    page.subscribeToUpdates();
    let updates = 0, resynced = 0;
    page.handleBackupProgress = data => {assert.equal(data.backup_id, 'one'); updates++;};
    subscriptions.get('*')({type: 'backup_progress', payload: {backup_id: 'one'}});
    page.loadData = async () => {resynced++; return true;};
    await subscriptions.get('resync')('history_lost');
    assert.equal(updates, 1); assert.equal(resynced, 1);
});

test('dispatch holds survive progress-only messages and file/VM identities remain distinct', async () => {
    const {page, nodes, mountRow} = await harness();
    const held = {state:'held', reason:'original_handoff_unknown', request_id:'original-request'};
    page.backups = [{kind: 'file', id:'one', status:'pending'},
        {kind: 'vm', id:'one', status:'pending', progress:0}];
    mountRow(page, 'one');
    page.handleBackupProgress({backup_id:'one', operator_dispatch:held});
    assert.equal(page.backups[0].operator_dispatch, undefined);
    assert.equal(page.backups[1].operator_dispatch.state,'held');
    assert(nodes.get('.backup-dispatch').innerHTML.includes('Reconcile the original attempt'));
    page.handleBackupProgress({backup_id:'one',progress:1});
    assert.equal(page.backups[1].operator_dispatch.state,'held');
    assert(page.renderBackupRows().includes('original-request'));
    assert(page.renderBackupRows().includes('aria-controls="backup-detail-file-one"'));
    assert(page.renderBackupRows().includes('aria-controls="backup-detail-vm-one"'));
    page.handleBackupProgress({backup_id:'one',operator_dispatch:{state:'delivered',request_id:'original-request'}});
    assert.equal(page.backups[1].status,'pending','delivery is never job completion');
});

test('transfer text keeps each value and its unit together on narrow screens', async () => {
    const {page} = await harness();
    const nbsp = '\u00a0';
    const text = page.transferText({bytes_transferred: 320, total_bytes: 786});
    assert.equal(text, `320${nbsp}B / 786${nbsp}B`);
    assert.ok(!/[0-9] [A-Z]/.test(text), 'no ASCII space may separate a value from its unit');
});
