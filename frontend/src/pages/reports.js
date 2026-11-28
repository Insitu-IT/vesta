/**
 * Report definitions and on-demand generation.
 */
import { apiClient } from '../api/client.js';
import { escapeHtml } from '../utils/security.js';
import { formatDate } from '../utils/format.js';

const typeLabels = {
    backup_summary: 'report_backup_summary',
    vm_inventory: 'report_vm_inventory',
    schedule_status: 'report_schedule_status',
    failed_backups: 'report_failed_backups',
    storage_usage: 'report_storage',
    agent_health: 'report_agent_status',
};

const rangeLabels = {
    today: 'range_today',
    '7d': 'range_week',
    '30d': 'range_month',
    '90d': 'range_quarter',
    '365d': 'range_year',
    custom: 'range_custom',
};

const blockingWarnings = new Set([
    'unsupported_report_type', 'invalid_report_date_range', 'unsupported_report_format',
]);

export class ReportsPage {
    constructor() {
        this.reports = [];
        this.capabilities = null;
        this.editing = null;
        this.saving = false;
    }

    get canManage() {
        return ['admin', 'operator'].includes(window.vnbui?.currentUserRole);
    }

    async loadData() {
        const [reports, capabilities] = await Promise.allSettled([
            apiClient.get('/api/v1/reports'),
            apiClient.get('/api/v1/report-capabilities'),
        ]);
        this.reports = reports.value?.items || reports.value?.reports || [];
        this.capabilities = capabilities.value || null;
        this.reportsFailed = reports.status === 'rejected';
    }

    async render() {
        const t = window.t;
        await this.loadData();
        const canGenerate = this.canManage && this.capabilities;
        return `
            <div id="reports-page">
                <div class="page-header d-print-none">
                    <div class="container-xl">
                        <div class="row g-2 align-items-center">
                            <div class="col">
                                <h2 class="page-title">${t('reports.page_title')}</h2>
                                <div class="text-secondary mt-1">${t('reports.page_subtitle')}</div>
                            </div>
                            ${canGenerate ? `
                                <div class="col-auto">
                                    <button class="btn btn-primary" data-report-action="create">${t('reports.generate_report')}</button>
                                </div>
                            ` : ''}
                        </div>
                    </div>
                </div>

                <div class="page-body">
                    <div class="container-xl">
                        ${!this.capabilities ? `<p class="alert alert-warning">${t('reports.capabilities_unavailable')}</p>` : ''}
                        <div class="row row-cards">
                            ${canGenerate ? this.renderQuickReports() : ''}
                            <div class="${canGenerate ? 'col-lg-9' : 'col-12'}">
                                <div class="card">
                                    <div class="card-header">
                                        <h3 class="card-title">${t('reports.all_reports')}</h3>
                                    </div>
                                    ${this.renderReportTable()}
                                </div>
                            </div>
                        </div>
                    </div>
                </div>
                ${canGenerate ? this.renderGenerateReportModal() : ''}
            </div>
        `;
    }

    afterRender() {
        const root = document.getElementById('reports-page');
        root.addEventListener('click', event => {
            const button = event.target.closest('[data-report-action]');
            if (!button) return;
            const { reportAction, reportId, reportType } = button.dataset;
            if (reportAction === 'create') this.openReportEditor();
            if (reportAction === 'quick') this.quickReport(reportType);
            if (reportAction === 'edit') this.openReportEditor(reportId);
            if (reportAction === 'run') this.runReport(reportId);
            if (reportAction === 'download') window.vnbui.downloadReport(reportId);
            if (reportAction === 'delete') {
                const report = this.reports.find(item => item.id === reportId);
                if (report) window.vnbui.deleteReport(report.id, report.name);
            }
        });
        const form = document.getElementById('report-form');
        if (form) {
            form.elements.report_type.addEventListener('change', () => this.updateRangeFields(form));
            form.elements.date_range.addEventListener('change', () => this.updateRangeFields(form));
            form.addEventListener('submit', event => {
                event.preventDefault();
                this.submitGenerateReport(form);
            });
        }
    }

    reportType(id) {
        return this.capabilities?.report_types.find(type => type.id === id);
    }

    typeLabel(id) {
        const key = Object.hasOwn(typeLabels, id) ? typeLabels[id] : null;
        return key ? window.t(`reports.${key}`) : this.reportType(id)?.label || id;
    }

