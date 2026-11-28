import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

const capabilities = {
    report_types: [
        { id: 'backup_summary', label: 'Backup Summary', supports_date_range: true },
        { id: 'vm_inventory', label: 'VM Inventory', supports_date_range: false },
    ],
    formats: ['pdf', 'json'],
    date_ranges: ['7d', '30d', 'custom'],
    date_range_aliases: { week: '7d' },
    default_date_range: '30d',
};
const saved = {
    id: 'saved',
    name: 'Legacy report',
    report_type: 'custom',
    format: 'json',
    schedule: 'weekly',
    recipients: ['ops@example.test'],
    filters: { date_range: 'week', unrelated: true },
    warnings: [{ code: 'unsupported_report_type', message: 'Choose a supported report type.' }],
};

async function setup({status = 'completed'} = {}) {
    const calls = [];
    const downloads = [];
    const toasts = [];
    const nodes = {
        'reports-page': {},
        'report-submit': {},
        'report-date-fields': {},
        'report-snapshot-info': {},
        'custom-date-range': {},
        'report-modal-title': {},
        'report-configuration-help': {},
        'report-clear-delivery': {},
        'modal-generate-report': {addEventListener() {}},
    };
    const form = {
        reportValidity: () => true,
        reset() {},
        elements: {
            report_type: {value: 'backup_summary'}, date_range: {value: '7d'},
            format: {value: 'json'}, name: {value: 'Weekly backups'},
            start_date: {value: ''}, end_date: {value: ''}, clear_delivery: {checked: false},
        },
    };
    nodes['report-form'] = form;
    const modal = {show() {}, hide() {}};
    const context = vm.createContext({
        window: {
            t: (key, values) => values ? `${key} ${values.error}` : key,
            vnbui: {
                currentUserRole: 'operator',
                showToast: (...args) => toasts.push(args),
                downloadExecution: async id => downloads.push(id),
                refreshPage: async () => {},
            },
        },
        document: {getElementById: key => nodes[key]},
        bootstrap: {Modal: {getInstance: () => modal, getOrCreateInstance: () => modal}},
    });
    const source = await readFile(new URL('../src/pages/reports.js', import.meta.url), 'utf8');
    const apiClient = {
        get: async path => {
            if (path === '/api/v1/reports/saved') return saved;
            if (path === '/api/v1/reports') return {reports: [saved]};
            assert.equal(path, '/api/v1/report-capabilities');
            return capabilities;
        },
        post: async (path, body) => {
            calls.push([path, body]);
            if (path === '/api/v1/reports') return {id: 'report'};
            assert.equal(path, '/api/v1/reports/report/generate');
            return {status, execution_id: 'execution', error: 'Saved definition is invalid.'};
        },
        put: async (path, body) => calls.push([path, body]),
    };
    const dependencies = {
        '../api/client.js': {apiClient},
        '../utils/security.js': {escapeHtml: String},
        '../utils/format.js': {formatDate: String},
    };
    const module = new vm.SourceTextModule(source, {context});
    await module.link(specifier => {
        const exports = Object.entries(dependencies[specifier]);
        return new vm.SyntheticModule(exports.map(([key]) => key), function () {
            for (const [key, value] of exports) this.setExport(key, value);
        }, {context});
    });
    await module.evaluate();
    const page = new module.namespace.ReportsPage();
    const html = await page.render();
    return {page, html, calls, downloads, toasts, form, nodes};
}

const plain = value => JSON.parse(JSON.stringify(value));

test('manual Week and quick Week send the canonical nested 7d range', async () => {
    const {page, html, calls, downloads, form, nodes} = await setup();
    assert.match(html, /<option value="7d">reports.range_week<\/option>/);
    assert.doesNotMatch(html, /<option value="(?:compliance|health|activity)">/);
    await page.quickReport('backup_summary');
    assert.deepEqual(plain(calls[0][1].filters), {date_range: '7d'});
    await page.submitGenerateReport(form);
    assert.deepEqual(plain(calls[2][1]), {
        name: 'Weekly backups', report_type: 'backup_summary', format: 'json',
        filters: {date_range: '7d'},
    });
    form.elements.report_type.value = 'vm_inventory';
    page.updateRangeFields(form);
    assert.ok(nodes['report-date-fields'].hidden);
    assert.ok(!nodes['report-snapshot-info'].hidden);
    await page.quickReport('vm_inventory');
    assert.deepEqual(plain(calls[4][1].filters), {});
    assert.deepEqual(downloads, ['execution', 'execution', 'execution']);
});

test('repairing a saved definition preserves its download and can explicitly clear legacy delivery metadata', async () => {
    const {page, html, calls, form, nodes} = await setup();
    assert.match(html, /data-report-action="download" data-report-id="saved"/);
    assert.match(html, /data-report-action="edit" data-report-id="saved"/);
    assert.doesNotMatch(html, /data-report-action="run" data-report-id="saved"/);
    await page.openReportEditor('saved');
    assert.equal(form.elements.date_range.value, '7d');
    assert.equal(nodes['report-clear-delivery'].hidden, false);
    form.elements.report_type.value = 'backup_summary';
    form.elements.date_range.value = 'custom';
    form.elements.start_date.value = '2026-08-01';
    form.elements.end_date.value = '2026-08-12';
    form.elements.clear_delivery.checked = true;
    await page.submitGenerateReport(form);
    assert.deepEqual(plain(calls), [['/api/v1/reports/saved', {
        name: 'Legacy report', report_type: 'backup_summary', format: 'json',
        schedule: null, recipients: [],
        filters: {date_range: 'custom', start_date: '2026-08-01', end_date: '2026-08-12T23:59:59.999999Z', unrelated: true},
    }]]);
});

test('failed generation displays the execution error without success or download', async () => {
    const {page, downloads, toasts} = await setup({status: 'failed'});
    await page.quickReport('backup_summary');
    assert.deepEqual(downloads, []);
    assert.ok(!toasts.some(([, severity]) => severity === 'success'));
    assert.deepEqual(toasts.at(-1), ['reports.generate_failed Saved definition is invalid.', 'error']);
});
