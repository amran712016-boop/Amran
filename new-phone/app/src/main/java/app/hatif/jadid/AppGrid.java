package app.hatif.jadid;

import android.content.Context;
import android.util.AttributeSet;
import android.widget.GridView;

/** The home screen's apps, as high as all of them need. The page they are on scrolls, so they have room on any phone. */
public final class AppGrid extends GridView {
    public AppGrid(Context c, AttributeSet a) {
        super(c, a);
    }

    @Override
    protected void onMeasure(int width, int height) {
        super.onMeasure(width, MeasureSpec.makeMeasureSpec(Integer.MAX_VALUE >> 2, MeasureSpec.AT_MOST));
    }
}
