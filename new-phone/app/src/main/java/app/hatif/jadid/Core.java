package app.hatif.jadid;

import android.net.VpnService;

/** The network core (core/, in Go): what carries the new phone's traffic. A handle of 0 means it did not start. */
final class Core {
    static {
        System.loadLibrary("core");
    }

    private Core() {}

    /** Carries the traffic of the tun interface {@code fd} over the SIM. It carries nothing until {@link #setSim}. */
    static native int startSim(int fd, int mtu);

    /** The SIM's network ({@code Network.getNetworkHandle()}, 0 for none) and its DNS servers, separated by spaces. */
    static native void setSim(int handle, long network, String dns);

    /** {@code service} keeps the socket to the server out of the tunnel. */
    static native int startWireGuard(VpnService service, int fd, String settings);

    /** "last handshake in unix seconds, bytes sent, bytes received", separated by spaces. */
    static native String stats(int handle);

    static native void stop(int handle);
}
