import { FileBackupsPanel } from '../components/file-backups.js';
import { renderOperatorDispatch } from '../utils/operator-dispatch.js';
import { renderBackupSafety } from '../utils/backup-safety.js';
import { contextHelp } from '../components/context-help.js';
import { enumLabel } from '../utils/status-labels.js';
import { apiClient } from '../api/client.js';
import { escapeHtml } from '../utils/security.js';
import { updateService } from '../services/updates.service.js';
import { formatRelativeTime, formatDate, formatSize, stripAnsi } from '../utils/format.js';
import { getStatusColor } from '../utils/status-colors.js';

const activeStatuses = ['pending', 'running', 'uploading'];
const pageSize = 50;
function renderSize(bytes) {
    return `<bdi dir="ltr" class="text-nowrap">${escapeHtml(formatSize(bytes))}</bdi>`;
}

const columns = [
    'col_target', 'col_kind', 'col_status', 'col_size',
    'col_progress', 'col_created', 'col_expires', 'col_actions',
];
const tr = (key, values) => escapeHtml(window.t(key, values));
const dash = '<span class="text-secondary">—</span>';

export class BackupsPage {
    constructor() {
        this.files = new FileBackupsPanel('backups');
        this.backups = [];
        this.total = 0;
        this.offset = 0;
        this.kind = '';
        this.status = '';
        this.searchQuery = '';
        this.expanded = new Set();
        this.lifecycle = new AbortController();
    }

    async loadData({background = false} = {}) {
        if (this.lifecycle.signal.aborted || (background && this.request)) return;
        this.request?.abort();
        const request = this.request = new AbortController();
        const {signal} = request;
        const offset = this.offset;
        const params = {limit: pageSize, offset};
        if (this.kind) params.kind = this.kind;
        if (this.status) params.status = this.status;
        if (this.searchQuery) params.search = this.searchQuery;
        if (!background && this.root) {
            this.root.setAttribute('aria-busy', 'true');
            for (const button of this.root.querySelectorAll('[data-page]')) button.disabled = true;
        }
        try {
            const page = await apiClient.get('/api/v1/backup-history', params, {signal});
            if (signal.aborted) return;
            if (!page.items.length && this.offset && this.offset >= page.total) {
                this.offset = Math.max(0, Math.ceil(page.total / pageSize) - 1) * pageSize;
                this.request = null;
                return this.loadData();
            }
            this.backups = page.items;
            this.total = page.total;
            this.loadedOffset = offset;
            this.loadError = false;
            this.updateTable();
            if (this.root) {
                for (const row of this.root.querySelectorAll('.backup-detail-row:not([hidden])')) {
                    if (row.querySelector('[data-pending="true"]')) {
                        const item = this.backups.find(backup => this.rowKey(backup) === row.dataset.detailsKey);
                        this.loadDetails(item, row, true);
                    }
                }
            }
            return true;
        } catch {
            if (signal.aborted) return;
            this.loadError = true;
            if (!background && this.loadedOffset !== offset) this.offset = this.loadedOffset || 0;
            this.updateTable();
            return false;
        } finally {
            if (this.request === request) {
                this.request = null;
                this.root?.removeAttribute('aria-busy');
            }
        }
    }

