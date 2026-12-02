# Choose a Vesta download

Open the latest release and expand **Assets**. For an installation, choose one kit and the verification files. [GitHub Releases](https://github.com/Insitu-IT/vesta/releases/latest)

| What you want to do | Download |
| --- | --- |
| Install on a cluster with internet access | The `okd-online-amd64.tar.gz` kit. The cluster pulls the API, web console and KubeVirt agent from GHCR by their signed release digests. |
| Install in a disconnected network | The `okd-offline-amd64.tar.gz` kit. It includes the same installer and the three images for your local registry. |
| Protect Linux directories or native libvirt VMs | One `vesta-agent` RPM for the host’s Enterprise Linux major version, EL9 or EL10. The agent detects the local VM stack and protects the file sets you configure. |
| Operate a running site from a terminal | `vesta-cli-linux-amd64`. [Operator CLI](../../docs/vesta-cli.md) |
| Recover a VM disk or files directly from S3 | `vesta-restore-linux-amd64` on a trusted workstation. [Disk recovery](../okd/runbooks/restore.md#native-raw-disk-recovery) · [File recovery](../okd/runbooks/file-backups.md#recover-a-file-on-a-clean-workstation) |

Download `SHA256SUMS`, `SHA256SUMS.asc` and the release keyring to verify the files you chose. The quickstart walks you through verification and installation. [Quickstart](../../QUICKSTART.md)

## Licenses, inventories and source

The small `licenses-and-sbom.tar.gz` download contains the release inventory, upstream notices and SPDX software bills of materials. The separate `image-sources.tar.gz` and `agent-sources.tar.gz` downloads contain the corresponding third-party source and build material for those components. These downloads are optional for installation. To browse the Vesta Community source itself, open the release’s Git tag.
