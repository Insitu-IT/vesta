package main

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log/slog"
	"os"
	"path/filepath"
	"strings"

	"vnbui/agent/internal/backup"
	"vnbui/agent/internal/config"
	"vnbui/agent/internal/filebackup"
	"vnbui/agent/internal/provider"
	"vnbui/agent/internal/provider/mock"
)

var checkLibvirtLibrary func() error

var errLibvirtNotInstalled = errors.New("install the supported libvirt QEMU stack to enable VM protection")

func configureWorkloads(cfg *config.Config) (bool, error) {
	switch cfg.Provider {
	case "none", "libvirt", "kubevirt", "mock":
	default:
		return false, fmt.Errorf("unsupported VM provider %q", cfg.Provider)
	}
	switch cfg.Workloads {
	case "vm":
		if cfg.Provider == "none" {
			return false, errors.New("the VM workload requires a VM provider")
		}
		return false, nil
	case "files":
		cfg.Provider = "none"
		cfg.VMWorkloadStatus = "disabled"
	case "auto", "vm,files", "files,vm":
		if cfg.Provider != "libvirt" {
			return false, errors.New("automatic and mixed workloads require the local libvirt provider")
		}
		if cfg.Workloads == "auto" {
			_, err := os.Lstat(cfg.FileBackupConfig)
			if errors.Is(err, os.ErrNotExist) {
				cfg.FileWorkloadStatus = "unconfigured"
			} else if err != nil {
				return false, fmt.Errorf("inspect managed file backup configuration: %w", err)
			}
		}
	default:
		return false, errors.New("VESTA_WORKLOADS must be auto, vm, files, or vm,files")
	}
	if cfg.FileBackupState == "" {
		cfg.FileBackupState = filepath.Join(filepath.Dir(cfg.KeyFilePath), "file-backups")
	}
	if cfg.FileWorkloadStatus == "unconfigured" {
		return false, nil
	}
	if !cfg.TLSEnabled || !cfg.TLSVerifyClient || !cfg.EnableAPIKeyValidation ||
		!cfg.HeartbeatEnabled || !strings.HasPrefix(cfg.OrchestratorURL, "https://") {
		return false, errors.New("managed file backups require verified HTTPS, inbound mTLS, API-key validation and heartbeat")
	}
	return true, nil
}

func connectConfiguredProvider(ctx context.Context, cfg *config.Config) (provider.VMProvider, error) {
	switch cfg.Provider {
	case "none":
		return nil, nil
	case "libvirt":
		p, status, err := connectLibvirtProvider(ctx, cfg.LibvirtURI)
		cfg.VMWorkloadStatus = status
		if err == nil || cfg.Workloads == "vm" {
			return p, err
		}
		if cfg.Workloads == "auto" && status == "not_installed" {
			cfg.Provider = "none"
			return nil, nil
		}
		slog.Warn("VM workload unavailable; check the service journal and restart after restoring libvirt access",
			"status", status, "error", err)
		return nil, nil
	case "kubevirt":
		if newKubevirtProvider == nil {
			return nil, errors.New("kubevirt provider unavailable (binary built without kubevirt tag)")
		}
		p := newKubevirtProvider(cfg)
		if scoped, ok := p.(interface {
			SetNamespaceScope(func() []string, []string)
		}); ok && cfg.NamespaceScope != nil {
			scoped.SetNamespaceScope(cfg.SelectedSourceNamespaces, cfg.NamespaceScope.SourceNamespaces)
		}
		return connectVMProvider(p)
	case "mock":
		return connectVMProvider(mock.New())
	default:
		return nil, fmt.Errorf("unsupported VM provider %q", cfg.Provider)
	}
}

func connectVMProvider(p provider.VMProvider) (provider.VMProvider, error) {
	if err := p.Connect(); err != nil {
		p.Disconnect()
		return nil, err
	}
	return p, nil
}

func connectLibvirtProvider(ctx context.Context, uri string) (provider.VMProvider, string, error) {
	if newLibvirtProvider == nil {
		return nil, "runtime_unavailable", errors.New("libvirt provider unavailable (binary built without libvirt tag)")
	}
	if uri != "qemu:///system" {
		return nil, "invalid_uri", errors.New("set LIBVIRT_URI=qemu:///system for native VM protection")
	}
	if err := checkLibvirtLibrary(); err != nil {
		if errors.Is(err, errLibvirtNotInstalled) {
			return nil, "not_installed", err
		}
		return nil, "runtime_unavailable", fmt.Errorf("libvirt shared library could not initialize: %w", err)
	}
	p, err := connectVMProvider(newLibvirtProvider(uri))
	if err != nil {
		return nil, "connection_unavailable", fmt.Errorf("check the libvirt QEMU socket and vesta-agent account access: %w", err)
	}
	if err := backup.CheckNativePushRuntime(ctx); err != nil {
		p.Disconnect()
		return nil, "runtime_unavailable", err
	}
	return p, "available", nil
}

func checkWorkloads(cfg *config.Config, filesEnabled bool) error {
	ctx := context.Background()
	p, vmErr := connectConfiguredProvider(ctx, cfg)
	if p != nil {
		defer p.Disconnect()
	}
	if filesEnabled {
		if err := filebackup.CheckConfiguration(cfg.FileBackupConfig, cfg.FileBackupState); err != nil {
			return err
		}
		cfg.FileWorkloadStatus = "configured"
	}
	report := map[string]string{"provider": cfg.Provider}
	if cfg.VMWorkloadStatus != "" {
		report["vm_workload"] = cfg.VMWorkloadStatus
	}
	if cfg.FileWorkloadStatus != "" {
		report["file_workload"] = cfg.FileWorkloadStatus
	}
	if err := json.NewEncoder(os.Stdout).Encode(report); err != nil {
		return err
	}
	return vmErr
}