    async render() {
        await this.loadData();
        return `
            <div class="page-header d-print-none">
                <div class="container-xl">
                    <div class="row g-2 align-items-center">
                        <div class="col">
                            <h2 class="page-title">${tr('backups.page_title')}</h2>
                            <div class="text-secondary mt-1">${tr('backups.page_subtitle')}</div>
                        </div>
                        <div class="col-auto">
                            <button class="btn btn-primary" type="button" id="backup-history-refresh">
                                <i class="ti ti-refresh icon" aria-hidden="true"></i>${tr('common.refresh')}
                            </button>
                        </div>
                    </div>
                </div>
            </div>

            <div class="page-body">
                <div class="container-xl">
                    <section id="managed-file-backups" hidden></section>
                    <section class="card" id="backup-history" aria-label="${tr('backups.page_title')}">
                        <div class="card-body">
                            <div class="row g-2">
                                <label class="col-12 col-sm-5 form-label mb-0">${tr('backups.search_label')}
                                    <input type="search" class="form-control mt-1" maxlength="255"
                                        placeholder="${tr('backups.search_placeholder')}" id="backup-search"
                                        value="${escapeHtml(this.searchQuery)}">
                                </label>
                                <label class="col-6 col-sm form-label mb-0">${tr('backups.col_kind')}
                                    <select class="form-select mt-1" id="backup-kind">
                                        ${this.option('', 'backups.filter_all', this.kind)}
                                        ${this.option('vm', 'backups.kind_vm', this.kind)}
                                        ${this.option('file', 'backups.kind_file', this.kind)}
                                    </select>
                                </label>
                                <label class="col-6 col-sm form-label mb-0">${tr('backups.col_status')}
                                    <select class="form-select mt-1" id="backup-status">
                                        ${this.option('', 'backups.filter_all', this.status)}
                                        ${this.option('active', 'backups.filter_active', this.status)}
                                        ${['completed', 'failed', 'uploading', 'upload_failed', 'cleanup_required',
                                            'cancelled', 'deleted'].map(status =>
                                                this.option(status, `enums.status.${status}`, this.status)).join('')}
                                    </select>
                                </label>
                            </div>
                        </div>
                        <div class="backups-table-region">
                            <table class="table table-vcenter card-table backups-table" role="table"
                                aria-label="${tr('backups.page_title')}">
                                <colgroup>${columns.map(column => `<col class="backup-${column}">`).join('')}</colgroup>
                                <thead role="rowgroup"><tr role="row">
                                    ${columns.map(column => `<th scope="col" role="columnheader">${tr('backups.' + column)}</th>`).join('')}
                                </tr></thead>
                                <tbody role="rowgroup" id="backups-table-body">${this.renderBackupRows()}</tbody>
                            </table>
                        </div>
                        <div class="px-3 py-2 text-danger" data-history-error role="status" ${this.loadError ? '' : 'hidden'}>
                            ${tr('backups.history_load_failed')}
                        </div>
                        <nav class="card-footer d-flex justify-content-between gap-2 flex-wrap align-items-center"
                            aria-label="${tr('backups.history_paging')}">
                            <span class="text-secondary" data-history-range role="status">${escapeHtml(this.rangeLabel())}</span>
                            <div class="btn-list">
                                <button class="btn btn-sm btn-outline-secondary" type="button" data-page="-1" ${this.offset ? '' : 'disabled'}>${tr('file_backups.previous')}</button>
                                <button class="btn btn-sm btn-outline-secondary" type="button" data-page="1" ${this.offset + pageSize < this.total ? '' : 'disabled'}>${tr('file_backups.more')}</button>
                            </div>
                        </nav>
                    </section>
                </div>
            </div>
            ${this.renderRestoreModal()}
            ${this.renderDeleteModal()}
        `;
    }

    option(value, label, selected) {
        return `<option value="${value}" ${value === selected ? 'selected' : ''}>${tr(label)}</option>`;
    }

    afterRender() {
        this.root = document.getElementById('backup-history');
        const {signal} = this.lifecycle;
        this.lastRows = this.renderBackupRows();
        this.files.mount(document.getElementById('managed-file-backups'), () => this.loadData());
        document.getElementById('backup-history-refresh').addEventListener('click', () => this.refresh(), {signal});
        this.root.addEventListener('click', event => this.onHistoryClick(event), {signal});
        this.root.addEventListener('change', event => {
            if (event.target.id === 'backup-kind') this.kind = event.target.value;
            else if (event.target.id === 'backup-status') this.status = event.target.value;
            else return;
            this.applyFilters();
        }, {signal});
        this.root.querySelector('#backup-search').addEventListener('input', () => {
            clearTimeout(this.searchTimer);
            this.searchTimer = setTimeout(() => this.applyFilters(), 300);
        }, {signal});
        this.subscribeToUpdates();
    }

    refresh() {
        this.files.refresh();
        return this.loadData();
    }

    applyFilters() {
        clearTimeout(this.searchTimer);
        this.searchQuery = this.root.querySelector('#backup-search').value.trim();
        this.offset = 0;
        this.loadedOffset = 0;
        this.backups = [];
        this.total = 0;
        this.loadError = false;
        this.expanded.clear();
        this.loadData();
    }

    onHistoryClick(event) {
        const button = event.target.closest('button');
        if (!button || !this.root.contains(button)) return;
        if (button.dataset.page) {
            if (this.root.hasAttribute('aria-busy')) return;
            this.offset += pageSize * Number(button.dataset.page);
            this.expanded.clear();
            this.loadData();
            return;
        }
        const row = button.closest('[data-row-key]');
        if (!row) return;
        const backup = this.backups.find(item => this.rowKey(item) === row.dataset.rowKey);
        if (!backup) return;
        if (button.dataset.disclosure !== undefined) {
            const details = row.nextElementSibling;
            const open = details.hidden;
            details.hidden = !open;
            button.setAttribute('aria-expanded', String(open));
            if (open) {
                this.expanded.add(row.dataset.rowKey);
                this.loadDetails(backup, details, true);
            } else {
                this.expanded.delete(row.dataset.rowKey);
            }
            this.lastRows = this.renderBackupRows();
            return;
        }
        switch (button.dataset.backupAction) {
            case 'restore': return window.vnbui.restoreBackup(backup.id, backup.name);
            case 'delete': return window.vnbui.deleteBackup(backup.id, backup.name);
            case 'resume': return window.vnbui.resumeBackup(backup.id);
            case 'close': return window.vnbui.closeUnreservedBackup(backup.id);
            case 'error': return this.showBackupError(backup);
        }
    }

