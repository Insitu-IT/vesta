//go:build kubevirt

package api

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"vnbui/agent/internal/backup/kubevirt"
)

func TestLegacyKubeVirtUploadRetainsStreamThroughAcknowledgement(t *testing.T) {
	server := migrationAgent(t, WithBackupExecutor(&kubevirt.Executor{}))
	response := httptest.NewRecorder()
	server.srv.Handler.ServeHTTP(response, legacyRequest(http.MethodPost, "/api/backups/backup/upload", `{"output_path":"/ignored"}`))
	want := "{\"detail\":\"this agent uses stream-through; upload is part of backup\",\"status\":\"already_uploaded\"}\n"
	if response.Code != http.StatusOK || response.Body.String() != want {
		t.Fatalf("stream-through acknowledgement changed: %d %s", response.Code, response.Body.String())
	}
	assertAgentDeprecation(t, response.Header(), true)
}
