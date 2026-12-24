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

    /**
     * {@code service} keeps the socket to the server out of the tunnel. {@code addresses} and {@code dns} are those of the
     * interface, separated by spaces.
     */
    static native int startWireGuard(VpnService service, int fd, int mtu, String addresses, String dns, String settings);

    /**
     * A way for this app itself through the tunnel to {@code to}, "host:port": the port of this device to connect to, from
     * the port {@code from} and no other. 0 when nothing answers there.
     */
    static native int door(int handle, int from, String to);

    /** "last handshake in unix seconds, bytes sent, bytes received", separated by spaces. */
    static native String stats(int handle);

    static native void stop(int handle);
}