    rowKey(backup) {
        return `${backup.kind}-${encodeURIComponent(backup.id)}`;
    }

    rangeLabel() {
        if (!this.total) return '';
        return window.t('common.showing', {start: (this.loadedOffset || 0) + 1,
            end: (this.loadedOffset || 0) + this.backups.length, total: this.total});
    }

    updateTable() {
        if (!this.root) return;
        const body = this.root.querySelector('#backups-table-body');
        const markup = this.renderBackupRows();
        if (this.lastRows !== markup) {
            const active = document.activeElement;
            const activeRow = active.closest('[data-row-key], [data-details-key]');
            const activeKey = activeRow?.dataset.rowKey || activeRow?.dataset.detailsKey;
            const activeAction = active.dataset.backupAction;
            const current = new Map([...body.querySelectorAll('[data-row-key]')]
                .map(row => [row.dataset.rowKey, [row, row.nextElementSibling]]));
            const template = document.createElement('tbody');
            template.innerHTML = markup;
            let cursor = body.firstElementChild;
            for (const row of [...template.children]) {
                if (row.dataset.detailsKey) continue;
                const key = row.dataset.rowKey;
                const details = row.nextElementSibling;
                const [previous, savedDetails] = current.get(key) || [];
                const summary = previous?.outerHTML === row.outerHTML ? previous : row;
                const detail = savedDetails || details;
                if (summary !== cursor) body.insertBefore(summary, cursor);
                cursor = summary.nextElementSibling;
                if (detail) {
                    detail.hidden = details.hidden;
                    if (detail !== cursor) body.insertBefore(detail, cursor);
                    cursor = detail.nextElementSibling;
                    if (!detail.hidden) {
                        const backup = this.backups.find(item => this.rowKey(item) === key);
                        this.loadDetails(backup, detail, previous?.dataset.backupStatus !== row.dataset.backupStatus);
                    }
                }
            }
            while (cursor) {
                const next = cursor.nextElementSibling;
                cursor.remove();
                cursor = next;
            }
            if (activeKey && document.activeElement !== active) {
                const row = [...body.querySelectorAll('[data-row-key]')].find(row => row.dataset.rowKey === activeKey);
                const action = [...(row?.querySelectorAll('[data-backup-action]') || [])]
                    .find(button => button.dataset.backupAction === activeAction);
                (active.isConnected ? active : action || row?.querySelector('[data-disclosure]'))?.focus({preventScroll: true});
            }
            this.lastRows = markup;
            const visible = new Set(this.backups.map(item => this.rowKey(item)));
            for (const key of this.expanded) if (!visible.has(key)) this.expanded.delete(key);
        }
        this.root.querySelector('[data-history-error]').hidden = !this.loadError;
        const range = this.root.querySelector('[data-history-range]');
        if (range.textContent !== this.rangeLabel()) range.textContent = this.rangeLabel();
        this.root.querySelector('[data-page="-1"]').disabled = this.offset === 0;
        this.root.querySelector('[data-page="1"]').disabled = this.offset + pageSize >= this.total;
    }

    async loadDetails(backup, details, refresh = false) {
        const target = details.querySelector('[data-detail-body]');
        if (target.dataset.loading || (target.dataset.loaded && !refresh)) return;
        target.dataset.loading = 'true';
        if (!target.dataset.loaded) target.textContent = window.t('backups.detail_loading');
        try {
            const id = encodeURIComponent(backup.id);
            const options = {signal: this.lifecycle.signal};
            const record = backup.kind === 'vm'
                ? await apiClient.get(`/api/v1/backups/${id}`, {}, options)
                : await apiClient.get(`/api/v1/file-backups/${id}`, {}, options);
            if (!target.isConnected || this.lifecycle.signal.aborted) return;
            if (record.id !== backup.id) throw new Error('Mismatched backup details');
            const html = backup.kind === 'vm' ? this.renderVMDetails(record) : this.renderFileDetails(record);
            if (target.innerHTML !== html) target.innerHTML = html;
            target.dataset.loaded = 'true';
            target.dataset.pending = String(['pending', 'retrying'].includes(record.recovery_publication?.state));
        } catch {
            if (!target.dataset.loaded && !this.lifecycle.signal.aborted) {
                target.textContent = window.t('backups.detail_load_failed');
            }
        } finally {
            delete target.dataset.loading;
        }
    }

