//go:build libvirt && libvirt_dlopen

package main

/*
#cgo linux LDFLAGS: -ldl
#include <dlfcn.h>
#include <stdlib.h>
#include <string.h>

static char *libvirtLoadError(void) {
	void *handle = dlopen("libvirt.so.0", RTLD_NOW | RTLD_LOCAL);
	if (handle == NULL) {
		return strdup(dlerror());
	}
	dlclose(handle);
	return NULL;
}
*/
import "C"

import (
	"errors"
	"strings"
	"unsafe"
)

func libvirtLibraryError() error {
	message := C.libvirtLoadError()
	if message == nil {
		return nil
	}
	defer C.free(unsafe.Pointer(message))
	detail := C.GoString(message)
	if strings.HasPrefix(detail, "libvirt.so.0: cannot open shared object file: No such file or directory") {
		return errLibvirtNotInstalled
	}
	return errors.New(detail)
}
