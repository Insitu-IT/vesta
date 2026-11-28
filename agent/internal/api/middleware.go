package api

import (
	"crypto/subtle"
	"fmt"
	"log/slog"
	"net"
	"net/http"
	"strconv"
	"strings"
	"time"

	"github.com/go-chi/chi/v5"

	"vnbui/agent/internal/metrics"
)

const legacyDeprecation = "@1795824000"
const legacyDeprecationLink = `<https://vestabackup.com/docs/api/guide/#deprecated-operations>; rel="deprecation"; type="text/html"`

func legacyOperationHeaders(routes chi.Routes) func(http.Handler) http.Handler {
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			// Chi has already stripped the /api mount prefix. Use a separate
			// route context so this lookup never changes authorization or routing.
			path := chi.RouteContext(r.Context()).RoutePath
			if routes.Match(chi.NewRouteContext(), r.Method, path) {
				w.Header().Set("Deprecation", legacyDeprecation)
				w.Header().Add("Link", legacyDeprecationLink)
			}
			next.ServeHTTP(w, r)
		})
	}
}

// OrchestratorKeyAuth validates the X-Orchestrator-Key header.
func OrchestratorKeyAuth(key string) func(http.Handler) http.Handler {
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if key == "" {
				next.ServeHTTP(w, r)
				return
			}

			provided := r.Header.Get("X-Orchestrator-Key")
			if provided == "" {
				metrics.AuthAttemptsTotal.WithLabelValues("api_key", "missing").Inc()
				http.Error(w, `{"detail":"Missing X-Orchestrator-Key header"}`, http.StatusUnauthorized)
				return
			}
			if len(r.Header.Values("X-Orchestrator-Key")) != 1 ||
				subtle.ConstantTimeCompare([]byte(provided), []byte(key)) != 1 {
				metrics.AuthAttemptsTotal.WithLabelValues("api_key", "invalid").Inc()
				http.Error(w, `{"detail":"Invalid orchestrator key"}`, http.StatusForbidden)
				return
			}

			metrics.AuthAttemptsTotal.WithLabelValues("api_key", "success").Inc()
			next.ServeHTTP(w, r)
		})
	}
}

// IPWhitelist restricts access to specific IPs.
func IPWhitelist(allowed []string) func(http.Handler) http.Handler {
	return func(next http.Handler) http.Handler {
		return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			if len(allowed) == 0 {
				next.ServeHTTP(w, r)
				return
			}

			ip, _, err := net.SplitHostPort(r.RemoteAddr)
			if err != nil {
				ip = r.RemoteAddr
			}

			for _, a := range allowed {
				if ip == strings.TrimSpace(a) {
					next.ServeHTTP(w, r)
					return
				}
			}

			http.Error(w, fmt.Sprintf(`{"detail":"IP %s not in whitelist"}`, ip), http.StatusForbidden)
		})
	}
}

// RequestLogger logs requests with timing.
func RequestLogger(next http.Handler) http.Handler {
	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		start := time.Now()

		// Wrap ResponseWriter to capture status code
		sw := &statusWriter{ResponseWriter: w, status: http.StatusOK}
		var out http.ResponseWriter = sw
		if flusher, ok := w.(http.Flusher); ok {
			out = &statusFlusher{statusWriter: sw, Flusher: flusher}
		}
		next.ServeHTTP(out, r)

		duration := time.Since(start)

		// Skip /health and /metrics from verbose logging
		if r.URL.Path != "/health" && r.URL.Path != "/metrics" {
			slog.Info("request",
				"method", r.Method,
				"path", r.URL.Path,
				"status", sw.status,
				"duration_ms", duration.Milliseconds(),
				"remote", r.RemoteAddr,
			)
		}

		// Record metrics
		metrics.HTTPRequestsTotal.WithLabelValues(
			r.Method,
			r.URL.Path,
			strconv.Itoa(sw.status),
		).Inc()
	})
}

type statusWriter struct {
	http.ResponseWriter
	status int
}

func (w *statusWriter) WriteHeader(code int) {
	w.status = code
	w.ResponseWriter.WriteHeader(code)
}

// Retain streaming only when the underlying transport supports flushing.
type statusFlusher struct {
	*statusWriter
	http.Flusher
}
