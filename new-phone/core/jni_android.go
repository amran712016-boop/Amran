package main

/*
#cgo LDFLAGS: -llog -landroid
#include <errno.h>
#include <jni.h>
#include <stdlib.h>
#include <android/log.h>
#include <android/multinetwork.h>

static const char *chars(JNIEnv *env, jstring s) { return (*env)->GetStringUTFChars(env, s, NULL); }
static void release(JNIEnv *env, jstring s, const char *c) { (*env)->ReleaseStringUTFChars(env, s, c); }
static jstring text(JNIEnv *env, const char *c) { return (*env)->NewStringUTF(env, c); }
static void put(const char *c) { __android_log_write(ANDROID_LOG_INFO, "NewPhoneCore", c); }
static void protect(JNIEnv *env, jobject service, jint fd) {
    jclass c = (*env)->GetObjectClass(env, service);
    jmethodID m = (*env)->GetMethodID(env, c, "protect", "(I)Z");
    if (m != NULL && !(*env)->CallBooleanMethod(env, service, m, fd)) put("the socket could not be protected");
    if ((*env)->ExceptionCheck(env)) (*env)->ExceptionClear(env);
    (*env)->DeleteLocalRef(env, c);
}
static int tie(net_handle_t network, int fd) { return android_setsocknetwork(network, fd) == 0 ? 0 : errno; }
*/
import "C"

import (
	"fmt"
	"sync"
	"syscall"
	"unsafe"

	"golang.zx2c4.com/wireguard/conn"
)

func main() {}

var _ sockets = (*conn.StdNetBind)(nil)

func logf(format string, args ...any) {
	c := C.CString(fmt.Sprintf(format, args...))
	C.put(c)
	C.free(unsafe.Pointer(c))
}

var (
	lock    sync.Mutex
	tunnels = map[C.jint]tunnel{}
	last    C.jint
)

func keep(t tunnel) C.jint {
	lock.Lock()
	defer lock.Unlock()
	last++
	tunnels[last] = t
	return last
}

func find(h C.jint) tunnel {
	lock.Lock()
	defer lock.Unlock()
	return tunnels[h]
}

func text(env *C.JNIEnv, s C.jstring) string {
	c := C.chars(env, s)
	defer C.release(env, s, c)
	return C.GoString(c)
}

// The descriptor passed to a start function belongs to this library from then on, also when the start fails.

//export Java_app_hatif_jadid_Core_startSim
func Java_app_hatif_jadid_Core_startSim(env *C.JNIEnv, _ C.jclass, fd, mtu C.jint) C.jint {
	m, err := startSim(int(fd), int(mtu), func(network uint64, fd int) error {
		if e := C.tie(C.net_handle_t(network), C.int(fd)); e != 0 {
			return syscall.Errno(e)
		}
		return nil
	})
	if err != nil {
		logf("sim: %v", err)
		return 0
	}
	return keep(m)
}

// setSim names the SIM's network and its DNS servers (addresses with spaces between them). Network 0 is "none".

//export Java_app_hatif_jadid_Core_setSim
func Java_app_hatif_jadid_Core_setSim(env *C.JNIEnv, _ C.jclass, h C.jint, network C.jlong, dns C.jstring) {
	m, ok := find(h).(*sim)
	if !ok {
		return
	}
	m.setUplink(uint64(network), servers(text(env, dns)))
}

// service is the VpnService, which can keep a socket out of the tunnel. addresses and dns have spaces between them.

//export Java_app_hatif_jadid_Core_startWireGuard
func Java_app_hatif_jadid_Core_startWireGuard(env *C.JNIEnv, _ C.jclass, service C.jobject, fd, mtu C.jint, addresses, dns, settings C.jstring) C.jint {
	w, err := startWireGuard(int(fd), int(mtu), text(env, addresses), text(env, dns), text(env, settings),
		func(socket int) { C.protect(env, service, C.jint(socket)) })
	if err != nil {
		logf("wireguard: %v", err)
		return 0
	}
	return keep(w)
}

//export Java_app_hatif_jadid_Core_stats
func Java_app_hatif_jadid_Core_stats(env *C.JNIEnv, _ C.jclass, h C.jint) C.jstring {
	s := "0 0 0"
	if t := find(h); t != nil {
		s = t.stats()
	}
	c := C.CString(s)
	defer C.free(unsafe.Pointer(c))
	return C.text(env, c)
}

// door gives the port of this device through which a connection from its port `from` reaches `to` inside the tunnel, or 0.

//export Java_app_hatif_jadid_Core_door
func Java_app_hatif_jadid_Core_door(env *C.JNIEnv, _ C.jclass, h, from C.jint, to C.jstring) C.jint {
	t := find(h)
	if t == nil {
		return 0
	}
	port, err := door(t, int(from), text(env, to))
	if err != nil {
		return 0
	}
	return C.jint(port)
}

//export Java_app_hatif_jadid_Core_stop
func Java_app_hatif_jadid_Core_stop(env *C.JNIEnv, _ C.jclass, h C.jint) {
	t := find(h)
	if t == nil {
		return
	}
	lock.Lock()
	delete(tunnels, h)
	lock.Unlock()
	t.close()
}
