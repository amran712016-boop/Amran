package app.tg.groups;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

import java.util.HashMap;
import java.util.Map;

import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.annotation.Config;

/** The app's own «no images or videos» (BrowserHost.isMedia), as the script's routes had it: what it stops and what
 * it lets through. (Robolectric: BrowserHost needs Android's classes to load.) */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 35)
public class MediaTest {
    private static Map<String, String> headers(String... pairs) {
        Map<String, String> map = new HashMap<>();
        for (int i = 0; i + 1 < pairs.length; i += 2) {
            map.put(pairs[i], pairs[i + 1]);
        }
        return map;
    }

    @Test
    public void imagesAndVideosAreStopped() {
        assertTrue(BrowserHost.isMedia("https://pbs.twimg.com/media/abc.jpg?name=small", headers("Accept", "image/avif,image/webp,*/*"), false));
        assertTrue(BrowserHost.isMedia("https://abs.twimg.com/emoji/v2/svg/1f44d.svg", headers("accept", "image/svg+xml"), false));
        assertTrue(BrowserHost.isMedia("https://video.twimg.com/ext_tw_video/1/pu/vid/avc1/720x1280/a.mp4", headers("Accept", "*/*"), false));
        assertTrue(BrowserHost.isMedia("https://video.twimg.com/ext_tw_video/1/pu/pl/a.m3u8", null, false));
        assertTrue(BrowserHost.isMedia("https://example.com/clip.mp4", headers("Range", "bytes=0-"), false));
    }

    @Test
    public void theRestGoesThrough() {
        assertFalse(BrowserHost.isMedia("https://x.com/home", headers("Accept", "text/html"), true));
        assertFalse(BrowserHost.isMedia("https://pbs.twimg.com/media/abc.jpg", headers("Accept", "image/webp"), true));
        assertFalse(BrowserHost.isMedia("https://abs.twimg.com/responsive-web/client-web/main.js", headers("Accept", "*/*"), false));
        assertFalse(BrowserHost.isMedia("https://x.com/i/api/graphql/abc/FavoriteTweet", headers("Accept", "*/*", "Content-Type", "application/json"), false));
        assertFalse(BrowserHost.isMedia("https://abs.twimg.com/responsive-web/client-web/chirp.woff2", headers("Accept", "*/*"), false));
        assertFalse(BrowserHost.isMedia("https://abs.twimg.com/responsive-web/client-web/main.css", headers("Accept", "text/css,*/*;q=0.1"), false));
        assertFalse(BrowserHost.isMedia("https://x.com/", null, false));
    }
}