    renderQuickReports() {
        const t = window.t;
        return `
            <div class="col-lg-3">
                <div class="card">
                    <div class="card-header"><h3 class="card-title">${t('reports.quick_reports')}</h3></div>
                    <div class="list-group list-group-flush">
                        ${this.capabilities.report_types.map(type => `
                            <button type="button" class="list-group-item list-group-item-action" data-report-action="quick" data-report-type="${escapeHtml(type.id)}">
                                <div class="fw-medium">${escapeHtml(this.typeLabel(type.id))}</div>
                                <div class="text-secondary small">${t(type.supports_date_range ? 'reports.range_week' : 'reports.snapshot')}</div>
                            </button>
                        `).join('')}
                    </div>
                </div>
            </div>
        `;
    }

    renderReportTable() {
        const t = window.t;
        if (this.reportsFailed || this.reports.length === 0) {
            return `<p class="card-body text-secondary mb-0">${t(this.reportsFailed ? 'reports.load_failed' : 'reports.empty_title')}</p>`;
        }
        return `
            <div class="table-responsive">
                <table class="table table-vcenter card-table">
                    <thead>
                        <tr>
                            <th>${t('reports.col_name')}</th>
                            <th>${t('reports.col_type')}</th>
                            <th>${t('reports.format')}</th>
                            <th>${t('reports.col_last_generated')}</th>
                            <th>${t('common.actions')}</th>
                        </tr>
                    </thead>
                    <tbody>${this.reports.map(report => this.renderReportRow(report)).join('')}</tbody>
                </table>
            </div>
        `;
    }

    renderReportRow(report) {
        const t = window.t;
        const id = escapeHtml(report.id);
        const knowsType = this.reportType(report.report_type);
        const warnings = report.warnings || [];
        const runnable = knowsType && !warnings.some(warning => blockingWarnings.has(warning.code));
        return `
            <tr>
                <td>
                    <div class="fw-medium">${escapeHtml(report.name)}</div>
                    ${warnings.map(warning => `<div class="text-warning small">${escapeHtml(warning.message)}</div>`).join('')}
                </td>
                <td>${escapeHtml(this.typeLabel(report.report_type))}</td>
                <td class="text-uppercase">${escapeHtml(report.format)}</td>
                <td>${report.last_run_at ? formatDate(report.last_run_at) : '—'}</td>
                <td>
                    <div class="btn-list">
                        <button class="btn btn-sm btn-primary" data-report-action="download" data-report-id="${id}">${t('reports.download')}</button>
                        ${this.canManage && this.capabilities ? `
                            ${runnable ? `<button class="btn btn-sm" data-report-action="run" data-report-id="${id}">${t('reports.generate_button')}</button>` : ''}
                            <button class="btn btn-sm" data-report-action="edit" data-report-id="${id}">${t('reports.edit')}</button>
                        ` : ''}
                        ${this.canManage ? `<button class="btn btn-sm btn-ghost-danger" data-report-action="delete" data-report-id="${id}">${t('reports.delete_report')}</button>` : ''}
                    </div>
                </td>
            </tr>
        `;
    }

