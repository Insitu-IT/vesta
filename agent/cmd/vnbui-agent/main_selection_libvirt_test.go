//go:build libvirt

package main

import (
	"testing"

	"vnbui/agent/internal/backup"
	"vnbui/agent/internal/config"
	"vnbui/agent/internal/resources"
	"vnbui/agent/internal/restore"
)

func TestRealLibvirtProviderSelectsNativeExecutors(t *testing.T) {
	p := newLibvirtProvider("qemu:///system")
	if got := p.Capabilities().BackupMethod; got != "native_push" {
		t.Fatalf("real libvirt backup method = %q", got)
	}
	backups, restores, reconcile, err := selectExecutors(
		&config.Config{Provider: "libvirt"}, resources.New(1, 1), p,
	)
	if err != nil || reconcile == nil {
		t.Fatalf("libvirt executor selection: %v", err)
	}
	if _, ok := backups.(*backup.Executor); !ok {
		t.Fatalf("libvirt backup executor = %T", backups)
	}
	if _, ok := restores.(*restore.Executor); !ok {
		t.Fatalf("libvirt restore executor = %T", restores)
	}
}
