package api

import (
	"context"
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"
	"time"

	"vnbui/agent/internal/backup"
	"vnbui/agent/internal/config"
	"vnbui/agent/internal/models"
	"vnbui/agent/internal/provider/mock"
	"vnbui/agent/internal/restore"
)

func assertAgentDeprecation(t *testing.T, response http.Header, want bool) {
	t.Helper()
	if want {
		if response.Get("Deprecation") != "@1795824000" || response.Get("Link") != `<https://vestabackup.com/docs/api/guide/#deprecated-operations>; rel="deprecation"; type="text/html"` {
			t.Fatalf("missing or incorrect lifecycle headers: %v", response)
		}
	} else if response.Get("Deprecation") != "" || response.Get("Link") != "" {
		t.Fatalf("unexpected lifecycle headers: %v", response)
	}
}

type polledBackup struct{ backup.ExecutorIface }

func (polledBackup) GetProgress(id string) *models.BackupProgress {
	return &models.BackupProgress{BackupID: id, Status: models.TaskStatusCompleted}
}

type polledRestore struct{ restore.ExecutorIface }

func (polledRestore) GetProgress(id string) *models.RestoreProgress {
	return &models.RestoreProgress{RestoreID: id, Status: models.TaskStatusCompleted}
}

func migrationAgent(t testing.TB, options ...ServerOption) *Server {
	t.Helper()
	cfg := testControllerConfig(&config.Config{EnableAPIKeyValidation: true, OrchestratorAPIKey: "legacy-key"})
	return NewServer(cfg, "test", append([]ServerOption{WithTLSConfig(testControllerTLS())}, options...)...)
}

func legacyRequest(method, path, body string) *http.Request {
	request := httptest.NewRequest(method, "https://agent"+path, strings.NewReader(body))
	certifyTestController(request)
	request.Header.Set("X-Orchestrator-Key", "legacy-key")
	return request
}

func TestAgentLifecycleHeadersFollowMountedRouteAndRefusals(t *testing.T) {
	provider := mock.New()
	provider.Connect()
	server := migrationAgent(t, WithVMProvider(provider), WithBackupExecutor(polledBackup{}), WithRestoreExecutor(polledRestore{}))
	for _, tc := range []struct {
		method, path, body string
		want               int
		deprecated         bool
	}{
		{http.MethodGet, "/api/vms", "", 200, true},
		{http.MethodGet, "/api/vms/discover", "", 200, true},
		{http.MethodGet, "/api/vms/mock-vm-02", "", 200, true},
		{http.MethodGet, "/api/vms/missing", "", 404, true},
		{http.MethodPost, "/api/backups/backup/upload", `{"output_path":"/fixture"}`, 422, true},
		{http.MethodGet, "/api/backups/backup", "", 200, false},
		{http.MethodGet, "/api/restores/restore", "", 200, false},
		{http.MethodGet, "/api/health/detailed", "", 200, false},
		{http.MethodGet, "/api/version", "", 200, false},
		{http.MethodGet, "/api/backups/backup/upload", "", 405, false},
	} {
		t.Run(tc.method+tc.path, func(t *testing.T) {
			response := httptest.NewRecorder()
			server.srv.Handler.ServeHTTP(response, legacyRequest(tc.method, tc.path, tc.body))
			if response.Code != tc.want {
				t.Fatalf("status %d want %d: %s", response.Code, tc.want, response.Body.String())
			}
			assertAgentDeprecation(t, response.Header(), tc.deprecated)
		})
	}
	for _, methodPath := range []struct{ method, path string }{
		{http.MethodGet, "/api/vms"},
		{http.MethodGet, "/api/vms/discover"},
		{http.MethodGet, "/api/vms/mock-vm-02"},
		{http.MethodPost, "/api/backups/backup/upload"},
		{http.MethodGet, "/api/backups/backup/stream"},
		{http.MethodGet, "/api/restores/restore/stream"},
	} {
		request := legacyRequest(methodPath.method, methodPath.path, "")
		request.Header.Del("X-Orchestrator-Key")
		response := httptest.NewRecorder()
		server.srv.Handler.ServeHTTP(response, request)
		if response.Code != 401 || response.Body.String() != "{\"detail\":\"Missing X-Orchestrator-Key header\"}\n" {
			t.Fatalf("auth refusal changed for %s: %d %s", methodPath.path, response.Code, response.Body.String())
		}
		assertAgentDeprecation(t, response.Header(), true)
	}
	request := legacyRequest(http.MethodPost, "/api/backups/backup/upload", `{"output_path":"/fixture"}`)
	request.TLS = nil
	response := httptest.NewRecorder()
	server.srv.Handler.ServeHTTP(response, request)
	if response.Code != http.StatusForbidden || !strings.Contains(response.Body.String(), "verified HTTPS client certificate") {
		t.Fatalf("mTLS refusal changed: %d %s", response.Code, response.Body.String())
	}
	assertAgentDeprecation(t, response.Header(), true)

	for _, unmounted := range []struct {
		options []ServerOption
		want    int
	}{
		{nil, 404},
		{[]ServerOption{WithVMAvailability(func() bool { return false })}, 503},
	} {
		server := migrationAgent(t, unmounted.options...)
		response := httptest.NewRecorder()
		server.srv.Handler.ServeHTTP(response, legacyRequest(http.MethodGet, "/api/vms", ""))
		if response.Code != unmounted.want {
			t.Fatalf("unmounted workload response changed: %d %s", response.Code, response.Body.String())
		}
		assertAgentDeprecation(t, response.Header(), false)
	}
	unavailable := migrationAgent(t, WithVMProvider(provider), WithVMAvailability(func() bool { return false }))
	response = httptest.NewRecorder()
	unavailable.srv.Handler.ServeHTTP(response, legacyRequest(http.MethodGet, "/api/vms", ""))
	if response.Code != 503 {
		t.Fatalf("mounted workload should report temporary unavailability: %d", response.Code)
	}
	assertAgentDeprecation(t, response.Header(), true)
}

