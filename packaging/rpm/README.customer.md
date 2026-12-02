# Install the Vesta Agent RPM

Use the Vesta Agent RPM for the host's Enterprise Linux release. The same RPM
supports Linux file sets and native libvirt VMs. It includes the systemd service,
the offline `vesta-restore` command, and optional native staging and recovery tools.
[GitHub Releases](https://github.com/Insitu-IT/vesta/releases/latest)

Consult the licence and notices for the exact RPM release you installed. The
RPM includes the full product licence and upstream dependency notices as
`%license` documents under `/usr/share/licenses/vesta-agent/`. Keep those notices
with redistributed packages.

## Host requirements and configuration

Choose the x86_64 filename containing `.el9.` or `.el10.`.
On a file-only host, use `/etc/vesta/agent-files.env.example` as the starting
environment and declare only the directories to protect in
`/etc/vesta/file-backups.json`. The agent can enroll before creating that
file. On VM hosts, use `/etc/vesta/agent.env.example` and provide access to
`qemu:///system`. Native push requires libvirt **11.10.x or 12.7.x**, the
libvirt QEMU driver and Python bindings, **qemu-img 10.1.x**, a running domain
using **QEMU 10.1.x**, and libvirt socket, QEMU directory ACL and SELinux access.
Check the source domain's backup and checkpoint interfaces before protecting it.

The service defaults to `VESTA_WORKLOADS=auto`. Use `vm`, `files`, or
`vm,files` in `/etc/vesta/agent.env` to select the workloads explicitly.
On mixed hosts with an unavailable VM runtime, the agent reports the condition
and keeps the configured file backup workload available. Restart the agent after
restoring libvirt or configuring a file set.

Provision `/etc/vesta/agent.env` privately with the site's backend URL, serving
and client trust, scoped registration/authentication inputs and stable identity.
Do not copy credentials into shell arguments or logs. The agent's journal and
identity under `/var/lib/vesta` are recovery material; preserve them during updates.
Enrollment requires a scoped registration key from the running backend. Do not
disable TLS verification or give the agent unrestricted sudo to bypass setup.

## Install or update safely

Verify the package source/checksum and the site's signature policy before install.
Use the normal dependency-resolving package manager; do not force missing
dependencies. Use a package signed or otherwise authenticated according to your site's release policy. No libvirt/QEMU package or VM change is part of an agent-only update.

Before an important host update, pause new admissions and review active/uncertain
attempts. Retain a rollback package and current configuration/key/journal custody.
The agent service may be replaced/restarted during its package transaction; that
does not prove a previously started producer has stopped. Do not restart libvirt,
QEMU, VMs or the host to make the agent update complete.

For upgrades from the former package name, see the [RPM lifecycle guide](INSTALL_UNINSTALL_BEHAVIOR.md). Existing installations retain their backup and credential paths and service identity.

## Diagnostics and recovery

The Agents console shows reported workload availability. The host administrator
can inspect the running service and its journal during active backups:

```bash
systemctl status vesta-agent --no-pager
journalctl -u vesta-agent -b --no-pager -o short-iso
```

At the default log level, look for `workload availability` for the effective
mode and workload states evaluated by the service account. Check preceding
journal entries when a workload or initial startup fails.

Agent metrics use the `vesta_agent_` prefix. Update saved dashboards and alerts that use the previous prefix before upgrading the agent.

Use the backend's System Health diagnostic download to correlate agent and
operation UUIDs. Raw logs may contain customer information; inspect/sanitize
them locally before sharing. Do not export environment, keys, VM XML or disks
as diagnostics. Never automatically send a report to a vendor endpoint.

For interrupted work, preserve the original attempt/journal and use the product's
same-attempt recovery. A missing job/journal or an expired retention period is not
cleanup authority. Never sweep checkpoints, abort unidentified jobs, remove source
disks or clear a database hold to force progress. Independent VM-changing clients
must retain their operations. If writer termination remains uncertain, keep the
attempt held and escalate; a VM shutdown is a separately reviewed last resort.

`vesta-restore -h` describes the installed offline restore/verification command.
It reconstructs into a new output directory and does not replace an existing VM.
Keep source, accepted backups and key custody intact until the fresh target has
been independently validated.

## Supply and support responsibilities

The RPM ships `supply-contract.json` under its RPM documentation directory.
Its `native-rpm` profile lists the supplied agent, restore command and embedded libraries separately from the host packages you maintain. Check the package inventory, supported libvirt/QEMU dependencies, license and upstream notices for the RPM you receive. Retain those notices if you redistribute the package.
