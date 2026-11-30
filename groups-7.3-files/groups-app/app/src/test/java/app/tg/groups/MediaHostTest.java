package app.tg.groups;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;
import static org.robolectric.Shadows.shadowOf;

import android.net.Uri;
import android.os.Looper;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import org.junit.After;
import org.junit.Before;
import org.junit.Test;
import org.junit.runner.RunWith;
import org.robolectric.Robolectric;
import org.robolectric.RobolectricTestRunner;
import org.robolectric.android.controller.ActivityController;
import org.robolectric.annotation.Config;

import java.util.HashMap;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;

/** A browser the script asked for, with the app's own «no images or videos» (setBlockMedia): the WebView's requests
 * are stopped or let through by the app itself, with no call into Python (no router set at all here). */
@RunWith(RobolectricTestRunner.class)
@Config(sdk = 35, qualifiers = "ar-w411dp-h891dp-xxhdpi")
public class MediaHostTest {
    ActivityController<MainActivity> controller;
    ExecutorService script;

    @Before
    public void start() {
        script = Executors.newSingleThreadExecutor();
        controller = Robolectric.buildActivity(MainActivity.class).setup().visible();
    }

    @After
    public void stop() {
        script.shutdownNow();
        controller.pause().stop().destroy();
    }

    /** A call from the script's side: made on another thread, while this one runs the page's own thread. */
    <T> T fromScript(Callable<T> call) throws Exception {
        Future<T> answer = script.submit(call);
        long end = System.currentTimeMillis() + 20_000;
        while (!answer.isDone() && System.currentTimeMillis() < end) {
            shadowOf(Looper.getMainLooper()).idle();
            Thread.sleep(5);
        }
        return answer.get();
    }

    /** A request as the WebView hands it over: its address, whether it is the page itself, its headers. */
    private static WebResourceRequest request(String url, boolean mainFrame, String... headers) {
        Map<String, String> map = new HashMap<>();
        for (int i = 0; i + 1 < headers.length; i += 2) {
            map.put(headers[i], headers[i + 1]);
        }
        return new WebResourceRequest() {
            @Override public Uri getUrl() { return Uri.parse(url); }
            @Override public boolean isForMainFrame() { return mainFrame; }
            @Override public boolean isRedirect() { return false; }
            @Override public boolean hasGesture() { return false; }
            @Override public String getMethod() { return "GET"; }
            @Override public Map<String, String> getRequestHeaders() { return map; }
        };
    }

    @Test
    public void imagesAndVideosAreStoppedByTheAppItself() throws Exception {
        int id = fromScript(() -> BrowserHost.open("0a1b2c3d4e5f6a7b8c9d0e1f", 1800));
        assertTrue("opened: " + BrowserHost.lastError(), id > 0);
        WebView view = BrowserHost.browsers.get(id).view;
        WebViewClient client = shadowOf(view).getWebViewClient();
        assertNotNull(client);
        String image = "https://pbs.twimg.com/media/a.jpg?name=small";

        // Nothing asked yet: everything goes through (no router, no blocking).
        assertNull(client.shouldInterceptRequest(view, request(image, false, "Accept", "image/webp,*/*")));

        // The script asks the app to stop images and videos: they are answered «blocked» here, the rest goes on.
        fromScript(() -> { BrowserHost.setBlockMedia(id, true); return true; });
        WebResourceResponse stopped = client.shouldInterceptRequest(view, request(image, false, "Accept", "image/webp,*/*"));
        assertNotNull(stopped);
        assertEquals(403, stopped.getStatusCode());
        assertNotNull(client.shouldInterceptRequest(view, request("https://video.twimg.com/amplify_video/1/vid/a.mp4", false, "Accept", "*/*")));
        assertNotNull(client.shouldInterceptRequest(view, request("https://example.com/clip.mp4", false, "Range", "bytes=0-")));
        assertNull(client.shouldInterceptRequest(view, request("https://abs.twimg.com/responsive-web/client-web/main.js", false, "Accept", "*/*")));
        assertNull(client.shouldInterceptRequest(view, request("https://x.com/i/api/graphql/abc/FavoriteTweet", false, "Accept", "*/*")));
        assertNull(client.shouldInterceptRequest(view, request("https://x.com/home", true, "Accept", "text/html")));

        // Let through again (the manual sign-in shows pictures): images load.
        fromScript(() -> { BrowserHost.setBlockMedia(id, false); return true; });
        assertNull(client.shouldInterceptRequest(view, request(image, false, "Accept", "image/webp,*/*")));

        // A browser closed: its requests are not stopped any more (nothing left to ask).
        fromScript(() -> { BrowserHost.setBlockMedia(id, true); return true; });
        fromScript(() -> { BrowserHost.close(id); return true; });
        assertNull(client.shouldInterceptRequest(view, request(image, false, "Accept", "image/webp,*/*")));
    }
}
