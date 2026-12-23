package app.jihaz.thani;

import android.app.Activity;
import android.app.admin.DevicePolicyManager;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.pm.CrossProfileApps;
import android.content.res.Configuration;
import android.net.VpnService;
import android.os.Bundle;
import android.os.UserHandle;
import android.view.View;
import android.view.Window;
import android.webkit.ValueCallback;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

/** The one screen of the app. Its content is assets/index.html; this class connects it to Android. */
public final class MainActivity extends Activity {
    static final int CREATE = 1, ENTER = 2, LINK = 3, UNLINK = 4, WIPE = 5, PLACE = 6, SHOW = 7, APPS = 8, PAGE = 9, CLEAR = 10;
    private static final int ASK_SPACE = 1, ASK_VPN = 2, ASK_PLACE = 3;
    private static volatile MainActivity top;

    private WebView web;
    private boolean ready;
    private String next;

    @Override
    protected void onCreate(Bundle b) {
        Crash.install(getApplicationContext());
        boolean dark = dark(this);
        int t = getResources().getIdentifier(dark ? "Theme.Material.NoActionBar" : "Theme.Material.Light.NoActionBar", "style", "android");
        if (t != 0) setTheme(t);
        super.onCreate(b);
        requestWindowFeature(Window.FEATURE_NO_TITLE);
        int back = dark ? 0xff0f1622 : 0xffe9edf2;
        Window w = getWindow();
        w.setStatusBarColor(back);
        w.setNavigationBarColor(back);
        if (!dark) w.getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR | View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR);
        if (Space.owner(this) && !Space.prefs(this).getBoolean("ready", false)) new Thread(new Setup(getApplicationContext()), "setup").start();
        web = new WebView(this);
        web.setBackgroundColor(back);
        web.setOverScrollMode(2);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setTextZoom(100);
        web.addJavascriptInterface(new Bridge(this), "Native");
        web.setWebViewClient(new Page(this));
        web.loadUrl("file:///android_asset/index.html");
        setContentView(web);
        top = this;
    }

    static boolean dark(Context c) {
        return (c.getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
    }

    @Override
    protected void onResume() {
        super.onResume();
        top = this;
        js("refresh()");
    }

    @Override
    protected void onNewIntent(Intent i) {
        super.onNewIntent(i);
        setIntent(i);
    }

    @Override
    protected void onDestroy() {
        if (top == this) top = null;
        if (web != null) web.destroy();
        web = null;
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        if (web == null || !ready) finish();
        else web.evaluateJavascript("back()", new Back(this));
    }

    @Override
    protected void onActivityResult(int q, int r, Intent d) {
        super.onActivityResult(q, r, d);
        if (q == ASK_SPACE) js("made(" + (r == RESULT_OK) + ")");
        else if (q == ASK_VPN) {
            if (r == RESULT_OK) go(next);
            else js("say('vpn')");
        }
    }

    @Override
    public void onRequestPermissionsResult(int q, String[] p, int[] g) {
        if (q == ASK_PLACE) js("placed(" + (g.length > 0 && g[0] == 0) + ")");
    }

    /** Runs a line of script in the page, once the page is there. */
    void js(String s) {
        if (web != null && ready) web.evaluateJavascript(s, null);
    }

    /** Asks the screen, if it is open, to redraw itself. */
    static void poke() {
        call("refresh()");
    }

    static void call(String s) {
        MainActivity a = top;
        if (a != null) a.runOnUiThread(new Act(a, 0, s));
    }

    void act(int what, String arg) {
        try {
            if (what == 0) js(arg);
            else if (what == CREATE) create();
            else if (what == ENTER) enter();
            else if (what == LINK) link(null);
            else if (what == APPS) link(TunnelService.APPS);
            else if (what == PAGE) startActivity(new Intent(this, BoxActivity.class).putExtra("url", arg));
            else if (what == CLEAR) BoxActivity.clear(this);
            else if (what == UNLINK) {
                Intent i = new Intent(this, TunnelService.class);
                i.setAction(TunnelService.STOP);
                startService(i);
            } else if (what == WIPE) Space.dpm(this).wipeData(0);
            else if (what == PLACE) requestPermissions(new String[]{"android.permission.ACCESS_FINE_LOCATION",
                    "android.permission.ACCESS_COARSE_LOCATION"}, ASK_PLACE);
            else if (what == SHOW) startActivity(new Intent(arg));
        } catch (Throwable e) {
            Crash.note(this, "action " + what + " " + arg, e);
            js("say('error')");
        }
    }

    private void create() {
        Intent i = new Intent(DevicePolicyManager.ACTION_PROVISION_MANAGED_PROFILE);
        i.putExtra(DevicePolicyManager.EXTRA_PROVISIONING_DEVICE_ADMIN_COMPONENT_NAME, Space.admin(this));
        i.putExtra(DevicePolicyManager.EXTRA_PROVISIONING_SKIP_ENCRYPTION, true);
        i.putExtra("android.app.extra.PROVISIONING_ALLOW_OFFLINE", true);   // newer Android: may finish without internet
        startActivityForResult(i, ASK_SPACE);
    }

    private void enter() {
        UserHandle u = Space.other(this);
        if (u == null) {
            js("refresh()");
            return;
        }
        CrossProfileApps x = (CrossProfileApps) getSystemService(Context.CROSS_PROFILE_APPS_SERVICE);
        x.startMainActivity(new ComponentName(this, MainActivity.class), u);
    }

    private void link(String action) {
        next = action;
        Intent ask = TunnelService.needed(this) ? VpnService.prepare(this) : null;
        if (ask != null) startActivityForResult(ask, ASK_VPN);
        else go(action);
    }

    private void go(String action) {
        Intent i = new Intent(this, TunnelService.class);
        i.setAction(action);
        startForegroundService(i);
    }

    static final class Act implements Runnable {
        private final MainActivity a;
        private final int what;
        private final String arg;

        Act(MainActivity a, int what, String arg) {
            this.a = a;
            this.what = what;
            this.arg = arg;
        }

        public void run() {
            a.act(what, arg);
        }
    }

    private static final class Setup implements Runnable {
        private final Context c;

        Setup(Context c) {
            this.c = c;
        }

        public void run() {
            Space.finish(c);
            poke();
        }
    }

    private static final class Page extends WebViewClient {
        private final MainActivity a;

        Page(MainActivity a) {
            this.a = a;
        }

        @Override
        public void onPageFinished(WebView w, String u) {
            a.ready = true;
            a.js("refresh()");
        }
    }

    private static final class Back implements ValueCallback<String> {
        private final MainActivity a;

        Back(MainActivity a) {
            this.a = a;
        }

        public void onReceiveValue(String v) {
            if (!"true".equals(v)) a.finish();
        }
    }
}
