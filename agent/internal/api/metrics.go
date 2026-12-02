package api

import (
	"net/http"

	"github.com/prometheus/client_golang/prometheus/promhttp"

	"vnbui/agent/internal/metrics"
)

// MetricsHandler exposes the agent's Prometheus registry.
func MetricsHandler() http.Handler {
	return promhttp.HandlerFor(metrics.Registry, promhttp.HandlerOpts{})
}
