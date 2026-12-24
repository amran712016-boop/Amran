package app.hatif.probe;

import android.content.ContentProvider;
import android.content.ContentValues;
import android.database.Cursor;
import android.database.MatrixCursor;
import android.net.Uri;
import android.os.ParcelFileDescriptor;
import android.provider.OpenableColumns;
import java.io.File;
import java.io.FileNotFoundException;

/** Lets another app read the one file that it is to open. */
public final class Files extends ContentProvider {
    private File file(Uri u) {
        return new File(getContext().getCacheDir(), new File(u.getPath()).getName());
    }

    @Override
    public ParcelFileDescriptor openFile(Uri u, String mode) throws FileNotFoundException {
        return ParcelFileDescriptor.open(file(u), ParcelFileDescriptor.MODE_READ_ONLY);
    }

    @Override
    public Cursor query(Uri u, String[] columns, String where, String[] with, String order) {
        MatrixCursor c = new MatrixCursor(new String[]{OpenableColumns.DISPLAY_NAME, OpenableColumns.SIZE});
        c.addRow(new Object[]{file(u).getName(), file(u).length()});
        return c;
    }

    @Override
    public String getType(Uri u) {
        return "application/vnd.android.package-archive";
    }

    @Override
    public boolean onCreate() {
        return true;
    }

    @Override
    public Uri insert(Uri u, ContentValues v) {
        return null;
    }

    @Override
    public int delete(Uri u, String where, String[] with) {
        return 0;
    }

    @Override
    public int update(Uri u, ContentValues v, String where, String[] with) {
        return 0;
    }
}
