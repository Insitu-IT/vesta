package backup

import (
	"fmt"
	"io/fs"
	"os"
	"path/filepath"
	"strings"
)

func validateMockStage(path string, encrypted bool) error {
	if !filepath.IsAbs(path) || filepath.Clean(path) != path {
		return fmt.Errorf("mock stage must be an absolute canonical directory")
	}
	canonical, err := filepath.EvalSymlinks(path)
	if err != nil || canonical != path {
		return fmt.Errorf("mock stage must be free of symlinks")
	}
	info, err := os.Lstat(path)
	if err != nil || !info.IsDir() || info.Mode().Perm()&0077 != 0 {
		return fmt.Errorf("mock stage must be a private directory")
	}
	dataFiles := 0
	err = filepath.WalkDir(path, func(filename string, entry fs.DirEntry, err error) error {
		if err != nil || entry.IsDir() {
			return err
		}
		info, err := entry.Info()
		if err != nil {
			return err
		}
		if !info.Mode().IsRegular() {
			return fmt.Errorf("non-regular mock staging file: %s", entry.Name())
		}
		if mockDataFile(entry.Name()) {
			dataFiles++
			if encrypted && !strings.HasSuffix(entry.Name(), ".enc") {
				return fmt.Errorf("plaintext remains in an encrypted mock stage: %s", entry.Name())
			}
		}
		return nil
	})
	if err == nil && dataFiles == 0 {
		err = fmt.Errorf("mock stage has no backup data files")
	}
	return err
}

func mockDataFile(name string) bool {
	for _, pattern := range backupDataPatterns {
		if strings.HasSuffix(name, strings.TrimPrefix(pattern, "*")) {
			return true
		}
	}
	return false
}
