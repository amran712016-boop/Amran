package app.hatif.jadid;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNull;

import org.junit.Test;

public class LookupTest {
    @Test
    public void readsBothKindsOfAnswer() {
        Lookup.Answer a = Lookup.read("fl=1f2\nh=1.1.1.1\nip=192.0.2.44\nts=1.2\nloc=NL\nwarp=off\n");
        assertEquals("192.0.2.44", a.ip());
        assertEquals("هولندا", a.countryName());
        assertEquals("198.51.100.7", Lookup.read("198.51.100.7\n").ip());
        assertEquals("2001:db8::1", Lookup.read("ip=2001:db8::1\nloc=XX1").ip());
    }

    @Test
    public void aLoginPageIsNotAnAnswer() {
        assertNull(Lookup.read("<html><body>login to 10.0.0.1:80/ip=x</body></html>"));
        assertNull(Lookup.read(""));
    }

    @Test
    public void namesServersAfterTheirFiles() {
        assertEquals("Paris 1", Servers.name("Download/Paris 1.conf"));
        assertEquals("nl-free", Servers.name("nl-free.CONF"));
        assertEquals("etc", Servers.name("../../..etc"));
        assertEquals("", Servers.name(null));
    }
}
