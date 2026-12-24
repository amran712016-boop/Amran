package app.hatif.jadid;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;
import static org.junit.Assert.fail;

import java.util.List;
import org.junit.Test;

public class WgConfigTest {
    static final String KEY = "AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8=";
    static final String HEX = "000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f";
    static final String GOOD = "\uFEFF# from a provider\r\n[Interface]\r\nPrivateKey = " + KEY
            + "\r\nAddress = 10.2.0.2/32, fd00::2/128\r\nDNS = 10.2.0.1, lan.example\r\n\r\n[Peer]\r\nPublicKey=" + KEY
            + "\r\nAllowedIPs = 0.0.0.0/0, ::/0\r\nEndpoint = vpn.example.net:51820 # Paris\r\n";

    @Test
    public void readsAProvidersFile() throws Exception {
        WgConfig c = WgConfig.parse(GOOD);
        assertEquals(List.of("10.2.0.2/32", "fd00::2/128"), c.addresses);
        assertEquals(List.of("10.2.0.1"), c.dns);
        assertTrue(c.six());
        assertEquals("vpn.example.net", c.peers.get(0).host);
        assertEquals("private_key=" + HEX + "\nreplace_peers=true\npublic_key=" + HEX
                + "\nendpoint=192.0.2.9:51820\npersistent_keepalive_interval=25\nallowed_ip=0.0.0.0/0\nallowed_ip=::/0\n",
                c.settings("192.0.2.9"));
        assertTrue(c.settings("2001:db8::1").contains("endpoint=[2001:db8::1]:51820\n"));
    }

    @Test
    public void readsWhatIsLeftOut() throws Exception {
        WgConfig c = WgConfig.parse(GOOD.replace("DNS = 10.2.0.1, lan.example", "MTU = 1280")
                .replace("10.2.0.2/32, fd00::2/128", "10.2.0.2").replace("0.0.0.0/0, ::/0", "0.0.0.0/1, 128.0.0.0/1")
                .replace("vpn.example.net:51820", "[2001:db8::5]:443\r\nPersistentKeepalive = 15"));
        assertEquals(List.of("10.2.0.2/32"), c.addresses);
        assertEquals(List.of("1.1.1.1", "9.9.9.9"), c.dns);      // never the modem's own
        assertEquals(1280, c.mtu);
        assertFalse(c.six());
        assertEquals("2001:db8::5", c.peers.get(0).host);
        assertEquals(443, c.peers.get(0).port);
        assertTrue(c.settings("2001:db8::5").contains("persistent_keepalive_interval=15\n"));
    }

    @Test
    public void saysWhatIsWrong() {
        bad("", "PrivateKey");
        bad("hello", "WireGuard");
        bad("{\"a\": 1}", "WireGuard");
        bad(GOOD.replaceFirst(KEY, "abc"), "PrivateKey");
        bad(GOOD.replace("Endpoint = vpn.example.net:51820", ""), "Endpoint");
        bad(GOOD.replace(":51820", ":99999"), "Endpoint");
        bad(GOOD.replace("Address = 10.2.0.2/32, fd00::2/128", ""), "Address");
        bad(GOOD.replace("10.2.0.2/32", "10.2.0.999/32"), "10.2.0.999");
        bad(GOOD.replace("0.0.0.0/0, ::/0", "10.0.0.0/8"), "0.0.0.0/0");
        bad(GOOD.replace("[Peer]", "[Something]"), "WireGuard");
        bad(GOOD.replace("DNS =", "Jc = 4\r\nDNS ="), "AmneziaWG");
        bad(GOOD.substring(0, GOOD.indexOf("[Peer]")), "Peer");
    }

    private static void bad(String text, String about) {
        try {
            WgConfig.parse(text);
        } catch (WgConfig.Bad e) {
            assertTrue(e.getMessage(), e.getMessage().contains(about));
            return;
        }
        fail("accepted a file that should be refused for " + about);
    }
}