    async showBackupError(backup) {
        try {
            const record = await apiClient.get(`/api/v1/backups/${encodeURIComponent(backup.id)}`, {},
                {signal: this.lifecycle.signal});
            if (!this.lifecycle.signal.aborted) {
                window.vnbui.showBackupError(backup.id, backup.name, stripAnsi(record.tags?.error || backup.error_preview));
            }
        } catch {
            if (!this.lifecycle.signal.aborted) window.vnbui.showToast(window.t('backups.detail_load_failed'), 'error');
        }
    }
    renderRecoveryPublication(publication) {
        const state = publication?.state;
        if (!['pending', 'retrying', 'ready', 'unavailable'].includes(state)) return '';
        const t = window.t;
        const retry = state === 'retrying' && publication.next_attempt_at
            ? escapeHtml(t('backups.recovery_publication_retry_at', {time: formatDate(publication.next_attempt_at)})) : '';
        const settings = state === 'retrying'
            ? `<div>${escapeHtml(t('backups.recovery_publication_help'))}
                <a href="#settings">${escapeHtml(t('backups.recovery_publication_settings'))}</a></div>` : '';
        return `<div class="small mt-1"><strong>${escapeHtml(t(`backups.recovery_publication_${state}`))}</strong>
            ${retry} ${settings}</div>`;
    }

    renderSchedulerDecision(decision) {
        const t = window.t;
        if (decision?.schema !== 1 || !['full', 'incremental'].includes(decision.backup_type)
            || typeof decision.reason !== 'string'
            || !Number.isInteger(decision.policy?.full_every_days)
            || !Number.isInteger(decision.policy?.max_incrementals)) {
            throw new Error('Unsupported saved scheduler decision');
        }
        const reasons = new Set(['parent_unavailable', 'new_grant', 'source_changed',
            'root_time_unavailable', 'previous_failure', 'max_incrementals', 'full_interval', 'within_policy']);
        const reason = reasons.has(decision.reason)
            ? t(`backups.scheduler_reason_${decision.reason}`)
            : t('backups.scheduler_reason_unknown', {reason: decision.reason});
        const facts = decision.root_date !== null && Number.isInteger(decision.incremental_count)
            ? t('backups.scheduler_decision_parent', {root: decision.root_date, count: decision.incremental_count})
            : t('backups.scheduler_decision_no_parent');
        return `<div class="small mt-2">
            <strong>${escapeHtml(t('backups.scheduler_decision_title'))}</strong>
            <div>${escapeHtml(t('backups.scheduler_decision_summary', {
                type: t(`backups.scheduler_type_${decision.backup_type}`), reason}))}</div>
            <div class="text-secondary">${escapeHtml(t('backups.scheduler_decision_policy', {
                days: decision.policy.full_every_days, count: decision.policy.max_incrementals}))}</div>
            <div class="text-secondary">${escapeHtml(facts)} ${escapeHtml(t('backups.scheduler_decision_date', {
                date: decision.observed_date}))}</div>
        </div>`;
    }

    phaseIndicator(phase, backup) {
        const t = window.t;
        const s = backup.status;
        const hasS3 = backup.storage_path?.startsWith('s3://');
        const labels = { backup: t('backups.phase_backup'), encrypt: t('backups.phase_encrypt'), upload: t('backups.phase_upload') };

        if (['pending', 'dispatching'].includes(s)) return `<span class="text-secondary small">— ${labels[phase]}</span>`;
        let icon, color;
        if (phase === 'backup') {
            if (s === 'failed') { icon = '✗'; color = 'danger'; }
            else if (s === 'running' && (!backup.tags?.current_operation || backup.tags.current_operation === 'backing up')) { icon = '⏳'; color = 'info'; }
            else { icon = '✓'; color = 'success'; }
        } else if (phase === 'encrypt') {
            if (s === 'failed') { icon = '—'; color = 'secondary'; }
            else if (s === 'running' && backup.tags?.current_operation === 'encrypting') { icon = '⏳'; color = 'info'; }
            else if (s === 'running') { icon = '—'; color = 'secondary'; }
            else { icon = '✓'; color = 'success'; }
        } else {
            if (s === 'upload_failed') { icon = '✗'; color = 'danger'; }
            else if (s === 'uploading') { icon = '⏳'; color = 'info'; }
            else if (hasS3) { icon = '✓'; color = 'success'; }
            else if (['completed', 'upload_failed'].includes(s)) { icon = '—'; color = 'secondary'; }
            else { icon = '—'; color = 'secondary'; }
        }
        return `<span class="badge bg-${color} me-1">${icon}</span><span class="small">${labels[phase]}</span>`;
    }

