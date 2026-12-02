#!/usr/bin/env bash
# Run as root on a disposable EL9 or EL10 host with systemd.
set -euo pipefail

if [[ ${EUID} != 0 || $# -lt 1 || $# -gt 2 ]]; then
    echo "Usage as root on a disposable EL9/10 host: $0 VESTA_RPM [LEGACY_RPM]" >&2
    exit 2
fi
vesta_rpm=$(realpath -e -- "$1")
test "$(rpm -qp --qf '%{NAME}' "$vesta_rpm")" = vesta-agent
for package in vesta-agent vesta-agent-files vnbui-agent; do
    if rpm -q --quiet "$package"; then
        echo "An agent package is already installed: $package" >&2
        exit 2
    fi
done
for path in /etc/vesta /etc/vnbui /var/lib/vesta /var/lib/vnbui; do
    if [[ -e $path ]]; then
        echo "Existing agent state found at $path" >&2
        exit 2
    fi
done

state_dir=/var/lib/vesta
config_dir=/etc/vesta
service_user=vesta-agent
legacy_name=
if [[ $# == 2 ]]; then
    legacy_rpm=$(realpath -e -- "$2")
    legacy_name=$(rpm -qp --qf '%{NAME}' "$legacy_rpm")
    case "$legacy_name" in
        vnbui-agent)
            state_dir=/var/lib/vnbui
            config_dir=/etc/vnbui
            service_user=vnbui
            ;;
        vesta-agent|vesta-agent-files) ;;
        *) echo "Unsupported legacy package: $legacy_name" >&2; exit 2 ;;
    esac
    dnf install -y "$legacy_rpm"
    legacy_uid=$(id -u "$service_user")
    printf 'ORCHESTRATOR_URL=https://example.org\n' > "$config_dir/agent.env"
    chmod 600 "$config_dir/agent.env"
    printf 'test enrollment state\n' > "$state_dir/agent.key"
    chmod 600 "$state_dir/agent.key"
    chown "$service_user:$service_user" "$state_dir/agent.key"
    if [[ $legacy_name == vesta-agent-files ]]; then
        state_path="$state_dir/file-backups/recovery-test"
        printf 'test certificate state\n' > "$state_dir/certs/recovery-test"
        mkdir -p /etc/systemd/system/vesta-agent.service.d
        cat > /etc/systemd/system/vesta-agent.service.d/90-rpm-cycle-test.conf <<'UNIT'
[Service]
ExecStart=
ExecStart=/usr/bin/sleep infinity
UNIT
        systemctl daemon-reload
        systemctl enable --now vesta-agent.service
    else
        state_path="$state_dir/backups/recovery-test"
    fi
    printf 'test backup state\n' > "$state_path"
fi

dnf install -y "$vesta_rpm"
rpm -q --quiet vesta-agent
! rpm -q --quiet vnbui-agent
! rpm -q --quiet vesta-agent-files
restore_help=$(vesta-restore -h 2>&1)
[[ $restore_help == 'Usage: vesta-restore '* ]]
test "$(vesta-agent --version)" = "$(rpm -q --qf '%{VERSION}' vesta-agent)"
agent_help=$(vesta-agent --help 2>&1)
[[ $agent_help == 'Usage of vesta-agent:'* ]]
agent_unit=/usr/lib/systemd/system/vesta-agent.service
socket_dropin=/etc/systemd/system/vesta-agent.service.d/11-native-socket.conf
grep -Fxq 'After=network.target virtqemud.socket' "$agent_unit"
if grep -Eq '^(Wants|Requires)=.*virtqemud[.]socket' "$agent_unit"; then
    echo 'Fresh agent unit unconditionally pulls the libvirt socket' >&2
    exit 1
fi
test -f /usr/lib/systemd/system/vesta-native-staging.service
test "$(stat -c '%U' "$state_dir/backups")" = "$service_user"
test "$(stat -c '%a' /var/lib/vesta/certs)" = 700

if [[ $# == 2 ]]; then
    test "$(id -u "$service_user")" = "$legacy_uid"
    test "$(stat -c '%a:%u' "$state_dir/agent.key")" = "600:$legacy_uid"
    test "$(cat "$state_dir/agent.key")" = 'test enrollment state'
    test "$(cat "$state_path")" = 'test backup state'
    test "$(stat -c '%a:%u' /etc/vesta/agent.env)" = 600:0
    if [[ $legacy_name == vesta-agent || $legacy_name == vnbui-agent ]]; then
        grep -Fxq 'Wants=virtqemud.socket' "$socket_dropin"
    else
        test ! -e "$socket_dropin"
    fi
    if [[ $legacy_name == vnbui-agent ]]; then
        cmp /etc/vnbui/agent.env /etc/vesta/agent.env
        test ! -e /usr/lib/systemd/system/vnbui-agent.service
        test ! -d /var/lib/vesta-agent-rpm-migration
    elif [[ $legacy_name == vesta-agent-files ]]; then
        grep -Fxq 'Environment=VESTA_WORKLOADS=files' /etc/systemd/system/vesta-agent.service.d/10-workload-default.conf
        test "$(cat "$state_dir/certs/recovery-test")" = 'test certificate state'
        systemctl is-active --quiet vesta-agent.service
        systemctl is-enabled --quiet vesta-agent.service
    fi
else
    test ! -e "$socket_dropin"
    state_path="$state_dir/backups/recovery-test"
    printf 'test backup state\n' > "$state_path"
    test ! -d /var/lib/vnbui
fi

dnf remove -y vesta-agent
! rpm -q --quiet vesta-agent
test ! -e /usr/lib/systemd/system/vesta-agent.service
test "$(cat "$state_path")" = 'test backup state'
if [[ -n $legacy_name ]]; then
    test "$(cat "$state_dir/agent.key")" = 'test enrollment state'
fi
echo 'Vesta Agent RPM lifecycle checks passed.'
