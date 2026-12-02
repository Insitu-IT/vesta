package backup

import (
	"os"
	"path/filepath"
	"testing"

	"vnbui/agent/internal/config"
	"vnbui/agent/internal/models"
	"vnbui/agent/internal/resources"
)

func TestPathOnlyBackupRequiresExplicitMockProvider(t *testing.T) {
	executor := NewExecutor(&config.Config{Provider: "libvirt", MockVirtnbdbackup: true}, resources.New(1, 1))
	if _, err := executor.StartBackup(&models.BackupRequest{VMName: "fixture"}); err == nil {
		t.Fatal("live libvirt admitted the mock path")
	}

}

func TestMockBackupRefusesMissingRequiredKeyBeforeCollecting(t *testing.T) {
	root := t.TempDir()
	executor := NewExecutor(&config.Config{
		Provider: "mock", MockVirtnbdbackup: true, VirtnbdbackupPath: filepath.Join(root, "fixture-executable"),
	}, resources.New(1, 1))
	destination := filepath.Join(root, "never-created")
	_, err := executor.StartBackup(&models.BackupRequest{
		BackupID: "fixture", VMName: "fixture", OutputPath: destination, EncryptionType: models.EncryptionTypeAES256GCM,
	})
	if err == nil {
		t.Fatal("admitted mock backup without required encryption key")
	}
	if _, err := os.Stat(destination); !os.IsNotExist(err) {
		t.Fatalf("incomplete encryption config created a stage: %v", err)
	}
}

func TestCompletedMockBackupRequiresValidStage(t *testing.T) {
	root := filepath.Join(t.TempDir(), "private-stage")
	if err := os.Mkdir(root, 0700); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "vmconfig.xml"), []byte("<domain/>"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := validateMockStage(root, true); err == nil {
		t.Fatal("closed a metadata-only stage")
	}
	if err := os.WriteFile(filepath.Join(root, "disk.raw.enc"), []byte("closed test fixture"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := validateMockStage(root, true); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(root, "additional.raw"), []byte("ordinary fixture data"), 0600); err != nil {
		t.Fatal(err)
	}
	if err := validateMockStage(root, true); err == nil {
		t.Fatal("accepted an encrypted stage containing plaintext")
	}
}