    renderRestoreModal() {
        const t = window.t;
        return `
            <div class="modal modal-blur fade" id="modal-restore" tabindex="-1" role="dialog" aria-hidden="true">
                <div class="modal-dialog modal-lg modal-dialog-centered" role="document">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h5 class="modal-title">${t('restore_modal.title')}</h5>
                            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="${t('common.close')}"></button>
                        </div>
                        <div class="modal-body">
                            <div class="mb-3">
                                <label class="form-label">${t('restore_modal.backup_id')}</label>
                                <input type="text" class="form-control" id="restore-backup-id" readonly>
                            </div>
                            <div class="mb-3">
                                <label class="form-label">${t('restore_modal.vm_name')}</label>
                                <input type="text" class="form-control" id="restore-vm-name" readonly>
                            </div>
                            <div id="restore-standard-options">
                            <div class="mb-3">
                                <label class="form-label">${t('restore_modal.target')} ${contextHelp('restore')}</label>
                                <select class="form-select" id="restore-target">
                                    <option value="original">${t('restore_modal.target_original')}</option>
                                    <option value="new">${t('restore_modal.target_new')}</option>
                                </select>
                            </div>
                            <div class="mb-3" id="restore-new-name-group" style="display: none;">
                                <label class="form-label">${t('restore_modal.new_vm_name')}</label>
                                <input type="text" class="form-control" id="restore-new-name" placeholder="${t('restore_modal.new_vm_placeholder')}">
                            </div>
                            <div class="mb-3">
                                <label class="form-label">${t('restore_modal.restore_point')}</label>
                                <select class="form-select" id="restore-checkpoint">
                                    <option value="">${t('restore_modal.restore_latest')}</option>
                                </select>
                                <small class="text-secondary">${t('restore_modal.restore_point_hint')}</small>
                            </div>
                            <div class="mb-3">
                                <label class="form-label">${t('restore_modal.disks')}</label>
                                <div id="restore-disks" class="d-flex flex-wrap gap-2">
                                    <span class="text-secondary small">${t('restore_modal.all_disks')}</span>
                                </div>
                                <small class="text-secondary">${t('restore_modal.disks_hint')}</small>
                            </div>
                            <div class="mb-3">
                                <label class="form-check">
                                    <input type="checkbox" class="form-check-input" id="restore-auto-define">
                                    <span class="form-check-label">${t('restore_modal.auto_define')}</span>
                                </label>
                                <small class="text-secondary d-block">${t('restore_modal.auto_define_hint')}</small>
                            </div>
                            <div class="alert alert-warning" role="alert">
                                <div class="d-flex">
                                    <div>
                                        <svg xmlns="http://www.w3.org/2000/svg" class="icon alert-icon" width="24" height="24" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor" fill="none">
                                            <path stroke="none" d="M0 0h24v24H0z" fill="none"/>
                                            <path d="M12 9v2m0 4v.01" />
                                            <path d="M5 19h14a2 2 0 0 0 1.84 -2.75l-7.1 -12.25a2 2 0 0 0 -3.5 0l-7.1 12.25a2 2 0 0 0 1.75 2.75" />
                                        </svg>
                                    </div>
                                    <div>
                                        <h4 class="alert-title">${t('restore_modal.warning_title')}</h4>
                                        <div class="text-secondary">${t('restore_modal.warning_text')}</div>
                                    </div>
                                </div>
                            </div>
                            </div>
                            <div id="restore-kubevirt-options" class="d-none">
                                <div id="restore-fresh-hint" class="alert alert-info">${t('restore_modal.kubevirt_hint')}</div>
                                <p id="restore-kubevirt-selection" class="text-secondary"></p>
                                <label class="form-label" for="restore-kubevirt-target">${t('restore_modal.kubevirt_mappings')}</label>
                                <textarea id="restore-kubevirt-target" class="form-control font-monospace" rows="20" dir="ltr" spellcheck="false"></textarea>
                                <small class="text-secondary">${t('restore_modal.kubevirt_mapping_hint')}</small>
                            </div>
                        </div>
                        <div class="modal-footer">
                            <button type="button" class="btn" data-bs-dismiss="modal">${t('common.cancel')}</button>
                            <button type="button" class="btn btn-success" onclick="window.vnbui.submitRestore()">
                                <svg xmlns="http://www.w3.org/2000/svg" class="icon" width="24" height="24" viewBox="0 0 24 24" stroke-width="2" stroke="currentColor" fill="none">
                                    <path stroke="none" d="M0 0h24v24H0z" fill="none"/>
                                    <path d="M9 13l-4 -4l4 -4m-4 4h11a4 4 0 0 1 0 8h-1" />
                                </svg>
                                ${t('restore_modal.restore_button')}
                            </button>
                        </div>
                    </div>
                </div>
            </div>
        `;
    }

    renderDeleteModal() {
        const t = window.t;
        return `
            <div class="modal modal-blur fade" id="modal-delete-backup" tabindex="-1" role="dialog" aria-hidden="true">
                <div class="modal-dialog modal-sm modal-dialog-centered" role="document">
                    <div class="modal-content">
                        <div class="modal-body">
                            <input type="hidden" id="delete-backup-id">
                            <div class="modal-title">${t('backups.delete_confirm_title')}</div>
                            <div>${t('backups.delete_confirm_msg', { vm_name: '<strong id="delete-backup-vm-name"></strong>' })}</div>
                        </div>
                        <div class="modal-footer">
                            <button type="button" class="btn btn-link link-secondary me-auto" data-bs-dismiss="modal">${t('common.cancel')}</button>
                            <button type="button" class="btn btn-danger" onclick="window.vnbui.submitDeleteBackup()">${t('backups.delete_button')}</button>
                        </div>
                    </div>
                </div>
            </div>
        `;
    }

