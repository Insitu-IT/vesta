package api

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"

	"vnbui/agent/internal/backup"
	"vnbui/agent/internal/config"
	"vnbui/agent/internal/models"
	"vnbui/agent/internal/restore"
)

type polledBackup struct{ backup.ExecutorIface }

func (polledBackup) GetProgress(id string) *models.BackupProgress {
	return &models.BackupProgress{BackupID: id, Status: models.TaskStatusCompleted}
}

type polledRestore struct{ restore.ExecutorIface }

func (polledRestore) GetProgress(id string) *models.RestoreProgress {
	return &models.RestoreProgress{RestoreID: id, Status: models.TaskStatusCompleted}
}

func lifecycleAgent(t testing.TB, options ...ServerOption) *Server {
	t.Helper()
	cfg := testControllerConfig(&config.Config{EnableAPIKeyValidation: true, OrchestratorAPIKey: "fixture-key"})
	return NewServer(cfg, "test", append([]ServerOption{WithTLSConfig(testControllerTLS())}, options...)...)
}

func lifecycleRequest(method, path, body string) *http.Request {
	request := httptest.NewRequest(method, "https://agent"+path, strings.NewReader(body))
	certifyTestController(request)
	request.Header.Set("X-Orchestrator-Key", "fixture-key")
	return request
}

func TestAgentRetiresLegacyHTTPRoutesAndKeepsPolling(t *testing.T) {
	for _, profile := range []struct {
		name     string
		options  []ServerOption
		pollCode int
	}{
		{"online", []ServerOption{WithBackupExecutor(polledBackup{}), WithRestoreExecutor(polledRestore{})}, http.StatusOK},
		{"mixed outage", []ServerOption{WithVMAvailability(func() bool { return false })}, http.StatusServiceUnavailable},
	} {
		t.Run(profile.name, func(t *testing.T) {
			server := lifecycleAgent(t, profile.options...)
			for _, tc := range []struct {
				method, path string
				want         int
			}{
				{http.MethodGet, "/api/vms", http.StatusNotFound},
				{http.MethodGet, "/api/vms/discover", http.StatusNotFound},
				{http.MethodGet, "/api/vms/fixture", http.StatusNotFound},
				{http.MethodPost, "/api/backups/fixture/upload", http.StatusNotFound},
				{http.MethodGet, "/api/backups/fixture/stream", http.StatusNotFound},
				{http.MethodGet, "/api/restores/fixture/stream", http.StatusNotFound},
				{http.MethodGet, "/api/backups/fixture", profile.pollCode},
				{http.MethodGet, "/api/restores/fixture", profile.pollCode},
				{http.MethodGet, "/api/health/detailed", http.StatusOK},
				{http.MethodGet, "/api/health/capacity", http.StatusOK},
				{http.MethodGet, "/api/version", http.StatusOK},
			} {
				response := httptest.NewRecorder()
				server.srv.Handler.ServeHTTP(response, lifecycleRequest(tc.method, tc.path, ""))
				if response.Code != tc.want || response.Header().Get("Deprecation") != "" {
					t.Errorf("%s %s: status %d, want %d: %s", tc.method, tc.path, response.Code, tc.want, response.Body.String())
				}
			}
		})
	}
}
