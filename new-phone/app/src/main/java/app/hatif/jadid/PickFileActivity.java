package app.hatif.jadid;

import android.content.ActivityNotFoundException;
import android.content.ClipData;
import android.content.ComponentName;
import android.content.Intent;
import android.database.Cursor;
import android.net.Uri;
import android.os.Bundle;
import android.provider.OpenableColumns;
import android.view.View;
import android.widget.EditText;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;

/** In the main phone, where the user's downloads are: a file for the new phone, an app (APK) or a WireGuard server. */
public final class PickFileActivity extends Screen {
    private static final int FILE = 1, MAX = 64 << 10;
    private boolean apk;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        apk = Bridge.PICK_APK.equals(getIntent().getAction());
        setContentView(R.layout.pick_file);
        if (apk) {
            findViewById(R.id.page).setVisibility(View.INVISIBLE);          // Android's own list is all there is to see
            if (b == null) pick();
            return;
        }
        tap(R.id.back, this::finish);
        tap(R.id.file, this::pick);
        tap(R.id.add, () -> server("", this.<EditText>findViewById(R.id.paste).getText().toString()));
    }

    private void pick() {
        Intent i = new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(apk ? "application/vnd.android.package-archive" : "*/*");
        try {
            startActivityForResult(i, FILE);
        } catch (ActivityNotFoundException e) {
            App.note("pick a file", e);
            say(R.string.file_unreadable);
            if (apk) finish();
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        Uri file = data == null ? null : data.getData();
        if (request != FILE || result != RESULT_OK || file == null) {
            if (apk) finish();
            return;
        }
        if (apk) {
            Intent i = new Intent(Bridge.INSTALL).putExtra("label", name(file)).addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            i.setClipData(ClipData.newRawUri("", file));
            deliver(i, InstallActivity.class);
            return;
        }
        App.io.execute(() -> {
            String text = null;
            try (InputStream in = getContentResolver().openInputStream(file)) {
                ByteArrayOutputStream out = new ByteArrayOutputStream();
                byte[] b = new byte[4096];
                for (int n; in != null && (n = in.read(b)) > 0 && out.size() < MAX; ) out.write(b, 0, n);
                text = out.toString(StandardCharsets.UTF_8.name());
            } catch (IOException | RuntimeException e) {
                App.note("read a file", e);
            }
            String s = text, name = name(file);
            App.ui.post(() -> {
                if (s == null) problem(getString(R.string.file_unreadable));
                else server(name, s);
            });
        });
    }

    private void server(String name, String text) {
        try {
            WgConfig.parse(text);                                // said here, beside the file, if it is not right
        } catch (WgConfig.Bad e) {
            problem(e.getMessage());
            return;
        }
        deliver(new Intent(Bridge.SERVER).putExtra("name", name).putExtra("text", text), AddressActivity.class);
    }

    private void problem(String s) {
        text(R.id.problem, s);
        show(R.id.problem, true);
    }

    private void deliver(Intent i, Class<?> to) {
        // In a phone that this app does not own there is no bridge, and both screens are in the same phone.
        if (Phone.inside(this)) startActivity(i.setComponent(new ComponentName(this, to)));
        else if (!Bridge.send(this, i)) {
            say(R.string.new_phone_away);
            return;
        }
        finish();
    }

    private String name(Uri file) {
        try (Cursor c = getContentResolver().query(file, new String[]{OpenableColumns.DISPLAY_NAME}, null, null, null)) {
            if (c != null && c.moveToFirst() && c.getString(0) != null) return c.getString(0);
        } catch (RuntimeException e) {
            App.note("name of a file", e);
        }
        return "";
    }
}