    formatExpiryDate(createdAt, retentionDays) {
        const t = window.t;
        if (!createdAt || !retentionDays) return t('common.never');
        const expiry = new Date(createdAt);
        expiry.setDate(expiry.getDate() + retentionDays);
        const now = new Date();
        const diffDays = Math.ceil((expiry - now) / 86400000);

        if (diffDays < 0) return t('backups.expired');
        if (diffDays === 0) return t('backups.today');
        if (diffDays === 1) return t('backups.tomorrow');
        return t('backups.expiry_days', { count: diffDays });
    }

    formatETA(isoString) {
        if (!isoString) return '';
        try {
            const eta = new Date(isoString);
            const now = new Date();
            const diffMs = eta - now;
            if (!Number.isFinite(diffMs) || diffMs < 0) return '';

            const diffMins = Math.floor(diffMs / 60000);
            const diffHours = Math.floor(diffMs / 3600000);

            if (diffHours > 0) {
                const mins = diffMins % 60;
                return ` (${diffHours}h ${mins}m)`;
            }
            return ` (${diffMins}m)`;
        } catch (e) {
            return '';
        }
    }

    transferText(data) {
        if (!Number.isSafeInteger(data?.bytes_transferred) || !Number.isSafeInteger(data?.total_bytes)
            || data.bytes_transferred < 0 || data.total_bytes <= 0 || data.bytes_transferred > data.total_bytes) return '';
        // A non-breaking space keeps the unit attached to its value when a
        // narrow console would otherwise wrap e.g. "786.25" and "MB" apart.
        const joined = value => formatSize(value).replace(' ', '\u00a0');
        return `${joined(data.bytes_transferred)} / ${joined(data.total_bytes)}`;
    }

    renderBackupRows() {
        if (!this.backups.length) {
            return `<tr role="row"><td role="cell" colspan="${columns.length}" class="text-center text-secondary py-4">
                ${this.loadError ? '' : tr(this.kind || this.status || this.searchQuery ? 'common.no_results' : 'backups.empty_title')}
            </td></tr>`;
        }
        return this.backups.map(backup => this.renderBackupRow(backup)).join('');
    }

    renderBackupRow(backup) {
        const key = this.rowKey(backup);
        const kind = backup.kind === 'vm' ? 'vm' : 'file';
        const open = this.expanded.has(key);
        const target = `<div class="d-flex gap-2 align-items-center">
            <span class="avatar avatar-sm bg-secondary-lt" aria-hidden="true">
                <i class="ti ti-${kind === 'vm' ? 'device-desktop' : 'folder'}"></i>
            </span>
            <div class="backup-target-name">
                <bdi class="fw-medium">${escapeHtml(backup.name)}</bdi>
                ${kind === 'file' ? `<div class="small text-secondary"><bdi>${escapeHtml(backup.host_name)}</bdi></div>` : ''}
            </div>
        </div>`;
        const kindBadge = `<span class="badge bg-${kind === 'vm' ? 'blue' : 'purple'}-lt">${tr('backups.kind_' + kind)}</span>
            ${kind === 'vm' ? `<div class="small text-secondary">${escapeHtml(enumLabel(backup.backup_type, 'backup_type'))}</div>` : ''}`;
        const status = backup.unverified_legacy_s3 ? tr('backups.unverified_legacy_s3') :
            escapeHtml(enumLabel(backup.status));
        const statusCell = `<span class="badge backup-status bg-${getStatusColor(backup.status, 'backup')}-lt">${status}</span>
            ${kind === 'vm' ? `<div class="backup-dispatch">${renderOperatorDispatch(backup.operator_dispatch)}</div>
                ${renderBackupSafety(backup.safety_diagnostic)}
                ${backup.native_hold && backup.capacity_state === 'reserved' ?
                    `<div class="small text-warning">${tr('backups.native_hold_reported')}</div>` : ''}` : ''}
            ${backup.upload_error_preview ? `<div class="small text-warning">${escapeHtml(stripAnsi(backup.upload_error_preview))}</div>` : ''}
            ${backup.error_preview ? `<div class="small text-danger">
                ${kind === 'vm' ? `<button type="button" class="btn btn-link btn-sm text-danger p-0 text-start"
                    data-backup-action="error" title="${tr('backups.error_details')}">${escapeHtml(stripAnsi(backup.error_preview))}</button>`
                    : escapeHtml(backup.error_preview)}</div>` : ''}`;
        const created = backup.created_at ?
            `<div>${escapeHtml(formatDate(backup.created_at))}</div>
                <div class="text-secondary small">${escapeHtml(formatRelativeTime(backup.created_at))}</div>` : dash;
        const buttons = `<div class="backups-actions">
            <button class="btn btn-sm btn-ghost-secondary btn-icon" type="button" data-disclosure
                aria-label="${tr('backups.details_for', {name: backup.name})}" title="${tr('common.details')}"
                aria-expanded="${open}" aria-controls="backup-detail-${key}">
                <i class="ti ti-chevron-down icon" aria-hidden="true"></i>
            </button>
            ${kind === 'vm' ? this.renderVMActions(backup) : ''}
        </div>`;
        const cells = [
            target, kindBadge, statusCell, backup.size_bytes == null ? dash : renderSize(backup.size_bytes),
            kind === 'vm' ? this.renderVMProgress(backup) : this.renderFileProgress(backup),
            created, backup.retention_days ? this.formatExpiryDate(backup.created_at, backup.retention_days) : dash,
            buttons,
        ];
        return `
            <tr role="row" class="backup-summary-row" data-row-key="${key}" data-backup-status="${escapeHtml(backup.status)}">
                ${cells.map((content, index) => `<td role="cell" class="backup-cell-${index + 1}">
                    <span class="backup-cell-label" aria-hidden="true">${tr('backups.' + columns[index])}</span>
                    <div class="backup-cell-value">${content}</div>
                </td>`).join('')}
            </tr>
            <tr role="row" class="backup-detail-row" data-details-key="${key}" id="backup-detail-${key}" ${open ? '' : 'hidden'}>
                <td role="cell" colspan="${columns.length}">
                    <div data-detail-body aria-live="polite" class="backup-detail-body py-2"></div>
                </td>
            </tr>`;
    }