// The historical C01 receipt specimen's request is no longer an agent upload
// envelope. Exercise the mounted decoder against the exact checked bytes.
func TestLegacyUploadRefusesHistoricalNativeRequest(t *testing.T) {
	data, err := os.ReadFile("../../../tests/fixtures/storage-contract-v1/libvirt.json")
	if err != nil {
		t.Fatal(err)
	}
	var historical struct{ Request json.RawMessage }
	if err := json.Unmarshal(data, &historical); err != nil || len(historical.Request) == 0 {
		t.Fatalf("cannot load historical receipt fixture: %v", err)
	}
	executor := polledBackup{}
	server := migrationAgent(t, WithBackupExecutor(executor))
	for _, tc := range []struct {
		body, detail string
		status       int
	}{
		{string(historical.Request), "output_path required", 400},
		{`{"output_path":"/closed-stage"}`, "path-only upload is unsupported by this agent", 422},
	} {
		response := httptest.NewRecorder()
		server.srv.Handler.ServeHTTP(response, legacyRequest(http.MethodPost, "/api/backups/backup/upload", tc.body))
		var body map[string]string
		if response.Code != tc.status || json.Unmarshal(response.Body.Bytes(), &body) != nil || len(body) != 1 || body["detail"] != tc.detail {
			t.Fatalf("unexpected legacy upload result: %d %s", response.Code, response.Body.String())
		}
		assertAgentDeprecation(t, response.Header(), true)
	}
	production := migrationAgent(t, WithBackupExecutor(backup.NewExecutor(&config.Config{Provider: "libvirt", Environment: "production"}, nil)))
	response := httptest.NewRecorder()
	production.srv.Handler.ServeHTTP(response, legacyRequest(http.MethodPost, "/api/backups/backup/upload", `{"output_path":"/unsafe"}`))
	want := "{\"detail\":\"native upload requires its durable closed-file admission; path-only retries are unsupported\"}\n"
	if response.Code != 422 || response.Body.String() != want {
		t.Fatalf("native path-only refusal changed: %d %s", response.Code, response.Body.String())
	}
	assertAgentDeprecation(t, response.Header(), true)
}

type lifecycleRecorder struct {
	*httptest.ResponseRecorder
	flushes int
	onFlush func()
}

func (r *lifecycleRecorder) Flush() {
	r.ResponseRecorder.Flush()
	r.flushes++
	if r.onFlush != nil {
		r.onFlush()
	}
}

func TestLegacyStreamsRetainMountedTransport(t *testing.T) {
	server := migrationAgent(t, WithBackupExecutor(polledBackup{}), WithRestoreExecutor(polledRestore{}))
	for _, path := range []string{"/api/backups/backup/stream", "/api/restores/restore/stream"} {
		t.Run(path, func(t *testing.T) {
			t.Parallel()
			ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			request := legacyRequest(http.MethodGet, path, "").WithContext(ctx)
			response := &lifecycleRecorder{ResponseRecorder: httptest.NewRecorder()}
			server.srv.Handler.ServeHTTP(response, request)
			assertAgentDeprecation(t, response.Header(), true)
			if response.Code != 200 || response.Header().Get("Content-Type") != "text/event-stream" || response.flushes != 2 || !strings.Contains(response.Body.String(), `"status":"completed"`) {
				t.Fatalf("mounted terminal SSE response failed: status=%d flushes=%d body=%s", response.Code, response.flushes, response.Body.String())
			}

			ctx, cancel = context.WithTimeout(context.Background(), 5*time.Second)
			defer cancel()
			request = legacyRequest(http.MethodGet, path, "").WithContext(ctx)
			response = &lifecycleRecorder{ResponseRecorder: httptest.NewRecorder(), onFlush: cancel}
			server.srv.Handler.ServeHTTP(response, request)
			if response.Code != 200 || response.flushes != 1 || response.Body.Len() != 0 || ctx.Err() != context.Canceled {
				t.Fatalf("mounted SSE cancellation failed: status=%d flushes=%d body=%s", response.Code, response.flushes, response.Body.String())
			}
			assertAgentDeprecation(t, response.Header(), true)

			plain := httptest.NewRecorder()
			server.srv.Handler.ServeHTTP(struct{ http.ResponseWriter }{plain}, legacyRequest(http.MethodGet, path, ""))
			if plain.Code != 500 || plain.Body.String() != "streaming not supported\n" {
				t.Fatalf("nonstreaming refusal changed: %d %s", plain.Code, plain.Body.String())
			}
			assertAgentDeprecation(t, plain.Header(), true)
		})
	}
}