    renderGenerateReportModal() {
        const t = window.t;
        return `
            <div class="modal modal-blur fade" id="modal-generate-report" tabindex="-1" aria-labelledby="report-modal-title" aria-hidden="true">
                <div class="modal-dialog modal-dialog-centered">
                    <div class="modal-content">
                        <div class="modal-header">
                            <h5 class="modal-title" id="report-modal-title">${t('reports.generate_title')}</h5>
                            <button type="button" class="btn-close" data-bs-dismiss="modal" aria-label="${t('common.cancel')}"></button>
                        </div>
                        <form id="report-form">
                            <div class="modal-body">
                                <p id="report-configuration-help" class="text-secondary" hidden></p>
                                <label class="form-label" for="report-name">${t('reports.col_name')}</label>
                                <input type="text" class="form-control mb-3" id="report-name" name="name" maxlength="234">
                                <label class="form-label" for="report-type">${t('reports.report_type')}</label>
                                <select class="form-select mb-3" id="report-type" name="report_type" required>
                                    <option value="" disabled>${t('reports.choose_type')}</option>
                                    ${this.capabilities.report_types.map(type => `<option value="${escapeHtml(type.id)}">${escapeHtml(this.typeLabel(type.id))}</option>`).join('')}
                                </select>
                                <div id="report-date-fields">
                                    <label class="form-label" for="report-date-range">${t('reports.date_range')}</label>
                                    <select class="form-select mb-3" id="report-date-range" name="date_range">
                                        <option value="" disabled>${t('reports.choose_range')}</option>
                                        ${this.capabilities.date_ranges.map(token => `
                                            <option value="${escapeHtml(token)}">${escapeHtml(Object.hasOwn(rangeLabels, token) ? t(`reports.${rangeLabels[token]}`) : token)}</option>
                                        `).join('')}
                                    </select>
                                    <div class="row" id="custom-date-range" hidden>
                                        <div class="col-md-6">
                                            <label class="form-label" for="report-start-date">${t('reports.start_date')}</label>
                                            <input type="text" class="form-control mb-3" id="report-start-date" name="start_date" placeholder="YYYY-MM-DD">
                                        </div>
                                        <div class="col-md-6">
                                            <label class="form-label" for="report-end-date">${t('reports.end_date')}</label>
                                            <input type="text" class="form-control mb-3" id="report-end-date" name="end_date" placeholder="YYYY-MM-DD">
                                        </div>
                                    </div>
                                </div>
                                <p class="text-secondary" id="report-snapshot-info" hidden>${t('reports.snapshot_help')}</p>
                                <label class="form-label" for="report-format">${t('reports.format')}</label>
                                <select class="form-select mb-3" id="report-format" name="format" required>
                                    <option value="" disabled>${t('reports.choose_format')}</option>
                                    ${this.capabilities.formats.map(format => `<option value="${escapeHtml(format)}">${escapeHtml(format.toUpperCase())}</option>`).join('')}
                                </select>
                                <label class="form-check" id="report-clear-delivery" hidden>
                                    <input class="form-check-input" type="checkbox" name="clear_delivery">
                                    <span class="form-check-label">${t('reports.clear_delivery')}</span>
                                </label>
                            </div>
                            <div class="modal-footer">
                                <button type="button" class="btn" data-bs-dismiss="modal">${t('common.cancel')}</button>
                                <button type="submit" id="report-submit" class="btn btn-primary">${t('reports.generate_button')}</button>
                            </div>
                        </form>
                    </div>
                </div>
            </div>
        `;
    }

    async openReportEditor(reportId) {
        const t = window.t;
        try {
            const report = reportId ? await apiClient.get(`/api/v1/reports/${encodeURIComponent(reportId)}`) : null;
            const form = document.getElementById('report-form');
            if (!form) return;
            this.editing = report;
            form.reset();
            const { elements } = form;
            const filters = report?.filters || {};
            const legacyRange = this.capabilities.date_range_aliases?.[filters.date_range];
            elements.report_type.value = report?.report_type ?? this.capabilities.report_types[0]?.id;
            elements.format.value = report?.format ?? 'pdf';
            elements.name.value = report?.name ?? '';
            elements.date_range.value = legacyRange ?? filters.date_range ?? this.capabilities.default_date_range;
            if (report?.warnings?.some(warning => warning.code === 'invalid_report_date_range')) {
                elements.date_range.value = '';
            }
            if (filters.date_range === 'custom') {
                elements.start_date.value = filters.start_date || '';
                elements.end_date.value = filters.end_date || '';
            }
            document.getElementById('report-modal-title').textContent = t(report ? 'reports.edit' : 'reports.generate_title');
            document.getElementById('report-submit').textContent = t(report ? 'common.save' : 'reports.generate_button');
            const help = document.getElementById('report-configuration-help');
            help.textContent = (report?.warnings || []).map(warning => warning.message).join(' ');
            help.hidden = !help.textContent;
            document.getElementById('report-clear-delivery').hidden = !(report?.schedule || report?.recipients?.length);
            this.updateRangeFields(form);
            bootstrap.Modal.getOrCreateInstance(document.getElementById('modal-generate-report')).show();
        } catch (error) {
            window.vnbui.showToast(t('reports.load_failed_detail', { error: error.message }), 'error');
        }
    }