    renderVMActions(backup) {
        if (!['admin', 'operator'].includes(window.vnbui?.currentUserRole)) return '';
        return `
            ${backup.status === 'completed' && !backup.unverified_legacy_s3 ?
                this.actionButton('restore', 'arrow-back-up', 'backups.restore_tooltip', 'success') : ''}
            ${backup.capacity_state === 'reserved' ?
                this.actionButton('resume', 'refresh', 'backups.resume_attempt', 'warning') : ''}
            ${backup.status === 'pending' && backup.capacity_state === 'unreserved' ?
                this.actionButton('close', 'square-x', 'backups.close_unreserved', 'warning') : ''}
            ${this.actionButton('delete', 'trash', 'backups.delete_tooltip', 'danger')}
        `;
    }

    actionButton(action, icon, label, color) {
        return `<button class="btn btn-sm btn-ghost-${color} btn-icon" type="button" data-backup-action="${action}"
            aria-label="${tr(label)}" title="${tr(label)}"><i class="ti ti-${icon} icon" aria-hidden="true"></i></button>`;
    }

    renderVMProgress(backup) {
        if (!activeStatuses.includes(backup.status)) return dash;
        const progress = Number.isInteger(backup.progress) && backup.progress >= 0 && backup.progress <= 100 ? backup.progress : 0;
        return `<div class="progress progress-sm">
            <div class="progress-bar bg-info" style="width: ${progress}%" role="progressbar"
                aria-label="${tr('backups.col_progress')}" aria-valuemin="0" aria-valuemax="100" aria-valuenow="${progress}"></div>
            </div><div class="small text-secondary backup-progress-text">${progress}%${this.formatETA(backup.estimated_completion)}</div>
            <div class="small text-secondary backup-transfer-text" dir="ltr">${this.transferText(backup.storage_progress)}</div>`;
    }

    renderFileProgress(backup) {
        return backup.files == null ? dash : `
            <div class="small">${escapeHtml(backup.files)} ${tr('file_backups.files')}</div>
            ${backup.source_bytes == null ? '' : `<div class="text-secondary small">${renderSize(backup.source_bytes)}</div>`}`;
    }

    renderVMDetails(backup) {
        let decision = '';
        if (backup.scheduler_decision !== null) {
            try { decision = this.renderSchedulerDecision(backup.scheduler_decision); }
            catch { decision = tr('backups.scheduler_decision_unavailable'); }
        }
        const phase = backup.storage_progress?.phase || backup.tags?.current_operation;
        return `<div class="d-flex flex-wrap gap-3 align-items-center">
            ${['backup', 'encrypt', 'upload'].map(phase => `<div>${this.phaseIndicator(phase, backup)}</div>`).join('')}
        </div>
        ${backup.storage_path ? `<div class="small text-secondary mt-1"><bdi dir="ltr">${escapeHtml(backup.storage_path)}</bdi></div>` : ''}
        ${phase ? `<div class="small text-secondary">${escapeHtml(phase)}</div>` : ''}
        ${backup.tags?.upload_error ? `<div class="small text-warning">${escapeHtml(backup.tags.upload_error.substring(0, 120))}</div>` : ''}
        <div class="backup-dispatch-details">${renderOperatorDispatch(backup.operator_dispatch)}</div>
        ${renderBackupSafety(backup.safety_diagnostic, true)}
        ${decision}
        ${this.renderRecoveryPublication(backup.recovery_publication)}`;
    }

