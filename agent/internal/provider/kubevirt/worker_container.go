//go:build kubevirt

package kubevirt

import (
	"maps"
	"reflect"
)

// MatchesWorkerContainer verifies the full planned container. Kubernetes may
// supply these defaults, and an already running worker may use its old path.
func MatchesWorkerContainer(actual, planned map[string]interface{}, legacyCommand string) bool {
	normalized := maps.Clone(actual)
	for key, value := range map[string]string{
		"terminationMessagePath":   "/dev/termination-log",
		"terminationMessagePolicy": "File",
		"imagePullPolicy":          "IfNotPresent", // Scratch probe images are digest-pinned.
	} {
		if _, specified := planned[key]; !specified && normalized[key] == value {
			delete(normalized, key)
		}
	}
	if legacyCommand != "" {
		command, _ := actual["command"].([]interface{})
		expected, _ := planned["command"].([]interface{})
		if len(command) > 0 && len(expected) > 0 && command[0] == legacyCommand {
			normalized["command"] = append([]interface{}{expected[0]}, command[1:]...)
		}
	}
	return reflect.DeepEqual(normalized, planned)
}