    updateRangeFields(form) {
        const { report_type, date_range, start_date, end_date } = form.elements;
        const type = this.reportType(report_type.value);
        const ranged = type?.supports_date_range === true;
        const custom = ranged && date_range.value === 'custom';
        document.getElementById('report-date-fields').hidden = !ranged;
        document.getElementById('report-snapshot-info').hidden = !type || ranged;
        document.getElementById('custom-date-range').hidden = !custom;
        date_range.required = ranged;
        start_date.required = custom;
        end_date.required = custom;
    }

    readFilters(form) {
        const original = this.editing?.filters;
        const filters = original && typeof original === 'object' && !Array.isArray(original) ? { ...original } : {};
        const { report_type, date_range, start_date, end_date } = form.elements;
        if (!this.reportType(report_type.value)?.supports_date_range) {
            delete filters.date_range;
            delete filters.start_date;
            delete filters.end_date;
            return filters;
        }
        filters.date_range = date_range.value;
        if (filters.date_range !== 'custom') {
            delete filters.start_date;
            delete filters.end_date;
            return filters;
        }
        filters.start_date = start_date.value.trim();
        const end = end_date.value.trim();
        // API boundaries are inclusive timestamps. Expand newly entered calendar
        // dates to include the full UTC day while preserving stored boundaries.
        filters.end_date = end !== original?.end_date && /^\d{4}-\d{2}-\d{2}$/.test(end)
            ? `${end}T23:59:59.999999Z` : end;
        return filters;
    }

    async submitGenerateReport(form) {
        if (!form.reportValidity() || this.saving) return;
        const t = window.t;
        const editing = this.editing;
        this.saving = true;
        const button = document.getElementById('report-submit');
        button.disabled = true;
        try {
            const { name, report_type, format, clear_delivery } = form.elements;
            const payload = { report_type: report_type.value, format: format.value, filters: this.readFilters(form) };
            payload.name = name.value.trim() || this.defaultName(payload.report_type);
            if (editing) {
                if (clear_delivery.checked) Object.assign(payload, { schedule: null, recipients: [] });
                await apiClient.put(`/api/v1/reports/${encodeURIComponent(editing.id)}`, payload);
                window.vnbui.showToast(t('reports.saved'), 'success');
            } else {
                const report = await apiClient.post('/api/v1/reports', payload);
                await this.generateAndDownload(report.id);
            }
            const modal = document.getElementById('modal-generate-report');
            modal.addEventListener('hidden.bs.modal', () => window.vnbui.refreshPage(), { once: true });
            bootstrap.Modal.getInstance(modal).hide();
        } catch (error) {
            window.vnbui.showToast(t(editing ? 'reports.save_failed' : 'reports.generate_failed', { error: error.message }), 'error');
        } finally {
            button.disabled = false;
            this.saving = false;
        }
    }

    defaultName(type) {
        return `${this.typeLabel(type)} - ${new Date().toISOString().split('T')[0]}`;
    }

    async quickReport(type) {
        const capability = this.reportType(type);
        if (!capability || this.saving) return;
        const t = window.t;
        this.saving = true;
        try {
            const filters = capability.supports_date_range ? { date_range: '7d' } : {};
            const report = await apiClient.post('/api/v1/reports', {
                name: this.defaultName(type), report_type: type, filters,
            });
            await this.generateAndDownload(report.id);
            await window.vnbui.refreshPage();
        } catch (error) {
            window.vnbui.showToast(t('reports.generate_failed', { error: error.message }), 'error');
        } finally {
            this.saving = false;
        }
    }

    async runReport(reportId) {
        if (this.saving) return;
        this.saving = true;
        try {
            await this.generateAndDownload(reportId);
            await window.vnbui.refreshPage();
        } catch (error) {
            window.vnbui.showToast(window.t('reports.generate_failed', { error: error.message }), 'error');
        } finally {
            this.saving = false;
        }
    }

    async generateAndDownload(reportId) {
        const t = window.t;
        window.vnbui.showToast(t('reports.generating'), 'info');
        const execution = await apiClient.post(`/api/v1/reports/${encodeURIComponent(reportId)}/generate`);
        if (execution.status !== 'completed') throw new Error(execution.error || t('reports.generation_incomplete'));
        window.vnbui.showToast(t('reports.generated'), 'success');
        await window.vnbui.downloadExecution(execution.execution_id);
    }
}