    renderFileDetails(backup) {
        const archive = backup.s3_path ? `
            <h4 class="mb-1">${tr('file_backups.archive')}</h4>
            <dl class="backup-archive mb-0">
                <dt>${tr('backups.archive_path')}</dt><dd><bdi dir="ltr">${escapeHtml(backup.s3_path)}</bdi></dd>
                ${backup.s3_version_id ? `<dt>${tr('file_backups.object_version')}</dt><dd><bdi>${escapeHtml(backup.s3_version_id)}</bdi></dd>` : ''}
                <dt>${tr('file_backups.recipient')}</dt><dd><code>${escapeHtml(backup.recipient_sha256)}</code></dd>
                <dt>${tr('backups.archive_destination')}</dt><dd>${escapeHtml(backup.storage?.endpoint)} · <bdi>${escapeHtml(backup.storage?.region)}</bdi></dd>
                <dt>SHA-256</dt><dd><code>${escapeHtml(backup.archive_sha256)}</code></dd>
                <dt>${tr('backups.col_size')}</dt><dd>${escapeHtml(backup.archive_format)} · ${renderSize(backup.archive_size_bytes)}</dd>
            </dl>` : '';
        return `
            ${backup.started_at ? `<div class="small mb-2">${tr('file_backups.started')} · ${escapeHtml(formatDate(backup.started_at))}</div>` : ''}
            ${backup.error ? `<p class="text-danger mb-2">${escapeHtml(backup.error)}</p>` : ''}
            ${archive || (!backup.error ? tr('backups.archive_pending') : '')}`;
    }

    subscribeToUpdates() {
        this.resyncSubscription = updateService.subscribeResync(async () => {
            if (await this.loadData() === false) throw new Error('Backup history resynchronization failed');
        });
        this.updateSubscription = updateService.subscribe('*', ({type, payload}) => {
            if (type === 'backup_progress') this.handleBackupProgress(payload);
            if ((type === 'backup_completed' || type === 'backup_failed') && payload?.backup_id) {
                window.vnbui.showToast(window.t(type === 'backup_completed' ? 'backups.event_completed' : 'backups.event_failed',
                    {id: payload.backup_id.substring(0, 8)}), type === 'backup_completed' ? 'success' : 'error');
            }
            if (type === 'backup_started' || type === 'backup_completed' || type === 'backup_failed') {
                this.loadData({background: true});
            }
        });
        this.pollingInterval = setInterval(() => this.loadData({background: true}), 15000);
    }

    handleBackupProgress(data) {
        const backup = this.backups.find(item => item.kind === 'vm' && item.id === data.backup_id);
        if (!backup || !activeStatuses.includes(backup.status)) return;
        if (Object.hasOwn(data, 'operator_dispatch')) backup.operator_dispatch = data.operator_dispatch;
        if (Number.isInteger(data.progress) && data.progress >= 0 && data.progress <= 100) {
            backup.progress = data.progress;
            if (activeStatuses.includes(data.status)) backup.status = data.status;
            if (data.estimated_completion) backup.estimated_completion = data.estimated_completion;
            if (Number.isSafeInteger(data.bytes_transferred) && Number.isSafeInteger(data.total_bytes)
                && data.bytes_transferred >= 0 && data.bytes_transferred <= data.total_bytes) {
                backup.storage_progress = {...backup.storage_progress,
                    bytes_transferred: data.bytes_transferred, total_bytes: data.total_bytes};
                if (['pending', 'preparing', 'uploading', 'finalizing'].includes(data.phase)) {
                    backup.storage_progress.phase = data.phase;
                }
            }
        }
        if (this.status && this.status !== 'active' && backup.status !== this.status) {
            this.loadData({background: true});
        } else {
            this.updateProgressRow(backup);
        }
    }

    updateProgressRow(backup) {
        if (!this.root) return;
        const row = [...this.root.querySelectorAll('[data-row-key]')].find(
            row => row.dataset.rowKey === this.rowKey(backup)
        );
        if (!row) return;
        const progress = row.querySelector('.progress-bar');
        if (progress) {
            progress.style.width = `${backup.progress}%`;
            progress.setAttribute('aria-valuenow', String(backup.progress));
        }
        const progressText = row.querySelector('.backup-progress-text');
        if (progressText) progressText.textContent = `${backup.progress}%${this.formatETA(backup.estimated_completion)}`;
        const transfer = row.querySelector('.backup-transfer-text');
        if (transfer) transfer.textContent = this.transferText(backup.storage_progress);
        const badge = row.querySelector('.backup-status');
        badge.className = `badge backup-status bg-${getStatusColor(backup.status, 'backup')}-lt`;
        badge.textContent = enumLabel(backup.status);
        const dispatch = row.querySelector('.backup-dispatch');
        if (dispatch) dispatch.innerHTML = renderOperatorDispatch(backup.operator_dispatch);
    }

    destroy() {
        this.lifecycle.abort();
        this.request?.abort();
        clearTimeout(this.searchTimer);
        clearInterval(this.pollingInterval);
        this.files.destroy();
        this.resyncSubscription?.();
        this.updateSubscription?.();
    }
}
