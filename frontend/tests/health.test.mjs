import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import vm from 'node:vm';

async function setup(lang, response) {
    const calls = [];
    const locale = JSON.parse(await readFile(new URL(`../public/locales/${lang}.json`, import.meta.url)));
    const context = vm.createContext({
        window: {
            t(key, values = {}) {
                const value = key.split('.').reduce((result, part) => result?.[part], locale) ?? key;
                return value.replace(/{{(\w+)}}/g, (_, name) => values[name] ?? '');
            },
        },
    });
    const source = await readFile(new URL('../src/pages/health.js', import.meta.url), 'utf8');
    const pageModule = new vm.SourceTextModule(source, {context});
    const dependencies = {
        '../api/client.js': {apiClient: {async get(path) {
            calls.push(path);
            if (response instanceof Error) throw response;
            return response;
        }}},
        '../services/auth.service.js': {authService: {hasRole: () => false}},
    };
    await pageModule.link(async specifier => {
        const values = dependencies[specifier];
        if (values) {
            const names = Object.keys(values);
            return new vm.SyntheticModule(names, function () {
                for (const name of names) this.setExport(name, values[name]);
            }, {context});
        }
        const content = await readFile(new URL(specifier, new URL('../src/pages/health.js', import.meta.url)), 'utf8');
        return new vm.SourceTextModule(content, {context});
    });
    await pageModule.evaluate();
    const page = new pageModule.namespace.HealthPage();
    const rendered = await page.render();
    assert.deepEqual(calls, ['/api/v1/health']);
    return {page, rendered, locale};
}

for (const lang of ['en', 'he']) {
    test(`${lang} health shows measured coverage, catalog bytes, and process liveness`, async () => {
        const observedAt = new Date(Date.now() - 60_000).toISOString();
        const { page, rendered, locale } = await setup(lang, {
            status: 'degraded', timestamp: observedAt,
            storage: {
                scope: 'agent_staging_or_journal', status: 'degraded', observed_at: observedAt,
                agents_total: 3, agents_measured: 2, agents_low: 1, agents_unknown: 1,
                used_space: 0, backup_count: 0,
            },
            api: {scope: 'process_liveness', status: 'healthy', version: 'test', observed_at: observedAt},
            metrics: {pending_jobs: 0, total_vms: null},
            s3: {status: 'unknown', configured: false, error: 'Configuration unavailable.'},
        });
        assert.ok(rendered.includes(locale.health.storage_scope));
        assert.ok(rendered.includes(locale.health.backup_storage_used));
        assert.match(page.renderStorageHealth(), /2 \/ 3/);
        assert.match(page.renderStorageHealth(), /<time datetime=/);
        assert.match(page.renderStorageHealth(), /0 B/);
        assert.ok(page.renderAPIHealth().includes(locale.health.api_responding));
        assert.match(page.renderAPIHealth(), /<time datetime=/);
        assert.match(page.renderMetrics(), />0<\/td>/);
        assert.match(page.renderMetrics(), />—<\/td>/);
        assert.match(page.renderS3Health(), /Configuration unavailable/);
    });
}

test('missing, null and old unmeasured fields cannot produce false zeros or green cards', async () => {
    const { page, locale } = await setup('en', {
        storage: {status: 'healthy', used_space: null, backup_count: null},
        api: {status: 'healthy'},
        metrics: {pending_jobs: null}, database: {connections: null},
    });
    assert.ok(page.renderStorageHealth().includes(locale.health.no_fresh_storage));
    for (const card of [page.renderAPIHealth(), page.renderStorageHealth(), page.renderS3Health()]) {
        assert.ok(card.includes(locale.enums.status.unknown));
        assert.doesNotMatch(card, /bg-success/);
    }
    assert.doesNotMatch(page.renderMetrics(), />0<\/td>/);
    assert.doesNotMatch(page.renderAgentsHealth(), /0 \/ 0/);
    const error = await setup('en', new Error('network failed'));
    assert.ok(error.rendered.includes(locale.health.load_failed));
});
