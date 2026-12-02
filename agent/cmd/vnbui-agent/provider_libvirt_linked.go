//go:build libvirt && !libvirt_dlopen

package main

func libvirtLibraryError() error {
	// The system loader already loaded libvirt for this build.
	return nil
}
