//go:build libvirt

package main

import (
	lv "libvirt.org/go/libvirt"

	"vnbui/agent/internal/provider"
	"vnbui/agent/internal/provider/libvirt"
)

func init() {
	checkLibvirtLibrary = func() error {
		if err := libvirtLibraryError(); err != nil {
			return err
		}
		_, err := lv.GetVersion()
		return err
	}
	newLibvirtProvider = func(uri string) provider.VMProvider {
		return libvirt.New(uri)
	}
}
