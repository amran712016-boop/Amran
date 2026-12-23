package app.jihaz.thani;

import android.app.Activity;
import android.content.ContentValues;
import android.content.Context;
import android.content.Intent;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.provider.MediaStore;
import android.view.View;
import android.view.ViewGroup;
import android.view.Window;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebStorage;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Simple mode: one web app at a time, with accounts of its own, over the separate link only.
 * The whole process is tied to that link by TunnelService, and a page is never opened without it.
 */
public final class BoxActivity extends Activity implements View.OnClickListener, DownloadListener {
    private static final int FILE = 1;
    private static BoxActivity top;                  // used on the main thread only

    private WebView web;
    private FrameLayout stage;
    private TextView name, close, again;
    private View film;
    private WebChromeClient.CustomViewCallback filmEnd;
    private ValueCallback<Uri[]> files;
    private boolean lost;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        String url = getIntent().getStringExtra("url");
        if (url == null || !tied(this)) {
            finish();
            return;
        }
        if (top != null) top.leave();
        top = this;
        int dp = getResources().getDisplayMetrics().densityDpi;
        int touch = 48 * dp / 160;
        getWindow().setStatusBarColor(0xff0f3a85);
        close = button("\u2715", "إغلاق");
        again = button("\u21bb", "أعد التحميل");
        name = new TextView(this);
        name.setTextColor(0xffffffff);
        name.setTextSize(15);
        name.setMaxLines(1);
        name.setGravity(17);
        LinearLayout bar = new LinearLayout(this);
        bar.setBackgroundColor(0xff15479e);
        bar.addView(close, new LinearLayout.LayoutParams(touch, touch, 0));
        bar.addView(name, new LinearLayout.LayoutParams(0, touch, 1));
        bar.addView(again, new LinearLayout.LayoutParams(touch, touch, 0));
        web = new WebView(this);
        set(web);
        LinearLayout page = new LinearLayout(this);
        page.setOrientation(1);
        page.addView(bar, new LinearLayout.LayoutParams(-1, touch, 0));
        page.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
        stage = new FrameLayout(this);
        stage.addView(page, new ViewGroup.LayoutParams(-1, -1));
        setContentView(stage);
        label();
        web.loadUrl(url);
    }

    private TextView button(String sign, String says) {
        TextView t = new TextView(this);
        t.setText(sign);
        t.setContentDescription(says);
        t.setTextSize(20);
        t.setTextColor(0xffffffff);
        t.setGravity(17);
        t.setOnClickListener(this);
        return t;
    }

    private void set(WebView w) {
        WebSettings s = w.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setBuiltInZoomControls(true);
        s.setDisplayZoomControls(false);
        s.setUserAgentString(browser(s.getUserAgentString()));
        CookieManager.getInstance().setAcceptThirdPartyCookies(w, true);
        w.setWebViewClient(new Pages(this));
        w.setWebChromeClient(new Extras(this));
        w.setDownloadListener(this);
    }

    /** Sites send phones a full page only when the page is shown in a browser, which this screen is. */
    static String browser(String ua) {
        if (ua == null) return null;
        String s = ua.replace("; wv)", ")");
        int i = s.indexOf(" Version/");
        if (i < 0) return s;
        int j = s.indexOf(' ', i + 1);
        return j < 0 ? s.substring(0, i) : s.substring(0, i) + s.substring(j);
    }

    /** True while every new connection of this process is tied to the separate link. */
    static boolean tied(Context c) {
        ConnectivityManager cm = (ConnectivityManager) c.getSystemService(Context.CONNECTIVITY_SERVICE);
        return TunnelService.net != null && TunnelService.net.equals(cm.getBoundNetworkForProcess());
    }

    private void label() {
        name.setText(lost ? "انقطع الاتصال المستقل" : TunnelService.ip);
    }

    /** The separate link is being closed: take the page down first. Called on the main thread. */
    static void cut() {
        if (top != null) top.leave();
    }

    /** The link was lost or came back. */
    static void news() {
        BoxActivity b = top;
        if (b == null || b.web == null) return;
        boolean gone = TunnelService.state != TunnelService.ON;
        if (b.lost && !gone) b.web.reload();
        b.lost = gone;
        b.label();
    }

    /** Signs out of everything in simple mode, as if the second device were new again. */
    static void clear(Context c) {
        cut();
        CookieManager.getInstance().removeAllCookies(null);
        WebStorage.getInstance().deleteAllData();
        WebView w = new WebView(c);
        w.clearCache(true);
        w.destroy();
    }

    private void leave() {
        if (top == this) top = null;
        if (web != null) {
            WebView w = web;
            web = null;
            w.stopLoading();
            w.destroy();
        }
        finish();
    }

    public void onClick(View v) {
        if (v == close) leave();
        else if (web != null) web.reload();
    }

    @Override
    public void onBackPressed() {
        if (film != null) endFilm();
        else if (web != null && web.canGoBack()) web.goBack();
        else leave();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (web != null) {
            web.onPause();
            CookieManager.getInstance().flush();
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
    }

    @Override
    protected void onDestroy() {
        if (top == this) leave();
        super.onDestroy();
    }

    // ------------------------------------------------------------ attaching a file

    @Override
    protected void onActivityResult(int q, int r, Intent d) {
        super.onActivityResult(q, r, d);
        if (q != FILE || files == null) return;
        ValueCallback<Uri[]> f = files;
        files = null;
        f.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(r, d));
    }

    private boolean choose(ValueCallback<Uri[]> back, WebChromeClient.FileChooserParams p) {
        if (files != null) files.onReceiveValue(null);
        files = back;
        try {
            startActivityForResult(p.createIntent(), FILE);
            return true;
        } catch (Throwable e) {
            files = null;
            return false;
        }
    }

    // ------------------------------------------------------------ full-screen video

    private void film(View v, WebChromeClient.CustomViewCallback end) {
        if (film != null) {
            end.onCustomViewHidden();
            return;
        }
        film = v;
        filmEnd = end;
        v.setBackgroundColor(0xff000000);
        stage.addView(v, new ViewGroup.LayoutParams(-1, -1));
        getWindow().getDecorView().setSystemUiVisibility(0x1706);       // hide the bars until touched
    }

    private void endFilm() {
        if (film == null) return;
        stage.removeView(film);
        film = null;
        getWindow().getDecorView().setSystemUiVisibility(0);
        if (filmEnd != null) filmEnd.onCustomViewHidden();
        filmEnd = null;
    }

    private static final class Extras extends WebChromeClient {
        private final BoxActivity a;

        Extras(BoxActivity a) {
            this.a = a;
        }

        @Override
        public boolean onShowFileChooser(WebView w, ValueCallback<Uri[]> c, WebChromeClient.FileChooserParams p) {
            return a.choose(c, p);
        }

        @Override
        public void onShowCustomView(View v, WebChromeClient.CustomViewCallback c) {
            a.film(v, c);
        }

        @Override
        public void onHideCustomView() {
            a.endFilm();
        }
    }

    private static final class Pages extends WebViewClient {
        private final BoxActivity a;

        Pages(BoxActivity a) {
            this.a = a;
        }

        /** A link to another app would leave through the phone's own address, so it stays closed. */
        @Override
        public boolean shouldOverrideUrlLoading(WebView w, WebResourceRequest r) {
            String s = r.getUrl().getScheme();
            if ("http".equals(s) || "https".equals(s)) return false;
            say(a, "هذا الرابط يفتح تطبيقًا في هاتفك، فلم يُفتح.");
            return true;
        }
    }

    // ------------------------------------------------------------ downloads

    public void onDownloadStart(String url, String agent, String how, String type, long size) {
        if (Build.VERSION.SDK_INT < 29 || !url.startsWith("http")) {
            say(this, "لا يمكن تنزيل هذا الملف من هنا.");
            return;
        }
        say(this, "بدأ التنزيل…");
        new Thread(new Save(getApplicationContext(), url, agent, URLUtil.guessFileName(url, how, type), type), "save").start();
    }

    private static final class Save implements Runnable {
        private final Context c;
        private final String url, agent, name, type;

        Save(Context c, String url, String agent, String name, String type) {
            this.c = c;
            this.url = url;
            this.agent = agent;
            this.name = name;
            this.type = type;
        }

        public void run() {
            try {
                Network n = TunnelService.net;
                if (n == null) throw new IllegalStateException("no separate link");
                HttpURLConnection h = (HttpURLConnection) n.openConnection(new URL(url));
                String cookie = CookieManager.getInstance().getCookie(url);
                if (cookie != null) h.setRequestProperty("Cookie", cookie);
                if (agent != null) h.setRequestProperty("User-Agent", agent);
                InputStream in = h.getInputStream();
                ContentValues v = new ContentValues();
                v.put("_display_name", name);
                if (type != null && type.length() > 0) v.put("mime_type", type);
                Uri u = c.getContentResolver().insert(MediaStore.Downloads.EXTERNAL_CONTENT_URI, v);
                OutputStream out = c.getContentResolver().openOutputStream(u);
                byte[] b = new byte[32768];
                int k;
                while ((k = in.read(b)) > 0) out.write(b, 0, k);
                out.close();
                in.close();
                say(c, "نزل الملف في مجلد التنزيلات: " + name);
            } catch (Throwable e) {
                Crash.note(c, "download " + name, e);
                say(c, "لم يكتمل تنزيل " + name);
            }
        }
    }

    static void say(Context c, String s) {
        new Handler(Looper.getMainLooper()).post(new Said(c.getApplicationContext(), s));
    }

    private static final class Said implements Runnable {
        private final Context c;
        private final String s;

        Said(Context c, String s) {
            this.c = c;
            this.s = s;
        }

        public void run() {
            Toast.makeText(c, s, 1).show();
        }
    }
}
