# Read backup status with the operator API

Open `/docs` or `/redoc` at the HTTPS address of your Vesta API to browse operations. Download `/openapi.json` from the same address for the schema that matches your installed configuration. These pages work offline. The [API reference on the Vesta website](https://vestabackup.com/docs/api/) also lets you choose a release and the Community or Community with mTLS profile.

## List your backups

Set `VESTA_API` to your API's HTTPS origin. Set `VESTA_CURL_CONFIG` to a private curl configuration containing your authorized operator's authentication header and the site's trusted CA when required.

```sh
curl --fail-with-body --silent --show-error --config "$VESTA_CURL_CONFIG" \
  "$VESTA_API/api/v1/backups"
```

Look up an individual point with `GET /api/v1/backups/{backup_id}`. Use the credentials and organization that own that backup.

## Check an interrupted request

When a request returns a request ID, keep that UUID. If the response was interrupted, read the same request with the original actor and organization:

```sh
curl --fail-with-body --silent --show-error --config "$VESTA_CURL_CONFIG" \
  "$VESTA_API/api/v1/operator/requests/$REQUEST_ID"
```

Check the returned state and the operation’s documented recovery steps before resuming. An accepted request can still be running. To verify a backup end to end, [restore a known file](first-recovery.md).

## Generate a report on demand

Use authenticated `GET /api/v1/report-capabilities` to discover the available report types, formats and date ranges. Each type indicates whether it applies a date range. Backup Summary, Failed Backups and Agent Health use the range for backup data. VM Inventory, Schedule Status and Storage Usage are snapshots of the current system.

An operator or administrator can create a saved definition with `POST /api/v1/reports`. For a seven-day Backup Summary, use this request body.

```json
{
  "name": "Weekly backup summary",
  "report_type": "backup_summary",
  "format": "json",
  "filters": {"date_range": "7d"}
}
```

Call `POST /api/v1/reports/{report_id}/generate` with the returned report ID. When the execution has status `completed`, download it from `GET /api/v1/report-executions/{execution_id}/download`. A failed execution includes an explanation and remains in `GET /api/v1/reports/{report_id}/executions`.

Use `filters.date_range` for new requests. The tokens `7d`, `30d`, `90d`, and `365d` use rolling UTC windows. `today` starts at midnight UTC. An omitted range defaults to `30d` for range-sensitive reports. For `custom`, provide both `filters.start_date` and `filters.end_date` as ISO 8601 dates or timestamps. Both bounds are inclusive. A date without a time means midnight UTC, and a timestamp without an offset is interpreted as UTC. An explicit invalid range is rejected. The older top-level `date_range` field and the aliases `week`, `month`, `quarter`, and `year` are accepted. When a request supplies both range fields, they must agree.

New definitions for `compliance`, `health`, `activity`, and `custom` report types return HTTP 400. For an existing definition, use a partial JSON body with `PUT /api/v1/reports/{report_id}` to set a supported `report_type` and the intended `filters`. Definition edits preserve earlier executions and files. Definitions created by earlier console versions may have omitted the selected range, so check and set the intended period before regenerating.

Reports run on demand. New requests for scheduled runs or email delivery return HTTP 400. Earlier definitions keep their saved schedule and recipients. Their `warnings` fields explain that automatic delivery is inactive. To remove the old metadata, send `{"schedule":null,"recipients":[]}` in the update body.

## Read health from your installation

Use `GET /api/v1/health`. The API status confirms this process can respond. The storage section reports the staging or journal capacity observed by agents. Check the measured and unknown counts and the observation time before acting on a percentage. An agent with stale data contributes to the unknown count. Request the S3 service check separately when you need to confirm connectivity to the configured target. The pending-jobs metric counts queued backup requests visible to your organization.

The interactive demo has its own synthetic data and routes under `/api/v1/demo/`. The published schema labels those routes `x-vesta-availability` with profile `demo`. An ordinary installation returns 404 for them.

## Deprecated operations

Existing scripts can keep using the following calls while you migrate. Paths in the table are relative to `/api/v1`. On a deprecated call the server returns a `Deprecation` header and a link to this guide. The installed OpenAPI document marks the operation or parameter and gives its replacement where one exists.

| If your script uses | What to use now |
| --- | --- |
| `GET /activity/unified` | Use `GET /activity` with the same filters and paging. |
| `GET /health/agents`, `/health/backups`, `/health/system` or `/health/detailed` | Read the sections you need from `GET /health`. For individual agents or failed jobs, read the agent or backup list. Update field mappings when switching. |
| `GET /stats` | Use `GET /dashboard/summary` for the dashboard. The older completed and failed counts span all retained records. The dashboard's recent counts cover 24 hours. |
| `GET /s3/discover` | Send `POST /recovery/s3/discover` with the trust settings and cursor in the request body. This lists recovery points without modifying backups. |
| `POST /s3/import` | This returns HTTP 410. Use recovery discovery to find signed points and restore to a fresh destination. See [recovery from S3](../packaging/okd/runbooks/bucket-recovery.md) for older generations and independent recovery. |
| `PUT /settings/{setting_id}` | Use `PUT /settings/v3` for the keys listed by `GET /settings/v3`. Use the named settings in `PUT /settings` for the remaining supported values. Row IDs are local to each installation. |
| `POST /backups/{backup_id}/retry-upload` | Read the original attempt first. The old request records a refused replay. If the attempt is eligible and you intend to resume work, use `POST /backups/{backup_id}/resume`. |
| `/notifications/rules` and `/notifications/rules/{rule_id}` | You can read stored rule definitions. Delivery uses the global preferences at `/notifications/settings`. Rule definitions have no effect on dispatch. |
| `GET /updates` without `contract=2`, including `?since=…` | Request `/updates?contract=2`, keep the returned `next_cursor`, and pass it as `cursor` on the next read. When the server requests a reset, refresh the affected resource lists. |

To find scripts that still use an older operation, read the local Prometheus counter `vesta_api_deprecated_requests_total`. Its labels identify the HTTP method, route template and response mode. A future breaking release will announce removals in the release notes. Agent integrations have a separate [agent migration guide](operating-with-agents.md).
