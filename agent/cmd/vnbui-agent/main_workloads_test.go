package main

import (
	"context"
	"os"
	"path/filepath"
	"testing"

	"vnbui/agent/internal/config"
	"vnbui/agent/internal/provider"
	"vnbui/agent/internal/sysutil"
)

func TestNativeWorkloadStartupModes(t *testing.T) {
	previousNew, previousCheck := newLibvirtProvider, checkLibvirtLibrary
	t.Cleanup(func() { newLibvirtProvider, checkLibvirtLibrary = previousNew, previousCheck })
	newLibvirtProvider = func(string) provider.VMProvider {
		t.Fatal("constructed provider without the libvirt library")
		return nil
	}
	checkLibvirtLibrary = func() error {
		return errLibvirtNotInstalled
	}
	for _, tc := range []struct {
		mode, wantProvider, wantStatus string
		wantError                      bool
	}{
		{"auto", "none", "not_installed", false},
		{"vm,files", "libvirt", "not_installed", false},
		{"vm", "libvirt", "not_installed", true},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			cfg := &config.Config{Provider: "libvirt", Workloads: tc.mode, LibvirtURI: "qemu:///system"}
			p, err := connectConfiguredProvider(context.Background(), cfg)
			if (err != nil) != tc.wantError || p != nil || cfg.Provider != tc.wantProvider || cfg.VMWorkloadStatus != tc.wantStatus {
				t.Fatalf("provider=%v err=%v configured=%s status=%s", p, err, cfg.Provider, cfg.VMWorkloadStatus)
			}
			report := cfg.CapabilityReport(false)
			if report["vm_workload_available"] != false || report["backup_method"] != nil {
				t.Fatalf("unavailable VM advertised as usable: %v", report)
			}
		})
	}
}

func TestAutoCanEnrollBeforeAnyFileSetIsDeclared(t *testing.T) {
	root := t.TempDir()
	cfg := &config.Config{
		Provider:         "libvirt",
		Workloads:        "auto",
		KeyFilePath:      filepath.Join(root, "agent.key"),
		FileBackupConfig: filepath.Join(root, "file-backups.json"),
	}
	// The fresh RPM provisions this directory even before files are configured.
	journalPath := filepath.Join(root, "file-backups")
	if err := os.Mkdir(journalPath, 0700); err != nil {
		t.Fatal(err)
	}
	files, err := configureWorkloads(cfg)
	if err != nil || files || cfg.FileWorkloadStatus != "unconfigured" || len(cfg.ManagedFileSets) != 0 {
		t.Fatalf("files=%t err=%v status=%s sets=%v", files, err, cfg.FileWorkloadStatus, cfg.ManagedFileSets)
	}
	// On a host without the optional VM runtime, auto mode ultimately selects
	// the Linux provider. Its empty file-set configuration is still observable.
	cfg.Provider = "none"
	if path := cfg.StorageMeasurementPath(); path != journalPath || cfg.StorageRole() != "journal" {
		t.Fatalf("unconfigured agent: storage path=%q role=%q", path, cfg.StorageRole())
	}
	info, err := sysutil.GetSystemInfo(cfg.StorageMeasurementPath())
	if err != nil || !info.DiskKnown || info.DiskTotalBytes <= 0 || info.DiskError != "" {
		t.Fatalf("fresh agent journal measurement unavailable: %#v (%v)", info, err)
	}

	cfg.Provider = "libvirt"
	cfg.Workloads = "unknown"
	if _, err := configureWorkloads(cfg); err == nil {
		t.Fatal("accepted an unrecognized workload")
	}
	cfg.Workloads, cfg.Provider = "files", "unknown"
	if _, err := configureWorkloads(cfg); err == nil {
		t.Fatal("accepted an unrecognized provider")
	}
}
